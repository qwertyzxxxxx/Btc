"""
V10.9.6 — 核心引擎：信号融合（七层漏斗串联 + 因果驱动权重模型）

权重模型 V10.9.5：
  MAJOR   → 技术50% + 链上40% + 衍生品10%
  MACRO   → 技术50% + 宏观30% + 链上20%
  ALTCOIN → 衍生品40% + 社交热度35% + 技术25%

V10.9.6 新增：
  ① MACRO_EVENT_MODE：CryptoPanic检测到Critical级别新闻时，
     MACRO轨临时切换为 宏观70% + 技术30%（因果主导）
  ② 链上买盘预警：稳定币大量流入+价格底部震荡 → MAJOR +20分
  ③ 社交热度衰减算法：4H MA持续爆发3周期 → ALTCOIN +10分

Gemini裁判：score >= 75 触发因果审计
任何单层异常均记录日志后跳过该层，使用默认值继续，不中断流程。
"""
import time, logging
from typing import Optional

logger = logging.getLogger(__name__)

WEIGHT_MODEL_TAG = "V10.9.6"

TECH_MAX_RAW  = 75.0   # V10.9.5更新：volume(25)+bb(30)+announce(20)=75
DERIV_MAX_RAW = 35.0   # L2衍生品满分：funding(20)+liquidation(15)


