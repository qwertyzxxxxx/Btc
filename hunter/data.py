"""
data.py — 所有数据获取集中在这里
其他模块只调用这里的函数，不直接碰交易所API
"""
import ccxt
import pandas as pd
import logging

from config import BINANCE_API_KEY, BINANCE_SECRET, PROXY, MAJOR_SYMBOLS

log = logging.getLogger(__name__)

# 初始化币安合约交易所（U本位永续）
exchange = ccxt.binance({
    "apiKey":  BINANCE_API_KEY,
    "secret":  BINANCE_SECRET,
    "options": {"defaultType": "future"},
    "proxies": PROXY,
    "enableRateLimit": True,
})


def _sym_to_ccxt(symbol: str) -> str:
    """BTCUSDT → BTC/USDT（ccxt永续合约格式）"""
    base = symbol.replace("USDT", "")
    return f"{base}/USDT"


def _sym_to_perp(symbol: str) -> str:
    """BTCUSDT → BTC/USDT:USDT（资金费率用这个格式）"""
    base = symbol.replace("USDT", "")
    return f"{base}/USDT:USDT"


def get_df(symbol: str, timeframe: str, limit: int) -> pd.DataFrame | None:
    """
    获取K线DataFrame
    返回列：ts / open / high / low / close / volume
    """
    try:
        data = exchange.fetch_ohlcv(_sym_to_ccxt(symbol), timeframe, limit=limit)
        if not data:
            return None
        df = pd.DataFrame(data, columns=["ts", "open", "high", "low", "close", "volume"])
        df = df.astype({"open": float, "high": float, "low": float,
                        "close": float, "volume": float})
        return df
    except Exception as e:
        log.error(f"[{symbol}] {timeframe}K线获取失败: {e}")
        return None


def get_funding(symbol: str) -> float:
    """获取当前资金费率（返回小数，如 0.0001 = 0.01%）"""
    try:
        info = exchange.fetch_funding_rate(_sym_to_perp(symbol))
        return float(info.get("fundingRate", 0) or 0)
    except Exception as e:
        log.debug(f"[{symbol}] 资金费率获取失败: {e}")
        return 0.0


def get_24h_change(symbol: str) -> float:
    """获取24H涨跌幅（返回小数，如 0.15 = 15%）"""
    try:
        ticker = exchange.fetch_ticker(_sym_to_ccxt(symbol))
        pct = ticker.get("percentage")
        return float(pct or 0) / 100
    except Exception as e:
        log.debug(f"[{symbol}] 24H涨跌幅获取失败: {e}")
        return 0.0


def get_alt_symbols(top_n: int = 15) -> list[tuple[str, float, int]]:
    """
    实时抓取涨跌榜
    返回：[(symbol, change_pct, rank), ...]
    涨榜前N + 跌榜前N，排除主流币，去重
    rank: 正数=涨榜名次，负数=跌榜名次
    """
    try:
        tickers = exchange.fetch_tickers()
        # 只看USDT永续合约，有涨跌幅数据的
        usdt_futures = {
            k: v for k, v in tickers.items()
            if k.endswith("/USDT") and v.get("percentage") is not None
        }
        exclude = set(MAJOR_SYMBOLS)

        def to_symbol(k: str) -> str:
            return k.replace("/USDT", "USDT")

        sorted_all = sorted(
            usdt_futures.items(),
            key=lambda x: x[1]["percentage"],
            reverse=True
        )

        gainers: list[tuple[str, float, int]] = []
        losers:  list[tuple[str, float, int]] = []

        for k, v in sorted_all:
            sym = to_symbol(k)
            if sym in exclude:
                continue
            if len(gainers) < top_n:
                gainers.append((sym, float(v["percentage"]) / 100, len(gainers) + 1))

        for k, v in reversed(sorted_all):
            sym = to_symbol(k)
            if sym in exclude:
                continue
            if len(losers) < top_n:
                losers.append((sym, float(v["percentage"]) / 100, -(len(losers) + 1)))

        # 去重（涨榜优先保留rank）
        seen: set[str] = set()
        result: list[tuple[str, float, int]] = []
        for sym, chg, rank in gainers + losers:
            if sym not in seen:
                seen.add(sym)
                result.append((sym, chg, rank))

        log.info(f"山寨榜单：涨榜{len(gainers)}个 跌榜{len(losers)}个 合并{len(result)}个")
        return result

    except Exception as e:
        log.error(f"获取涨跌榜失败: {e}")
        return []
