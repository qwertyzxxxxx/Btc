"""
V10.8.8 — 第一层：候选池筛选
每日 00:00 BJT 刷新，生成三轨候选列表。
MAJOR/MACRO 固定，ALTCOIN 按成交量动态筛选 Top N。
"""
import time, logging
from typing import Optional

logger = logging.getLogger(__name__)


class CandidatePool:
    """
    管理三轨候选池，内部缓存避免重复 API 调用。
    """

    def __init__(self):
        self._pool: dict       = {}    # {"MAJOR":[], "MACRO":[], "ALTCOIN":[]}
        self._last_refresh_day = -1    # 上次刷新的 day-of-year

    def get(self) -> dict:
        """返回当前候选池（若未初始化则返回空池）"""
        return self._pool

    def maybe_refresh(self, binance_feed, force: bool = False):
        """
        检测是否需要每日刷新（00:00 BJT 触发一次）。
        force=True 强制刷新（初始化时调用）。
        """
        from signal_bot.config import MAJOR_SYMBOLS, MACRO_SYMBOLS
        import datetime, pytz
        now_bjt  = datetime.datetime.now(pytz.timezone("Asia/Shanghai"))
        today_day = now_bjt.timetuple().tm_yday

        if not force and now_bjt.hour != 0:
            return
        if not force and today_day == self._last_refresh_day:
            return

        logger.info("[Layer1] 刷新候选池...")
        alt = self._build_altcoin_pool(binance_feed)
        self._pool = {
            "MAJOR":   list(MAJOR_SYMBOLS),
            "MACRO":   list(MACRO_SYMBOLS),
            "ALTCOIN": alt,
        }
        self._last_refresh_day = today_day
        logger.info(
            f"[Layer1] MAJOR={len(self._pool['MAJOR'])} "
            f"MACRO={len(self._pool['MACRO'])} "
            f"ALTCOIN={len(self._pool['ALTCOIN'])}"
        )

    def _build_altcoin_pool(self, binance_feed) -> list:
        """
        1. 获取全市场USDT永续合约列表
        2. 过滤24H成交额 < 5000万USDT
        3. 排除MAJOR和MACRO
        4. 按成交量降序取Top N（ALTCOIN_TOP_N = 15）
        """
        from signal_bot.config import (
            MAJOR_SYMBOLS, MACRO_SYMBOLS,
            ALTCOIN_MIN_VOLUME_USDT, ALTCOIN_TOP_N, ALTCOIN_SCAN_DELAY,
        )
        exclude = set(MAJOR_SYMBOLS + MACRO_SYMBOLS)
        all_symbols = binance_feed.get_all_usdt_perps()
        candidates  = []

        for sym in all_symbols:
            if sym in exclude:
                continue
            try:
                vol = binance_feed.get_24h_volume(sym)
                if vol >= ALTCOIN_MIN_VOLUME_USDT:
                    candidates.append({"symbol": sym, "volume": vol})
            except Exception as e:
                logger.debug(f"[Layer1] {sym} 成交量获取失败: {e}")
            time.sleep(ALTCOIN_SCAN_DELAY)

        candidates.sort(key=lambda x: x["volume"], reverse=True)
        result = [c["symbol"] for c in candidates[:ALTCOIN_TOP_N]]
        logger.info(f"[Layer1] ALTCOIN池Top10: {result[:10]}")
        return result

    def get_scan_list(self) -> tuple:
        """
        返回 (all_symbols, track_map)
        track_map = {symbol: track}
        """
        from signal_bot.config import MAJOR_SYMBOLS, MACRO_SYMBOLS
        pool      = self._pool
        major     = pool.get("MAJOR", MAJOR_SYMBOLS)
        macro     = pool.get("MACRO", MACRO_SYMBOLS)
        altcoin   = pool.get("ALTCOIN", [])

        track_map = {}
        for s in major:   track_map[s] = "MAJOR"
        for s in macro:   track_map[s] = "MACRO"
        for s in altcoin: track_map[s] = "ALTCOIN"

        all_symbols = list(major) + list(macro) + list(altcoin)
        return all_symbols, track_map

    def pool_count(self) -> int:
        return len(self._pool.get("ALTCOIN", []))
