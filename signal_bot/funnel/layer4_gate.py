"""
V10.8.8 — 第四层：摸顶/Gamma门控
检测 RAVE 类暴涨（24H>80%）和 Gamma 挤压（OI+价格双涨）。
不直接丢弃信号，而是附加 short_blocked 封禁标记。
"""
import logging

logger = logging.getLogger(__name__)


class TopGate:
    """摸顶封禁 + Gamma挤压检测"""

    def check(self, symbol: str, direction: str,
              binance_feed) -> dict:
        """
        返回：{
          short_blocked: bool,
          block_reason: str,
          warning_label: str,
        }
        """
        from signal_bot.config import (
            RAVE_SURGE_THRESHOLD, RAVE_BUY_RATIO,
            GAMMA_OI_SURGE_PCT, GAMMA_PRICE_SURGE_PCT,
            EXHAUSTION_GAIN_3DAY, EXHAUSTION_VOL_RATIO,
        )
        short_blocked = False
        reasons       = []

        # ── 规则1：24H涨幅>80%（RAVE类暴涨）────────────────
        try:
            pct24 = binance_feed.get_24h_price_change(symbol)   # -1~1之间
            if pct24 > RAVE_SURGE_THRESHOLD:
                # 子检查1：4H量价衰竭未确认 → 禁空
                vol_ok   = binance_feed.check_volume_exhaustion(symbol)
                price_ok = binance_feed.check_price_stagnation(symbol)
                if not (vol_ok and price_ok):
                    short_blocked = True
                    reasons.append(f"24H涨{pct24*100:.0f}%，量价衰竭未确认")

                # 子检查2：买力>55% → 禁空
                buy_ratio = binance_feed.get_buy_ratio(symbol)
                if buy_ratio > RAVE_BUY_RATIO:
                    short_blocked = True
                    reasons.append(f"买力{buy_ratio*100:.0f}%>55%，大额净入金封禁")
        except Exception as e:
            logger.debug(f"[Layer4] {symbol} RAVE检测失败: {e}")

        # ── 规则2：OI+价格双涨（Gamma挤压）──────────────────
        try:
            oi     = binance_feed.get_oi_change(symbol)
            pct4h  = binance_feed.get_4h_price_change(symbol)
            if (oi.get("change_pct", 0) > GAMMA_OI_SURGE_PCT and
                    pct4h > GAMMA_PRICE_SURGE_PCT):
                short_blocked = True
                reasons.append(f"OI+价格双涨，Gamma挤压中")
        except Exception as e:
            logger.debug(f"[Layer4] {symbol} Gamma检测失败: {e}")

        warning_label = " | ".join(reasons) if reasons else ""
        if short_blocked:
            logger.info(f"[Layer4] {symbol} 空单封禁: {warning_label}")

        return {
            "short_blocked": short_blocked,
            "block_reason":  warning_label,
            "warning_label": f"⚠️ 空单封禁：{warning_label}" if short_blocked else "",
        }
