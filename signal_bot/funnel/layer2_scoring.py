"""
V10.9.5 — 第二层：五大信号打分
主战周期 1H，辅助周期 4H。
A 成交量异常 / B 布林带突破 / C 资金费率极端 / D 币安公告 / E 爆仓集群

V10.9.5 灵敏度对齐：
  A 量能阶梯：≥4x→+25（满档），2.5~4x→+15（低档），<2.5x→0
  B 布林带权重：+20→+30（缩口半分 +15）
任何单信号异常均 try-except 跳过，不中断整体评分流程。
"""
import math, logging
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


class SignalScorer:
    """五大信号独立计算，每5分钟对所有候选币运行"""

    def score(self, symbol: str, track: str, binance_feed, coinglass_feed) -> dict:
        """
        返回：{
          score: int,
          direction: "LONG"/"SHORT"/"NEUTRAL",
          signals_triggered: [str, ...],
          raw_scores: {volume, bb, funding, announce, liquidation},
        }
        """
        from signal_bot.config import BASE_MAX_SCORE
        total   = 0
        signals = []
        raw     = {}

        # ── A：成交量异常（1H量 > 20周期均量×5倍）─────────────
        try:
            vol_score, vol_dir, vol_detail = self._check_volume_spike(symbol, binance_feed)
        except Exception as e:
            logger.debug(f"[Layer2-A] {symbol} 量异常检测失败: {e}")
            vol_score, vol_dir, vol_detail = 0, "NEUTRAL", ""
        total      += vol_score
        raw["volume"] = vol_score
        if vol_score > 0:
            signals.append(f"📊 {vol_detail}")

        # ── B：布林带突破/缩口 ────────────────────────────────
        try:
            bb_score, bb_dir, bb_detail = self._check_bb_breakout(symbol, binance_feed)
        except Exception as e:
            logger.debug(f"[Layer2-B] {symbol} BB检测失败: {e}")
            bb_score, bb_dir, bb_detail = 0, "NEUTRAL", ""
        total   += bb_score
        raw["bb"] = bb_score
        if bb_score > 0:
            signals.append(f"📈 {bb_detail}")

        # ── C：资金费率极端值 ─────────────────────────────────
        try:
            fr_score, fr_dir, fr_detail = self._check_funding_extreme(symbol, binance_feed)
        except Exception as e:
            logger.debug(f"[Layer2-C] {symbol} 资金费率检测失败: {e}")
            fr_score, fr_dir, fr_detail = 0, "NEUTRAL", ""
        total          += fr_score
        raw["funding"]  = fr_score
        if fr_score > 0:
            signals.append(f"💰 {fr_detail}")

        # ── D：币安官方公告 ───────────────────────────────────
        try:
            ann_score, ann_dir, ann_detail = self._check_announcement(symbol, binance_feed)
        except Exception as e:
            logger.debug(f"[Layer2-D] {symbol} 公告检测失败: {e}")
            ann_score, ann_dir, ann_detail = 0, "NEUTRAL", ""
        total             += ann_score
        raw["announce"]    = ann_score
        if ann_score > 0:
            signals.append(f"📢 {ann_detail}")

        # ── E：爆仓集群（4H振幅 > 8%）───────────────────────
        try:
            liq_score, liq_dir, liq_detail = self._check_liq_cluster(symbol, binance_feed)
        except Exception as e:
            logger.debug(f"[Layer2-E] {symbol} 爆仓集群检测失败: {e}")
            liq_score, liq_dir, liq_detail = 0, "NEUTRAL", ""
        total               += liq_score
        raw["liquidation"]   = liq_score
        if liq_score > 0:
            signals.append(f"💥 {liq_detail}")

        # ── 综合方向投票（多数优先）──────────────────────────
        all_dirs = [d for d in [vol_dir, bb_dir, fr_dir, ann_dir, liq_dir] if d != "NEUTRAL"]
        long_v   = all_dirs.count("LONG")
        short_v  = all_dirs.count("SHORT")
        if long_v > short_v:
            direction = "LONG"
        elif short_v > long_v:
            direction = "SHORT"
        else:
            direction = "NEUTRAL"

        return {
            "score":             min(total, BASE_MAX_SCORE),
            "direction":         direction,
            "signals_triggered": signals,
            "raw_scores":        raw,
        }

    # ── 信号A：成交量异常 ─────────────────────────────────────
    def _check_volume_spike(self, symbol: str, feed) -> Tuple[int, str, str]:
        """
        V10.9.5 三档量能阶梯：
          ≥ 4.0x 均量 → +25（满档爆量）
          ≥ 2.5x 均量 → +15（低档放量）
          < 2.5x       →  +0（忽略）
        """
        from signal_bot.config import (
            SCORE_VOLUME_SPIKE, SCORE_VOLUME_LOW,
            VOLUME_SPIKE_RATIO, VOLUME_SPIKE_HALF_RATIO,
            VOLUME_SPIKE_PERIOD, PRIMARY_TF,
        )
        bars = feed.get_ohlcv(symbol, PRIMARY_TF, limit=VOLUME_SPIKE_PERIOD + 1)
        if not bars or len(bars) < VOLUME_SPIKE_PERIOD + 1:
            return 0, "NEUTRAL", ""
        vols      = [b[5] for b in bars[:-1]]
        avg_vol   = sum(vols) / len(vols) if vols else 1
        cur_vol   = bars[-1][5]
        ratio     = cur_vol / avg_vol if avg_vol > 0 else 0
        price_up  = bars[-1][4] >= bars[-1][1]   # 收盘 >= 开盘
        direction = "LONG" if price_up else "SHORT"

        if ratio >= VOLUME_SPIKE_RATIO:         # ≥ 4.0x → 满档 +25
            return SCORE_VOLUME_SPIKE, direction, f"量比{ratio:.1f}x爆量🔥"
        elif ratio >= VOLUME_SPIKE_HALF_RATIO:  # ≥ 2.5x → 低档 +15
            return SCORE_VOLUME_LOW, direction, f"量比{ratio:.1f}x放量📊"
        return 0, "NEUTRAL", ""

    # ── 信号B：布林带突破/缩口 ────────────────────────────────
    def _check_bb_breakout(self, symbol: str, feed) -> Tuple[int, str, str]:
        """
        V10.9.5 BB权重提升：
        BB宽<2.5% + 突破上轨 → LONG  +30（满分，原+20）
        BB宽<2.5% + 突破下轨 → SHORT +30（满分，原+20）
        BB宽<2.5% 未突破    → 预警  +15（半分，原+10）
        """
        from signal_bot.config import (
            SCORE_BB_BREAKOUT, BB_WIDTH_THRESHOLD,
            BB_BREAKOUT_PCT, PRIMARY_TF,
        )
        bars = feed.get_ohlcv(symbol, PRIMARY_TF, limit=22)
        if not bars or len(bars) < 21:
            return 0, "NEUTRAL", ""
        closes  = [b[4] for b in bars[-21:]]
        sma20   = sum(closes[:-1]) / 20
        std20   = math.sqrt(sum((c - sma20)**2 for c in closes[:-1]) / 20)
        bb_up   = sma20 + 2 * std20
        bb_dn   = sma20 - 2 * std20
        bb_w    = (bb_up - bb_dn) / sma20 if sma20 > 0 else 1.0
        price   = closes[-1]
        squeeze = bb_w < BB_WIDTH_THRESHOLD
        b_up    = price > bb_up * (1 + BB_BREAKOUT_PCT)
        b_dn    = price < bb_dn * (1 - BB_BREAKOUT_PCT)

        if squeeze and b_up:
            return SCORE_BB_BREAKOUT, "LONG",  f"BB宽{bb_w*100:.2f}%突破上轨📈"
        elif squeeze and b_dn:
            return SCORE_BB_BREAKOUT, "SHORT", f"BB宽{bb_w*100:.2f}%跌破下轨📉"
        elif squeeze:
            return SCORE_BB_BREAKOUT // 2, "NEUTRAL", f"BB极度收窄{bb_w*100:.2f}%蓄力⏳"
        return 0, "NEUTRAL", ""

    # ── 信号C：资金费率极端值 ─────────────────────────────────
    def _check_funding_extreme(self, symbol: str, feed) -> Tuple[int, str, str]:
        """
        资金费<-0.05%：空头过热→看多信号
        资金费>+0.15%：多头过热→看空信号
        """
        from signal_bot.config import (
            SCORE_FUNDING_EXTREME, FUNDING_EXTREME_LOW, FUNDING_EXTREME_HIGH,
        )
        rate = feed.get_funding_rate(symbol)
        if rate is None:
            return 0, "NEUTRAL", ""
        if rate < FUNDING_EXTREME_LOW:
            return SCORE_FUNDING_EXTREME, "LONG",  f"资金费{rate*100:.4f}%空头过热→轧空"
        elif rate > FUNDING_EXTREME_HIGH:
            return SCORE_FUNDING_EXTREME, "SHORT", f"资金费{rate*100:.4f}%多头过热→做空"
        return 0, "NEUTRAL", ""

    # ── 信号D：币安官方公告 ───────────────────────────────────
    def _check_announcement(self, symbol: str, feed) -> Tuple[int, str, str]:
        """新币上线/新合约公告：强LONG信号"""
        from signal_bot.config import SCORE_BINANCE_ANNOUNCE
        title = feed.check_binance_announcement(symbol)
        if title:
            return SCORE_BINANCE_ANNOUNCE, "LONG", f"币安公告：{title[:40]}"
        return 0, "NEUTRAL", ""

    # ── 信号E：爆仓集群（4H振幅>8%） ───────────────────────
    def _check_liq_cluster(self, symbol: str, feed) -> Tuple[int, str, str]:
        """4H振幅>8%区间 = 爆仓密集区"""
        from signal_bot.config import SCORE_LIQ_CLUSTER, LIQ_CLUSTER_DIST, SECONDARY_TF
        bars = feed.get_ohlcv(symbol, SECONDARY_TF, limit=4)
        if not bars or len(bars) < 2:
            return 0, "NEUTRAL", ""
        # 检测最近3根4H K线
        for i in range(max(0, len(bars)-3), len(bars)):
            h, l = bars[i][2], bars[i][3]
            swing = (h - l) / l if l > 0 else 0
            if swing > LIQ_CLUSTER_DIST:
                # 上影线更长→上方集群→LONG；下影线更长→下方集群→SHORT
                mid   = (h + l) / 2
                close = bars[i][4]
                direction = "LONG" if close > mid else "SHORT"
                return SCORE_LIQ_CLUSTER, direction, f"4H振幅{swing*100:.1f}%→爆仓密集区"
        return 0, "NEUTRAL", ""