class SignalFusion:
    """
    串联七层漏斗（含第5.5层）+ V10.8.9三轨权重融合，输出最终信号字典或None。
    score >= 75 触发 Gemini 因果审计。
    """

    def __init__(self):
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

    # ──────────────────────────────────────────────────────────
    # V10.8.9 三轨权重融合评分器
    # ──────────────────────────────────────────────────────────
    def _v1096_weighted_score(
        self,
        track: str,
        raw_scores: dict,
        cluster_density: float,
        social_spike_score: float,
        cq_long_bonus: bool,
        macro_event_active: bool = False,
    ) -> int:
        """
        V10.9.6 三轨加权融合（含宏观熔断模式）。

        正常模式：
          MAJOR   : tech50% + onchain40% + deriv10%
          MACRO   : tech50% + macro30%  + onchain20%
          ALTCOIN : deriv40% + social35% + tech25%

        MACRO_EVENT_MODE（宏观熔断激活时，仅MACRO轨）：
          MACRO   : macro70% + tech30%  （onchain归零，新闻主导因果）
        """
        from signal_bot.config import MACRO_EVENT_WEIGHT_MACRO, MACRO_EVENT_WEIGHT_TECH

        tech_raw = (
            raw_scores.get("volume", 0)
            + raw_scores.get("bb", 0)
            + raw_scores.get("announce", 0)
        )
        tech_n = min(100.0, tech_raw / TECH_MAX_RAW * 100)

        deriv_l2   = raw_scores.get("funding", 0) + raw_scores.get("liquidation", 0)
        deriv_l2_n = min(100.0, deriv_l2 / DERIV_MAX_RAW * 100)
        deriv_n    = cluster_density * 0.60 + deriv_l2_n * 0.40

        onchain_n = 50.0
        social_n  = min(100.0, max(0.0, social_spike_score))
        macro_n   = 80.0 if cq_long_bonus else 50.0

        if track == "MAJOR":
            score = tech_n * 0.50 + onchain_n * 0.40 + deriv_n * 0.10
        elif track == "MACRO":
            if macro_event_active:
                # V10.9.6 宏观熔断：新闻驱动，宏观权重大幅提升
                score = tech_n * MACRO_EVENT_WEIGHT_TECH + macro_n * MACRO_EVENT_WEIGHT_MACRO
                logger.info(
                    f"[Fusion-W] MACRO_EVENT_MODE激活："
                    f" macro={macro_n:.0f}×{MACRO_EVENT_WEIGHT_MACRO}"
                    f" tech={tech_n:.0f}×{MACRO_EVENT_WEIGHT_TECH}"
                    f" → weighted={score:.1f}"
                )
            else:
                score = tech_n * 0.50 + macro_n * 0.30 + onchain_n * 0.20
        else:
            score = deriv_n * 0.40 + social_n * 0.35 + tech_n * 0.25

        logger.debug(
            f"[Fusion-W] {track} tech={tech_n:.0f} deriv={deriv_n:.0f} "
            f"social={social_n:.0f} macro={macro_n:.0f}"
            f"{' [MACRO_EVENT]' if macro_event_active else ''}"
            f" → weighted={score:.1f}"
        )
        return int(score)

    # ──────────────────────────────────────────────────────────
    # 主处理流程
    # ──────────────────────────────────────────────────────────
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

        # ── 第二层：五大信号打分（原始分量）─────────────────
        try:
            score_result = self.scorer.score(
                symbol, track,
                feeds["binance"], feeds["coinglass"],
            )
        except Exception as e:
            logger.error(f"[Fusion-L2] {symbol} 打分失败: {e}")
            return None

        raw_scores = score_result["raw_scores"]
        direction  = score_result["direction"]

        if all(v == 0 for v in raw_scores.values()):
            return None

        # ── V10.9.6 权重评分：获取辅助数据 ──────────────────
        cluster_density    = 50.0
        social_spike_score = 50.0
        cq_long_bonus      = False
        macro_event_state  = {"active": False, "level": "", "headline": "", "count": 0}
        social_momentum    = False

        if track == "ALTCOIN":
            try:
                price = feeds["binance"].get_current_price(symbol)
                cluster_density = feeds["coinglass"].get_liquidation_cluster_density(
                    symbol, price
                )
            except Exception as e:
                logger.debug(f"[Fusion-W] {symbol} 强平密度获取失败（用默认50）: {e}")

            try:
                social_spike_score = feeds["lunarcrush"].get_social_spike_score(symbol)
            except Exception as e:
                logger.debug(f"[Fusion-W] {symbol} Social Spike获取失败（用默认50）: {e}")

        if track == "MACRO":
            # V10.9.6：检测宏观熔断模式
            try:
                macro_event_state = feeds["cryptopanic"].get_macro_event_mode()
            except Exception as e:
                logger.debug(f"[Fusion-MacroEvent] 宏观事件检测失败（跳过）: {e}")

        try:
            from signal_bot.config import CQ_SSR_LOW_PERCENTILE
            ssr_pct       = self.cq_gate._cache.get("ssr_percentile", 0.5)
            cq_long_bonus = ssr_pct <= CQ_SSR_LOW_PERCENTILE
        except Exception:
            pass

        # ── V10.9.6 三轨加权基础分 ───────────────────────────
        score = self._v1096_weighted_score(
            track, raw_scores, cluster_density, social_spike_score,
            cq_long_bonus, macro_event_state.get("active", False)
        )

        if score == 0:
            return None

        # ── V10.9.6 社交热度持续爆发加分（ALTCOIN专属）──────
        if track == "ALTCOIN":
            try:
                social_momentum = feeds["lunarcrush"].is_social_momentum_sustained(
                    symbol, social_spike_score
                )
                if social_momentum:
                    from signal_bot.config import SOCIAL_MOMENTUM_BONUS
                    score = min(score + SOCIAL_MOMENTUM_BONUS, 115)
                    logger.info(
                        f"[Fusion-Social] {symbol} 社交热度持续爆发+{SOCIAL_MOMENTUM_BONUS}分"
                        f" → score={score}"
                    )
            except Exception as e:
                logger.debug(f"[Fusion-Social] {symbol} 社交动量检测失败（跳过）: {e}")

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
        gate_result = {"short_blocked": False, "warning_label": "", "block_reason": ""}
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
                return None
        except Exception as e:
            logger.debug(f"[Fusion-L5] {symbol} CQ门控失败（跳过）: {e}")

        # ── 第5.5层：链上深度验证（MAJOR/MACRO轨道动态加减分）
        onchain_result = {
            "adjusted_score": score,
            "onchain_label":  "🟡 链上验证：跳过",
            "confidence":     "MED",
            "deduction":      0,
            "bonus":          0,
            "details":        [],
        }
        if track != "ALTCOIN":
            try:
                # V10.9.6：传入 binance_feed 供底部震荡检测使用
                onchain_result = self.onchain.validate(
                    symbol, direction, score,
                    feeds["cryptoquant"], feeds.get("binance")
                )
                score = onchain_result["adjusted_score"]
            except Exception as e:
                logger.debug(f"[Fusion-L55] {symbol} 链上验证失败（跳过）: {e}")
        else:
            onchain_result["onchain_label"] = "⚪ 链上：ALTCOIN轨链上归零"

        # ── 数据库记录（无论是否推送，供进化引擎学习）──────
        # V10.9.6：提前计算 price/tp1/sl 存入DB，使结算引擎可正确判定 win/loss
        _entry, _sl, _tp1 = 0.0, 0.0, 0.0
        try:
            from signal_bot.config import ATR_STOP_MULT, RR_TP1
            _price = feeds["binance"].get_current_price(symbol)
            _atr   = feeds["binance"].get_atr(symbol)
            _atr_s = _atr if _atr > 0 else _price * 0.01
            _entry = _price
            if direction == "LONG":
                _sl  = _price - _atr_s * ATR_STOP_MULT
                _tp1 = _price + _atr_s * RR_TP1
            else:
                _sl  = _price + _atr_s * ATR_STOP_MULT
                _tp1 = _price - _atr_s * RR_TP1
        except Exception:
            pass

        try:
            self._record_to_db(
                symbol, track, direction, score,
                score_result, onchain_result,
                squeeze_alert, dump_defense,
                entry=_entry, stop_loss=_sl, tp1=_tp1,
            )
        except Exception as e:
            logger.debug(f"[Fusion-DB] {symbol} 记录失败: {e}")

        # ── 第六层：推送阈值（75分门槛）─────────────────────
        if not self.threshold.should_push(score, squeeze_alert):
            return None

        # ── Gemini 因果审计（V10.8.9: score>=75 即触发）─────
        gemini_result = None
        from signal_bot.config import GEMINI_MIN_SCORE
        if score >= GEMINI_MIN_SCORE:
            try:
                gemini_result = self.gemini.judge({
                    "symbol":    symbol,
                    "track":     track,
                    "direction": direction,
                    "score":     score,
                    "signals":   score_result["signals_triggered"],
                    "onchain":   onchain_result,
                    "cq_bonus":  cq_result.get("long_bonus_label", ""),
                    "weight_model": WEIGHT_MODEL_TAG,
                    "cluster_density":   cluster_density if track == "ALTCOIN" else None,
                    "social_spike_score": social_spike_score if track == "ALTCOIN" else None,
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
            cluster_density, social_spike_score,
            macro_event_state, social_momentum,
        )

    # ──────────────────────────────────────────────────────────
    def _build_signal(
        self, symbol, track, direction, score,
        score_result, squeeze_detail, squeeze_alert, dump_defense,
        gate_result, onchain_result, cq_result, gemini_result,
        binance_feed,
        cluster_density=50.0, social_spike_score=50.0,
        macro_event_state=None, social_momentum=False,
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

        atr_safe = atr if atr > 0 else price * 0.01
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

        atr_pct = atr_safe / price if price > 0 else 0.02
        if track == "MAJOR":
            leverage = max(1, min(LEVERAGE_MAJOR_MAX,  int(0.02  / atr_pct)))
        elif track == "MACRO":
            leverage = max(1, min(LEVERAGE_MACRO_MAX,  int(0.015 / atr_pct)))
        else:
            leverage = max(1, min(LEVERAGE_ALTCOIN_MAX, int(0.01  / atr_pct)))

        return {
            "symbol":         symbol,
            "track":          track,
            "direction":      direction,
            "score":          score,
            "timestamp":      now_bjt().strftime("%Y-%m-%d %H:%M"),
            "price":          price,
            "entry":          price,
            "stop_loss":      stop_loss,
            "tp1":            tp1,
            "tp2":            tp2,
            "tp3":            tp3,
            "leverage":       leverage,
            "signals":        score_result["signals_triggered"],
            "raw_scores":     score_result["raw_scores"],
            "squeeze_detail": squeeze_detail,
            "squeeze_alert":  squeeze_alert,
            "dump_defense":   dump_defense,
            "short_blocked":  gate_result.get("short_blocked", False),
            "warning":        gate_result.get("warning_label", ""),
            "onchain_label":  onchain_result["onchain_label"],
            "onchain_conf":   onchain_result["confidence"],
            "onchain_details":onchain_result["details"],
            "onchain_deduct": onchain_result["deduction"],
            "onchain_bonus":  onchain_result["bonus"],
            "cq_long_bonus":  cq_result.get("long_bonus_label", ""),
            "gemini":         gemini_result,
            "cluster_density":    cluster_density,
            "social_spike_score": social_spike_score,
            "macro_event":        macro_event_state or {},
            "social_momentum":    social_momentum,
            "weight_model":       WEIGHT_MODEL_TAG,
        }

    def _record_to_db(self, symbol, track, direction, score,
                      score_result, onchain_result,
                      squeeze_alert, dump_defense,
                      entry=0.0, stop_loss=0.0, tp1=0.0):
        """
        所有信号记录到SQLite（无论是否推送），供进化引擎学习。
        V10.9.6：新增 entry/stop_loss/tp1 参数，使结算引擎可正确判定 win/loss。
        """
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
            "entry":         entry,
            "stop_loss":     stop_loss,
            "tp1":           tp1,
            "status":        "pending",
        })
