"""
V10.8.8 — 第三层：CoinGlass轧空加分（仅ALTCOIN轨道）
价格上方3%空单簇>$20M → +15分（总分上限115）
同时判断 DUMP防御：资金费高 + OI暴增
"""
import logging

logger = logging.getLogger(__name__)


class CoinglassBooster:
    """仅对ALTCOIN轨道生效，轧空加分 + DUMP防御标记"""

    def boost(self, symbol: str, score: int, direction: str,
              track: str, binance_feed, coinglass_feed) -> dict:
        """
        返回：{
          final_score: int,       加分后总分（上限115）
          squeeze_bonus: int,     本次加了多少分
          squeeze_alert: bool,    是否触发轧空
          dump_defense: bool,     是否附加DUMP防御
          squeeze_detail: str,    轧空描述
        }
        """
        from signal_bot.config import (
            COINGLASS_SHORT_SQUEEZE_SCORE,
            COINGLASS_SHORT_CLUSTER_MIN_USD,
            TOTAL_MAX_SCORE,
            DUMP_DEFENSE_FUNDING_HIGH,
            DUMP_DEFENSE_OI_SURGE_PCT,
        )
        # 非ALTCOIN轨道直接跳过
        if track != "ALTCOIN":
            return {
                "final_score":  score,
                "squeeze_bonus": 0,
                "squeeze_alert": False,
                "dump_defense": False,
                "squeeze_detail": "",
            }

        squeeze_bonus  = 0
        squeeze_alert  = False
        dump_defense   = False
        squeeze_detail = ""

        # ── 轧空检测：价格上方3%内空单簇>$20M ──────────────
        try:
            price = binance_feed.get_current_price(symbol)
            if price > 0:
                heatmap = coinglass_feed.get_liquidation_heatmap(symbol, price)
                if heatmap.get("squeeze_alert"):
                    squeeze_bonus  = COINGLASS_SHORT_SQUEEZE_SCORE
                    squeeze_alert  = True
                    squeeze_detail = (
                        f"🚀 轧空预警：上方"
                        f"${heatmap.get('short_cluster_usd',0)/1e6:.1f}M空单待爆"
                    )
                    logger.info(f"[Layer3] {symbol} 轧空+{squeeze_bonus} {squeeze_detail}")
        except Exception as e:
            logger.debug(f"[Layer3] {symbol} 热力图获取失败: {e}")

        # ── DUMP防御：资金费高 + OI暴增 ────────────────────
        try:
            funding = binance_feed.get_funding_rate(symbol) or 0
            oi_data = coinglass_feed.get_oi_change(symbol) or {}
            if (funding > DUMP_DEFENSE_FUNDING_HIGH and
                    oi_data.get("change_pct", 0) > DUMP_DEFENSE_OI_SURGE_PCT):
                dump_defense = True
                logger.info(f"[Layer3] {symbol} DUMP防御激活：资金费{funding*100:.4f}%")
        except Exception as e:
            logger.debug(f"[Layer3] {symbol} DUMP防御检测失败: {e}")

        final_score = min(score + squeeze_bonus, TOTAL_MAX_SCORE)
        return {
            "final_score":   final_score,
            "squeeze_bonus": squeeze_bonus,
            "squeeze_alert": squeeze_alert,
            "dump_defense":  dump_defense,
            "squeeze_detail": squeeze_detail,
        }
