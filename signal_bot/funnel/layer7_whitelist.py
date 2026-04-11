"""
V10.8.8 — 第七层：频道白名单
只有 MAJOR / MACRO / ALTCOIN 三个轨道的信号才允许推送。
任何历史遗留来源（V10.3/V10.6/V10.7/RAVE）均被永久屏蔽。
"""
import logging

logger = logging.getLogger(__name__)


class ChannelWhitelist:

    def is_allowed(self, track: str) -> bool:
        """返回 True = 允许推送"""
        from signal_bot.config import VALID_TRACKS
        allowed = track in VALID_TRACKS
        if not allowed:
            logger.warning(f"[Layer7] track={track!r} 不在白名单，信号已拦截")
        return allowed
