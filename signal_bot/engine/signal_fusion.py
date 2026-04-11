"""
V10.8.8 — 核心引擎：信号融合（七层漏斗串联）
这是系统的核心决策路由器，按固定顺序串联所有漏斗层。
任何单层异常均记录日志后跳过该层，使用默认值继续，不中断流程。
"""
import time, logging
from typing import Optional

logger = logging.getLogger(__name__)


class SignalFusion:
    """
    串联七层漏斗（含第5.5层），输出最终信号字典或None。
    score >= 85 才触发 Gemini 深度分析（节省API额度）。
    """

    def __init__(self):
        # 延迟导入，避免循环依赖
        from signal_bot.funnel.layer2_scoring   import SignalScorer
        from signal_bot.funnel.layer3_coinglass import CoinglassBooster
        from signal_bot.funnel.layer4_gate      import TopGate
        from signal_bot.funnel.layer5_cryptoquant import CryptoQuantGate
        from signal_bot.funnel.layer55_onchain  import OnChainValidator
        from signal_bot.funnel.layer6_threshold import ThresholdFilter
        from signal_bot.funnel.layer7_whitelist import ChannelWhitelist
        from signal_bot.engine.gemini_analyst   import GeminiAnalyst

        self.scorer    = SignalScorer()
        self.booster   = CoinglassBooster()
        self.top_gate  = TopGate()
        self.cq_gate   = CryptoQuantGate()
        self.onchain   = OnChainValidator()
        self.threshold = ThresholdFilter()
        self.whitelist = ChannelWhitelist()
        self.gemini    = GeminiAnalyst()

    def refresh_cq_gate(self, cq_feed):
        """每60分钟刷新CryptoQuant缓存（由main.py定时调用）"""
        try:
            self.cq_gate.refresh(cq_feed)
        except Exception as e:
            logger.warning(f"[Fusion] CQ门控刷新失败: {e}")

    def process(self, symbol: str, track: str, feeds: dict) -> Optional[dict]:
        """
        feeds = {
          "binance":     BinanceFeed实例,
          "coinglass":   CoinglassFeed实例,
          "cryptoquant": CryptoQuantFeed实例,
          "cryptopanic": CryptoPanicFeed实例,
          "lunarcrush":  LunarCrushFeed实例,
        }
        返回信号字典（推送用）或 None（不推送）。
        """

        # ── 第七层：白名单前置检查（快速失败）─────────────────
        if not self.whitelist.is_allowed(track):
            return None

        # ── 第二层：五大信号打分 ──────────────────────────────
        try:
            score_result = self.scorer.score(
                symbol, track,
                feeds["binance"], feeds["coinglass"],
            )
        except Exception as e:
            logger.error(f"[Fusion-L2] {symbol} 打分失败: {e}")
            return None

        score     = score_result["score"]
        direction = score_result["direction"]

        # 快速剪枝：基础分为0，直接跳过（无需继续后续层）
        if score == 0:
            return None

        # ── 第三层：CoinGlass轧空加分（仅ALTCOIN）────────────
        squeeze_detail = ""
        squeeze_alert  = False
        dump_defense   = False
        try:
            boost = self.booster.boost(
                symbol, score, direction, track,
                feeds["binance"], feeds["coinglass"],
            )
            score          = boost["final_score"]
            squeeze_detail = boost["squeeze_detail"]
            squeeze_alert  = boost["squeeze_alert"]
            dump_defense   = boost["dump_defense"]
        except Exception as e:
            logger.debug(f"[Fusion-L3] {symbol} 轧空层失败（跳过）: {e}")

        # ── 第四层：摸顶/Gamma门控 ───────────────────────────
        gate_result   = {"short_blocked": False, "warning_label": "", "block_reason": ""}
        try:
            gate_result = self.top_gate.check(symbol, direction, feeds["binance"])
        except Exception as e:
            logger.debug(f"[Fusion-L4] {symbol} 门控层失败（跳过）: {e}")

        # ── 第五层：CryptoQuant宏观门控（严格封禁）──────────
        cq_result = {"blocked": False, "long_bonus_active": False, "long_bonus_label": ""}
        try:
            cq_result = self.cq_gate.check(track, direction)
            if cq_result["blocked"]:
                logger.info(f"[Fusion-L5] {symbol} CQ宏观封禁: {cq_result['block_reason']}")
                return None  # 严格封禁，直接丢弃
        except Exception as e:
            logger.debug(f"[Fusion-L5] {symbol} CQ门控失败（跳过）: {e}")

        # ── 第5.5层：链上深度验证（动态加减分）──────────────
        onchain_result = {
            "adjusted_score": score,
            "onchain_label":  "🟡 链上验证：跳过",
            "confidence":     "MED",
            "deduction":      0,
            "bonus":          0,
            "details":        [],
        }
        try:
            onchain_result = self.onchain.validate(
                symbol, direction, score, feeds["cryptoquant"]
            )
            score = onchain_result["adjusted_score"]  # 链上验证后调整分数
        except Exception as e:
            logger.debug(f"[Fusion-L55] {symbol} 链上验证失败（跳过）: {e}")

        # ── 第六层：推送阈值（75分门槛）─────────────────────
        # 无论是否推送，先记录到数据库（供进化引擎学习）
        try:
            self._record_to_db(
                symbol, track, direction, score,
                score_result, onchain_result,
                squeeze_alert, dump_defense,
            )
        except Exception as e:
            logger.debug(f"[Fusion-DB] {symbol} 记录失败: {e}")

        if not self.threshold.should_push(score, squeeze_alert):
            return None  # 低分仅记录，不推送

        # ── Gemini 最终裁判（仅score>=85时触发）──────────────
        gemini_result = None
        if self.threshold.should_use_gemini(score):
            try:
                gemini_result = self.gemini.judge({
                    "symbol":    symbol,
                    "track":     track,
                    "direction": direction,
                    "score":     score,
                    "signals":   score_result["signals_triggered"],
                    "onchain":   onchain_result,
                    "cq_bonus":  cq_result.get("long_bonus_label", ""),
                })
                if gemini_result and not gemini_result.get("approved"):
                    logger.info(f"[Fusion-Gemini] {symbol} Gemini未通过裁判，信号丢弃")
                    return None
            except Exception as e:
                logger.debug(f"[Fusion-Gemini] {symbol} Gemini失败（跳过裁判）: {e}")

        # ── 组装最终信号 ──────────────────────────────────────
        return self._build_signal(
            symbol, track, direction, score,
            score_result, squeeze_detail, squeeze_alert, dump_defense,
            gate_result, onchain_result, cq_result, gemini_result,
            feeds["binance"],
        )

    def _build_signal(
        self, symbol, track, direction, score,
        score_result, squeeze_detail, squeeze_alert, dump_defense,
        gate_result, onchain_result, cq_result, gemini_result,
        binance_feed,
    ) -> dict:
        """组装推送用信号字典，含止盈止损和动态杠杆"""
        from signal_bot.config import (
            ATR_STOP_MULT, RR_TP1, RR_TP2, RR_TP3,
            LEVERAGE_MAJOR_MAX, LEVERAGE_MACRO_MAX, LEVERAGE_ALTCOIN_MAX,
        )
        from signal_bot.output.notifier import now_bjt

        try:
            price = binance_feed.get_current_price(symbol)
            atr   = binance_feed.get_atr(symbol)
        except Exception:
            price, atr = 0.0, 0.0

        atr_safe = atr if atr > 0 else price * 0.01  # 无ATR时用价格1%估算
        if direction == "LONG":
            stop_loss = price - atr_safe * ATR_STOP_MULT
            tp1 = price + atr_safe * RR_TP1
            tp2 = price + atr_safe * RR_TP2
            tp3 = price + atr_safe * RR_TP3
        else:
            stop_loss = price + atr_safe * ATR_STOP_MULT
            tp1 = price - atr_safe * RR_TP1
            tp2 = price - atr_safe * RR_TP2
            tp3 = price - atr_safe * RR_TP3

        # 动态杠杆：ATR占价格比例越大，杠杆越低
        atr_pct = atr_safe / price if price > 0 else 0.02
        if track == "MAJOR":
            leverage = max(1, min(LEVERAGE_MAJOR_MAX,  int(0.02  / atr_pct)))
        elif track == "MACRO":
            leverage = max(1, min(LEVERAGE_MACRO_MAX,  int(0.015 / atr_pct)))
        else:
            leverage = max(1, min(LEVERAGE_ALTCOIN_MAX, int(0.01  / atr_pct)))

        return {
            # 基础信息
            "symbol":         symbol,
            "track":          track,
            "direction":      direction,
            "score":          score,
            "timestamp":      now_bjt().strftime("%Y-%m-%d %H:%M"),
            # 价格点位（ATR动态计算）
            "price":          price,
            "entry":          price,
            "stop_loss":      stop_loss,
            "tp1":            tp1,
            "tp2":            tp2,
            "tp3":            tp3,
            "leverage":       leverage,
            # 五大信号详情
            "signals":        score_result["signals_triggered"],
            "raw_scores":     score_result["raw_scores"],
            # 第三层特殊标记
            "squeeze_detail": squeeze_detail,
            "squeeze_alert":  squeeze_alert,
            "dump_defense":   dump_defense,
            # 第四层门控
            "short_blocked":  gate_result.get("short_blocked", False),
            "warning":        gate_result.get("warning_label", ""),
            # 第5.5层链上验证
            "onchain_label":  onchain_result["onchain_label"],
            "onchain_conf":   onchain_result["confidence"],
            "onchain_details":onchain_result["details"],
            "onchain_deduct": onchain_result["deduction"],
            "onchain_bonus":  onchain_result["bonus"],
            # 第五层宏观背景
            "cq_long_bonus":  cq_result.get("long_bonus_label", ""),
            # Gemini裁判结果
            "gemini":         gemini_result,
        }

    def _record_to_db(self, symbol, track, direction, score,
                      score_result, onchain_result,
                      squeeze_alert, dump_defense):
        """所有信号记录到SQLite（无论是否推送），供进化引擎学习"""
        from signal_bot.output.database import db
        import json
        from signal_bot.config import PUSH_THRESHOLD
        db.insert_signal({
            "symbol":       symbol,
            "track":        track,
            "direction":    direction,
            "score":        score,
            "pushed":       1 if score >= PUSH_THRESHOLD else 0,
            "raw_scores":   json.dumps(score_result.get("raw_scores", {})),
            "onchain_data": json.dumps({
                "deduction":    onchain_result.get("deduction", 0),
                "bonus":        onchain_result.get("bonus", 0),
                "confidence":   onchain_result.get("confidence", "MED"),
            }),
            "squeeze_alert": 1 if squeeze_alert else 0,
            "dump_defense":  1 if dump_defense else 0,
            "status":        "pending",
        })
