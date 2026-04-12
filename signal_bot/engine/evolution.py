"""
V10.9.6 — 核心引擎：自我进化引擎（48H定时，完全从主循环分离）
════════════════════════════════════════════════════════════════
• every_hour_tick() 仅在主循环每小时调用一次（非每5min扫描调用）
• 全局样本数 < 50 笔时 run() 直接 return，不生成报告，不推TG
• 三轨独立进化（MAJOR/MACRO/ALTCOIN），互不干扰
• 新胜率 > 旧胜率才更新 config.py（通过正则安全写入）

V10.9.6 修复：
  ① check_signal_results() 彻底丢弃 ccxt，改用 Binance Futures REST API 直连
  ② 启动时自动执行 historical_training → expired 迁移，解锁历史训练数据
════════════════════════════════════════════════════════════════
"""
import re, time, json, logging, os
import requests
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

EVOLUTION_GLOBAL_MIN_SAMPLES = 50   # 全局最低样本守门（< 50 直接return）


class EvolutionEngine:
    """
    V10.9.0 自我进化引擎（彻底从主扫描循环分离）
    - every_hour_tick() 由 main.py 每小时调用，内部检查48H间隔
    - check_signal_results() 每小时更新 pending 信号状态
    """

    def __init__(self):
        self._last_run = 0.0        # 上次进化时间戳

    # ──────────────────────────────────────────────────────────
    # 外部接口：每小时tick（由main.py每小时调用）
    # ──────────────────────────────────────────────────────────
    def every_hour_tick(self):
        """
        每小时调用一次（替代原 maybe_evolve()）。
        内部检查48H间隔，满足则启动进化。
        名称明确区分，避免混入5min主扫描循环。
        """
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
        """
        主进化入口。
        全局样本守门：总样本数 < 50 时直接 return，不推报告。
        三轨独立进化后推送进化报告到 REPORT 频道。
        V10.9.6：首次运行自动解锁 historical_training 数据。
        """
        from signal_bot.output.database import db

        # V10.9.6：一次性迁移 historical_training → expired（幂等，多次执行无副作用）
        try:
            migrated = db.migrate_historical_to_expired()
            if migrated > 0:
                logger.info(f"[进化引擎] 历史样本解锁：{migrated} 条")
        except Exception as e:
            logger.warning(f"[进化引擎] 历史样本迁移失败: {e}")

        total_samples = db.get_total_signal_count()
        if total_samples < EVOLUTION_GLOBAL_MIN_SAMPLES:
            logger.info(
                f"[进化引擎] 全局样本不足（{total_samples}<{EVOLUTION_GLOBAL_MIN_SAMPLES}），"
                f"跳过本次进化，不推送报告"
            )
            return

        results = {}
        for track in ["MAJOR", "MACRO", "ALTCOIN"]:
            results[track] = self._evolve_track(track)

        report = self._generate_report(results, total_samples)
        try:
            from signal_bot.output.notifier import send_to_report_channel
            send_to_report_channel(report)
        except Exception as e:
            logger.warning(f"[进化引擎] 推送进化报告失败: {e}")
        logger.info("[进化引擎] 本轮进化完成")

    # ──────────────────────────────────────────────────────────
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
            from sklearn.ensemble        import RandomForestClassifier
            from sklearn.model_selection import cross_val_score
            import numpy as np
        except ImportError:
            logger.warning("[进化引擎] sklearn未安装，跳过进化")
            return {"status": "sklearn未安装"}

        X, y = self._build_feature_matrix(signals)
        if len(y) == 0:
            return {"status": "特征矩阵为空"}
        current_win_rate = float(y.mean())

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

        rf.fit(X, y)
        importance = rf.feature_importances_
        new_params = self._map_importance_to_params(importance, track)
        self._update_config(new_params)

        return {
            "status":           "已进化",
            "current_win_rate": f"{current_win_rate*100:.1f}%",
            "new_win_rate":     f"{new_win_rate*100:.1f}%",
            "params_changed":   new_params,
            "sample_count":     len(signals),
        }

    def _build_feature_matrix(self, signals: list):
        """构建23维特征矩阵：技术面(8)/衍生品(6)/链上(5)/情绪(4)"""
        import numpy as np
        X, y = [], []
        for sig in signals:
            try:
                raw      = json.loads(sig.get("raw_scores", "{}"))
                onchain  = json.loads(sig.get("onchain_data", "{}"))
                sentiment= json.loads(sig.get("sentiment_data", "{}"))
                features = [
                    float(raw.get("volume", 0)),
                    float(raw.get("bb", 0)),
                    float(raw.get("funding", 0)),
                    float(raw.get("announce", 0)),
                    float(raw.get("liquidation", 0)),
                    1.0 if sig.get("direction") == "LONG" else -1.0,
                    float(sig.get("timeframe_agree", 0)),
                    float(sig.get("atr_pct", 0.02)),
                    float(sig.get("squeeze_bonus", 0)),
                    1.0 if sig.get("dump_defense") else 0.0,
                    float(onchain.get("oi_change", 0)),
                    float(onchain.get("funding_rate", 0)),
                    float(onchain.get("ls_ratio", 1)),
                    float(onchain.get("liq_conf", 0)),
                    float(onchain.get("netflow", 0)),
                    float(onchain.get("whale_ratio", 0.5)),
                    float(onchain.get("sopr", 1)),
                    float(onchain.get("stablecoin_surge", 0)),
                    float(onchain.get("miner_flow", 0)),
                    float(sentiment.get("news_score", 50)),
                    float(sentiment.get("galaxy_score", 50)),
                    float(sentiment.get("alt_rank", 500)),
                    float(sentiment.get("social_spike", 1)),
                ]
                X.append(features)
                y.append(1 if sig.get("status") == "win" else 0)
            except Exception as e:
                logger.debug(f"[进化引擎] 特征构建失败（跳过）: {e}")
        return np.array(X), np.array(y)

    def _map_importance_to_params(self, importance, track: str) -> dict:
        from signal_bot.config import EVOLUTION_PARAM_BOUNDS
        import signal_bot.config as cfg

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
            delta   = (hi - lo) * 0.20 * (imp - 0.5) * 2
            new_val = max(lo, min(hi, curr + delta))
            if isinstance(curr, int):
                new_val = int(round(new_val))
            if new_val != curr:
                new_params[param_name] = new_val
        return new_params

    def _update_config(self, new_params: dict):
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
                replacement = (
                    rf"\g<1>{val_str}   "
                    f"# 进化引擎更新 {datetime.now().strftime('%m-%d %H:%M')}"
                )
                content = re.sub(pattern, replacement, content, flags=re.MULTILINE)
            with open(config_path, "w", encoding="utf-8") as f:
                f.write(content)
            logger.info(f"[进化引擎] config.py 更新 {len(new_params)} 个参数")
        except Exception as e:
            logger.error(f"[进化引擎] config.py 写入失败: {e}")

    # ──────────────────────────────────────────────────────────
    # 每小时检查：pending 信号 win/loss/expired 结算
    # V10.9.6：丢弃 ccxt，改用 Binance Futures REST API 直连
    # ──────────────────────────────────────────────────────────
    def check_signal_results(self):
        """
        每小时运行：检查pending信号，判定 win/loss/expired。
        TP1达到→win；触及止损→loss；超48H→expired。

        V10.9.6：使用 Binance Futures REST API（/fapi/v1/ticker/24hr）
                 彻底移除 ccxt 依赖，解决结算引擎因 ccxt 失败导致所有信号永久 pending 的问题。
        """
        from signal_bot.output.database import db
        pending = db.get_pending_signals(older_than_hours=1)
        if not pending:
            return

        # 代理配置（复用全局代理设置）
        raw_proxy = os.environ.get("PROXY_URL", "")
        proxies   = {}
        if raw_proxy:
            raw_proxy = raw_proxy.strip()
            if not raw_proxy.startswith("http"):
                parts = raw_proxy.split(":")
                if len(parts) == 4:
                    h, p, u, pw = parts
                    raw_proxy = f"http://{u}:{pw}@{h}:{p}"
            proxies = {"http": raw_proxy, "https": raw_proxy}

        BINANCE_FUTURES_URL = "https://fapi.binance.com/fapi/v1/ticker/24hr"
        settled = 0

        for sig in pending:
            try:
                symbol = sig["symbol"]
                tp1    = float(sig.get("tp1", 0) or 0)
                sl     = float(sig.get("stop_loss", 0) or 0)
                direction = sig.get("direction", "LONG")

                # 先处理超时 expired（无论 API 成功与否）
                ts = sig.get("timestamp", "")
                age_h = 0.0
                if ts:
                    try:
                        age_h = (datetime.utcnow() - datetime.fromisoformat(ts)).total_seconds() / 3600
                    except Exception:
                        pass
                if age_h > 48:
                    db.update_signal_status(sig["id"], "expired")
                    settled += 1
                    continue

                # 跳过没有有效 tp1/sl 的信号（无法判定 win/loss，等过期）
                if tp1 <= 0 and sl <= 0:
                    continue

                # 调用 Binance Futures REST API 获取 24H 高低价
                resp = requests.get(
                    BINANCE_FUTURES_URL,
                    params={"symbol": symbol},
                    proxies=proxies,
                    timeout=8,
                )
                resp.raise_for_status()
                ticker = resp.json()
                high   = float(ticker.get("highPrice", 0) or 0)
                low    = float(ticker.get("lowPrice",  0) or 0)

                # 判定结算
                if direction == "LONG":
                    if tp1 > 0 and high >= tp1:
                        db.update_signal_status(sig["id"], "win")
                        settled += 1
                    elif sl > 0 and low <= sl:
                        db.update_signal_status(sig["id"], "loss")
                        settled += 1
                else:  # SHORT
                    if tp1 > 0 and low <= tp1:
                        db.update_signal_status(sig["id"], "win")
                        settled += 1
                    elif sl > 0 and high >= sl:
                        db.update_signal_status(sig["id"], "loss")
                        settled += 1

            except Exception as e:
                logger.debug(f"[进化引擎] 信号结算失败 {sig.get('id')} {sig.get('symbol')}: {e}")

        if settled > 0:
            logger.info(f"[进化引擎] 本轮结算：{settled}/{len(pending)} 条信号已更新状态")

    # ──────────────────────────────────────────────────────────
    def _generate_report(self, results: dict, total_samples: int) -> str:
        from signal_bot.output.database import db
        sample_counts = db.get_sample_counts_by_track()

        lines = [
            "🧬 <b>【系统进化报告 V10.9.6】</b>",
            "━━━━━━━━━━━━━━━━━━━",
            f"📦 全局样本总量：{total_samples} 条",
        ]
        track_emoji = {"MAJOR": "🔵", "MACRO": "🟡", "ALTCOIN": "🔴"}
        from signal_bot.config import EVOLUTION_MIN_SAMPLES
        for track, res in results.items():
            emoji     = track_emoji.get(track, "⚪")
            status    = res.get("status", "未知")
            n_samples = sample_counts.get(track, 0)
            required  = EVOLUTION_MIN_SAMPLES.get(track, 30)
            lines.append(f"{emoji} <b>{track}轨</b>：{status} ({n_samples}/{required}条)")
            if res.get("current_win_rate"):
                lines.append(
                    f"   胜率：{res['current_win_rate']} → {res['new_win_rate']}"
                )
            if res.get("params_changed"):
                for p, v in res["params_changed"].items():
                    lines.append(f"   {p} → {v}")
        from signal_bot.config import EVOLUTION_HOURS
        from signal_bot.engine.signal_fusion import WEIGHT_MODEL_TAG
        lines += [
            "━━━━━━━━━━━━━━━━━━━",
            f"⏱ 下次进化：{EVOLUTION_HOURS}小时后",
            f"🕐 {datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC",
            f"<i>[当前权重模型：{WEIGHT_MODEL_TAG}]</i>",
        ]
        return "\n".join(lines)
