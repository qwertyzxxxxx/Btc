"""
V10.8.8 — 核心引擎：自我进化引擎（完整升级版）
每48小时运行一次。
使用 Random Forest（23维特征矩阵）对历史信号离线训练。
新胜率优于旧胜率才更新 config.py（通过正则安全写入）。
三轨独立进化（MAJOR/MACRO/ALTCOIN），互不干扰。
"""
import re, time, json, logging
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)


class EvolutionEngine:
    """
    V10.8.8 自我进化引擎
    - 每48H调用 run()
    - 每小时调用 check_signal_results() 更新pending信号状态
    """

    def __init__(self):
        self._last_run = 0.0   # 上次进化时间戳

    def maybe_evolve(self):
        """检查是否满足48H间隔，满足则启动进化"""
        from signal_bot.config import EVOLUTION_HOURS
        now = time.time()
        if now - self._last_run < EVOLUTION_HOURS * 3600:
            return
        logger.info("[进化引擎] 48H到期，启动进化流程...")
        try:
            self.run()
            self._last_run = now
        except Exception as e:
            logger.error(f"[进化引擎] 进化失败: {e}")

    def run(self):
        """主进化入口：三轨独立进化"""
        results = {}
        for track in ["MAJOR", "MACRO", "ALTCOIN"]:
            results[track] = self._evolve_track(track)

        report = self._generate_report(results)
        try:
            from signal_bot.output.notifier import send_to_report_channel
            send_to_report_channel(report)
        except Exception as e:
            logger.warning(f"[进化引擎] 推送进化报告失败: {e}")
        logger.info("[进化引擎] 本轮进化完成")

    def _evolve_track(self, track: str) -> dict:
        """
        单轨进化流程：
        1. 从SQLite读取带结果的历史信号
        2. 构建23维特征矩阵
        3. RandomForest 5折交叉验证
        4. 新胜率>旧胜率才更新config.py
        """
        from signal_bot.output.database import db
        from signal_bot.config import EVOLUTION_MIN_SAMPLES

        signals = db.get_signals_with_results(track=track)
        min_s   = EVOLUTION_MIN_SAMPLES.get(track, 30)
        if len(signals) < min_s:
            logger.info(f"[进化引擎] {track}轨样本不足（{len(signals)}<{min_s}），跳过")
            return {"status": "样本不足", "sample_count": len(signals), "required": min_s}

        try:
            from sklearn.ensemble      import RandomForestClassifier
            from sklearn.model_selection import cross_val_score
            import numpy as np
        except ImportError:
            logger.warning("[进化引擎] sklearn未安装，跳过进化")
            return {"status": "sklearn未安装"}

        X, y = self._build_feature_matrix(signals)
        current_win_rate = float(y.mean()) if len(y) > 0 else 0.0

        rf = RandomForestClassifier(
            n_estimators=200,
            max_depth=8,
            min_samples_leaf=5,
            random_state=42,
        )
        try:
            cv_scores    = cross_val_score(rf, X, y, cv=5, scoring="accuracy")
            new_win_rate = float(cv_scores.mean())
        except Exception as e:
            logger.warning(f"[进化引擎] {track} 交叉验证失败: {e}")
            return {"status": "训练失败", "reason": str(e)}

        if new_win_rate <= current_win_rate:
            return {
                "status":           "未更新",
                "current_win_rate": f"{current_win_rate*100:.1f}%",
                "new_win_rate":     f"{new_win_rate*100:.1f}%",
                "reason":           "新参数胜率未超越现有",
            }

        # 拟合完整模型，提取特征重要性
        rf.fit(X, y)
        importance  = rf.feature_importances_
        new_params  = self._map_importance_to_params(importance, track)
        self._update_config(new_params)

        return {
            "status":           "已进化",
            "current_win_rate": f"{current_win_rate*100:.1f}%",
            "new_win_rate":     f"{new_win_rate*100:.1f}%",
            "params_changed":   new_params,
            "sample_count":     len(signals),
        }

    def _build_feature_matrix(self, signals: list):
        """
        构建23维特征矩阵：
        技术面(8) / 衍生品(6) / 链上(5) / 情绪(4)
        """
        import numpy as np
        X, y = [], []
        for sig in signals:
            try:
                raw      = json.loads(sig.get("raw_scores", "{}"))
                onchain  = json.loads(sig.get("onchain_data", "{}"))
                sentiment= json.loads(sig.get("sentiment_data", "{}"))
                features = [
                    # 技术面（8维）
                    float(raw.get("volume", 0)),
                    float(raw.get("bb", 0)),
                    float(raw.get("funding", 0)),
                    float(raw.get("announce", 0)),
                    float(raw.get("liquidation", 0)),
                    1.0 if sig.get("direction") == "LONG" else -1.0,
                    float(sig.get("timeframe_agree", 0)),
                    float(sig.get("atr_pct", 0.02)),
                    # 衍生品（6维）
                    float(sig.get("squeeze_bonus", 0)),
                    1.0 if sig.get("dump_defense") else 0.0,
                    float(onchain.get("oi_change", 0)),
                    float(onchain.get("funding_rate", 0)),
                    float(onchain.get("ls_ratio", 1)),
                    float(onchain.get("liq_conf", 0)),
                    # 链上（5维）
                    float(onchain.get("netflow", 0)),
                    float(onchain.get("whale_ratio", 0.5)),
                    float(onchain.get("sopr", 1)),
                    float(onchain.get("stablecoin_surge", 0)),
                    float(onchain.get("miner_flow", 0)),
                    # 情绪（4维）
                    float(sentiment.get("news_score", 50)),
                    float(sentiment.get("galaxy_score", 50)),
                    float(sentiment.get("alt_rank", 500)),
                    float(sentiment.get("social_spike", 1)),
                ]
                X.append(features)
                y.append(1 if sig.get("status") == "win" else 0)
            except Exception as e:
                logger.debug(f"[进化引擎] 特征构建失败（跳过）: {e}")
                continue
        import numpy as np
        return np.array(X), np.array(y)

    def _map_importance_to_params(self, importance, track: str) -> dict:
        """
        将特征重要性映射为参数调整建议。
        保守调整：每次调整幅度不超过参数范围的20%。
        """
        from signal_bot.config import EVOLUTION_PARAM_BOUNDS
        import importlib, signal_bot.config as cfg

        # 特征索引对应的参数名
        feature_param_map = {
            0: "SCORE_VOLUME_SPIKE",
            1: "SCORE_BB_BREAKOUT",
            2: "SCORE_FUNDING_EXTREME",
            3: "SCORE_BINANCE_ANNOUNCE",
            4: "SCORE_LIQ_CLUSTER",
        }
        new_params = {}
        for feat_idx, param_name in feature_param_map.items():
            if feat_idx >= len(importance):
                continue
            bounds = EVOLUTION_PARAM_BOUNDS.get(param_name)
            if not bounds:
                continue
            lo, hi  = bounds
            curr    = getattr(cfg, param_name, (lo + hi) / 2)
            imp     = importance[feat_idx]
            # 重要性高→调高分数，低→调低分数（保守±20%范围）
            delta   = (hi - lo) * 0.20 * (imp - 0.5) * 2
            new_val = max(lo, min(hi, curr + delta))
            if isinstance(curr, int):
                new_val = int(round(new_val))
            if new_val != curr:
                new_params[param_name] = new_val

        return new_params

    def _update_config(self, new_params: dict):
        """
        通过正则替换安全更新 config.py 中的参数值。
        格式：PARAM_NAME = value   # 进化引擎更新
        """
        config_path = "signal_bot/config.py"
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                content = f.read()

            for param, value in new_params.items():
                if isinstance(value, float):
                    val_str = f"{value:.6f}".rstrip("0").rstrip(".")
                else:
                    val_str = str(value)
                pattern     = rf"^({re.escape(param)}\s*=\s*).*$"
                replacement = rf"\g<1>{val_str}   # 进化引擎更新 {datetime.now().strftime('%m-%d %H:%M')}"
                content     = re.sub(pattern, replacement, content, flags=re.MULTILINE)

            with open(config_path, "w", encoding="utf-8") as f:
                f.write(content)
            logger.info(f"[进化引擎] config.py 已更新 {len(new_params)} 个参数: {list(new_params.keys())}")
        except Exception as e:
            logger.error(f"[进化引擎] config.py 写入失败: {e}")

    def check_signal_results(self):
        """
        每小时运行一次：检查24H前的pending信号，判定 win/loss/expired。
        达到TP1 → win；触及止损 → loss；超48H未触发 → expired。
        """
        from signal_bot.output.database import db
        pending = db.get_pending_signals(older_than_hours=1)
        if not pending:
            return

        import ccxt
        try:
            raw_proxy = os.environ.get("PROXY_URL", "")
            proxies   = {}
            if raw_proxy:
                parts = raw_proxy.split(":")
                if len(parts) == 4:
                    h, p, u, pw = parts
                    raw_proxy = f"http://{u}:{pw}@{h}:{p}"
                proxies = {"http": raw_proxy, "https": raw_proxy}
            import os
            ex = ccxt.binance({
                "options": {"defaultType": "future"},
                "proxies": proxies,
                "enableRateLimit": True,
            })
        except Exception as e:
            logger.warning(f"[进化引擎] 交易所初始化失败: {e}")
            return

        for sig in pending:
            try:
                sym_ccxt = sig["symbol"].replace("USDT", "/USDT:USDT")
                ticker   = ex.fetch_ticker(sym_ccxt)
                high     = ticker.get("high", 0) or 0
                low      = ticker.get("low",  0) or 0
                tp1      = sig.get("tp1", 0) or 0
                sl       = sig.get("stop_loss", 0) or 0
                direction= sig.get("direction", "LONG")

                if direction == "LONG":
                    if high >= tp1 > 0:
                        db.update_signal_status(sig["id"], "win")
                    elif sl > 0 and low <= sl:
                        db.update_signal_status(sig["id"], "loss")
                else:
                    if tp1 > 0 and low <= tp1:
                        db.update_signal_status(sig["id"], "win")
                    elif sl > 0 and high >= sl:
                        db.update_signal_status(sig["id"], "loss")

                # 超48H标记过期
                ts = sig.get("timestamp", "")
                if ts:
                    age_h = (datetime.now() - datetime.fromisoformat(ts)).total_seconds() / 3600
                    if age_h > 48 and db.get_signal_status(sig["id"]) == "pending":
                        db.update_signal_status(sig["id"], "expired")
            except Exception as e:
                logger.debug(f"[进化引擎] 信号结果检查失败 {sig.get('id')}: {e}")

    def _generate_report(self, results: dict) -> str:
        lines = ["🧬 <b>【系统进化报告 V10.8.8】</b>", "━━━━━━━━━━━━━━━━━━━"]
        track_emoji = {"MAJOR": "🔵", "MACRO": "🟡", "ALTCOIN": "🔴"}
        for track, res in results.items():
            emoji  = track_emoji.get(track, "⚪")
            status = res.get("status", "未知")
            lines.append(f"{emoji} <b>{track}轨</b>：{status}")
            if res.get("current_win_rate"):
                lines.append(
                    f"   胜率：{res['current_win_rate']} → {res['new_win_rate']}"
                )
            if res.get("params_changed"):
                for p, v in res["params_changed"].items():
                    lines.append(f"   {p} → {v}")
            if res.get("sample_count"):
                lines.append(f"   样本数：{res['sample_count']}条")
        from signal_bot.config import EVOLUTION_HOURS
        lines += [
            "━━━━━━━━━━━━━━━━━━━",
            f"⏱ 下次进化：{EVOLUTION_HOURS}小时后",
            f"🕐 {datetime.now().strftime('%Y-%m-%d %H:%M')} UTC",
        ]
        return "\n".join(lines)
