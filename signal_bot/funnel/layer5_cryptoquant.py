"""
V10.8.8 — 第五层：CryptoQuant宏观门控
每60分钟刷新缓存（CQ_CACHE_SECONDS=3600），结果缓存在内存中。
控制MAJOR轨道的做空权限；激活SSR低位长线买入奖励标记。
"""
import time, logging
from typing import Optional

logger = logging.getLogger(__name__)


class CryptoQuantGate:
    """
    BTC连续≥4H净流出 → MAJOR轨严禁空单
    SSR历史低位20% → 激活long_bonus
    """

    def __init__(self):
        self._cache        = {}      # 缓存内容
        self._last_refresh = 0.0    # 上次刷新时间戳

    def refresh(self, cq_feed):
        """主动刷新（每次扫描前检查是否过期，过期则重新拉取）"""
        from signal_bot.config import CQ_CACHE_SECONDS
        if time.time() - self._last_refresh < CQ_CACHE_SECONDS:
            return  # 缓存未过期，跳过

        try:
            netflow_status = cq_feed.get_btc_netflow_status()
            ssr_percentile = cq_feed.get_ssr_percentile()
            self._cache = {
                "btc_netflow_status": netflow_status,
                "ssr_percentile":     ssr_percentile,
            }
            self._last_refresh = time.time()
            logger.info(
                f"[Layer5] CryptoQuant刷新：netflow={netflow_status} "
                f"ssr={ssr_percentile:.2f}"
            )
        except Exception as e:
            logger.warning(f"[Layer5] CryptoQuant刷新失败（使用旧缓存）: {e}")

    def check(self, track: str, direction: str) -> dict:
        """
        返回：{
          blocked: bool,
          block_reason: str,
          long_bonus_active: bool,
          long_bonus_label: str,
        }
        """
        from signal_bot.config import CQ_NETFLOW_HOURS, CQ_SSR_LOW_PERCENTILE
        blocked           = False
        block_reason      = ""
        long_bonus_active = False
        long_bonus_label  = ""

        netflow = self._cache.get("btc_netflow_status", "unknown")
        ssr_pct = self._cache.get("ssr_percentile", 0.5)

        # ── 规则1：BTC连续≥4H净流出 → MAJOR严禁空单 ──────
        if track == "MAJOR" and direction == "SHORT":
            if netflow == "outflow":
                blocked      = True
                block_reason = f"BTC持续净流出≥{CQ_NETFLOW_HOURS}H，禁止MAJOR空单"
                logger.info(f"[Layer5] MAJOR空单封禁：{block_reason}")

        # ── 规则2：SSR历史20%分位以下 → 激活long_bonus ──
        if ssr_pct <= CQ_SSR_LOW_PERCENTILE:
            long_bonus_active = True
            long_bonus_label  = f"💰 SSR低位({ssr_pct*100:.0f}%分位)，稳定币充裕，看多背景"

        return {
            "blocked":           blocked,
            "block_reason":      block_reason,
            "long_bonus_active": long_bonus_active,
            "long_bonus_label":  long_bonus_label,
        }
