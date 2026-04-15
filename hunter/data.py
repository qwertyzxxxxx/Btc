"""
data.py — 所有数据获取集中在这里
其他模块只调用这里的函数，不直接碰交易所API
"""
import time
import ccxt
import pandas as pd
import logging

from config import BINANCE_API_KEY, BINANCE_SECRET, PROXY, MAJOR_SYMBOLS

log = logging.getLogger(__name__)

# 初始化币安合约交易所（U本位永续）
# 使用 binanceusdm 直接走 fapi.binance.com，避免 ccxt 加载现货市场
# K线、行情、资金费率全是公开接口，不需要 API Key
_exch_cfg: dict = {
    "enableRateLimit": True,
    "timeout": 15000,           # 每次请求超时15秒
    "options": {"defaultType": "future"},
}
if PROXY:
    _exch_cfg["proxies"] = PROXY

# 优先用 binanceusdm（合约专用），兼容回退到 binance+future
try:
    exchange = ccxt.binanceusdm(_exch_cfg)   # type: ignore[attr-defined]
except AttributeError:
    exchange = ccxt.binance(_exch_cfg)


# ── K线本地缓存（5分钟内复用同币同周期数据，大幅减少流量）──
_kline_cache: dict[str, tuple[pd.DataFrame, float]] = {}
_KLINE_CACHE_TTL = 300   # 秒，扫描间隔10分钟，缓存5分钟内数据可复用

_RETRY_TIMES   = 3
_RETRY_WAIT    = 5   # 秒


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
    5分钟内同币同周期命中缓存直接返回（节省流量）
    """
    cache_key = f"{symbol}_{timeframe}"
    now = time.time()

    # 命中缓存
    if cache_key in _kline_cache:
        cached_df, cached_ts = _kline_cache[cache_key]
        if now - cached_ts < _KLINE_CACHE_TTL:
            log.debug(f"[{symbol}] {timeframe}缓存命中，剩余{int(_KLINE_CACHE_TTL-(now-cached_ts))}s")
            return cached_df

    # 带重试的实际请求
    for attempt in range(_RETRY_TIMES):
        try:
            raw = exchange.fetch_ohlcv(_sym_to_ccxt(symbol), timeframe, limit=limit)
            if not raw:
                return None
            df = pd.DataFrame(raw, columns=["ts", "open", "high", "low", "close", "volume"])
            df = df.astype({"open": float, "high": float, "low": float,
                            "close": float, "volume": float})
            _kline_cache[cache_key] = (df, now)   # 写入缓存
            return df
        except Exception as e:
            if attempt < _RETRY_TIMES - 1:
                log.debug(f"[{symbol}] {timeframe}K线第{attempt+1}次失败，5秒后重试: {e}")
                time.sleep(_RETRY_WAIT)
            else:
                log.error(f"[{symbol}] {timeframe}K线获取失败（三次重试耗尽）: {e}")
                return None
    return None


def get_funding(symbol: str) -> float:
    """获取当前资金费率（返回小数，如 0.0001 = 0.01%）"""
    for attempt in range(_RETRY_TIMES):
        try:
            info = exchange.fetch_funding_rate(_sym_to_perp(symbol))
            return float(info.get("fundingRate", 0) or 0)
        except Exception as e:
            if attempt < _RETRY_TIMES - 1:
                time.sleep(_RETRY_WAIT)
            else:
                log.debug(f"[{symbol}] 资金费率获取失败（三次重试耗尽）: {e}")
                return 0.0
    return 0.0


def get_24h_change(symbol: str) -> float:
    """获取24H涨跌幅（返回小数，如 0.15 = 15%）"""
    for attempt in range(_RETRY_TIMES):
        try:
            ticker = exchange.fetch_ticker(_sym_to_ccxt(symbol))
            pct = ticker.get("percentage")
            return float(pct or 0) / 100
        except Exception as e:
            if attempt < _RETRY_TIMES - 1:
                time.sleep(_RETRY_WAIT)
            else:
                log.debug(f"[{symbol}] 24H涨跌幅获取失败（三次重试耗尽）: {e}")
                return 0.0
    return 0.0


def _pct_from_ticker(v: dict) -> float | None:
    """
    从 ticker 字典提取涨跌幅（百分比 → 小数）
    ccxt 的 percentage 字段已是百分数（如 5.23），需除以100
    Binance 合约可能用 info.priceChangePercent 字段
    """
    pct = v.get("percentage")
    if pct is not None:
        return float(pct) / 100

    # 尝试从原始 info 里取
    info = v.get("info") or {}
    raw = info.get("priceChangePercent")
    if raw is not None:
        try:
            return float(raw) / 100
        except Exception:
            pass

    # 最后用 change/last 计算
    chg  = v.get("change")
    last = v.get("last")
    if chg and last and last != 0:
        return float(chg) / float(last)

    return None


def get_alt_symbols(top_n: int = 15) -> list[tuple[str, float, int]]:
    """
    实时抓取涨跌榜
    返回：[(symbol, change_pct, rank), ...]
    涨榜前N + 跌榜前N，排除主流币，去重
    rank: 正数=涨榜名次，负数=跌榜名次

    兼容 Binance 合约的两种 key 格式：
      BTC/USDT       (现货/简化)
      BTC/USDT:USDT  (永续合约标准格式)
    """
    for attempt in range(_RETRY_TIMES):
        try:
            tickers = exchange.fetch_tickers()

            def to_symbol(k: str) -> str:
                """BTC/USDT 或 BTC/USDT:USDT  →  BTCUSDT"""
                base = k.split("/")[0]
                return f"{base}USDT"

            # 接受含 /USDT 的所有 key（含 :USDT 后缀的合约）
            usdt_tickers: list[tuple[str, float]] = []
            for k, v in tickers.items():
                if "/USDT" not in k:
                    continue
                pct = _pct_from_ticker(v)
                if pct is None:
                    continue
                usdt_tickers.append((k, pct))

            exclude = set(MAJOR_SYMBOLS)
            sorted_all = sorted(usdt_tickers, key=lambda x: x[1], reverse=True)

            gainers: list[tuple[str, float, int]] = []
            losers:  list[tuple[str, float, int]] = []

            for k, pct in sorted_all:
                sym = to_symbol(k)
                if sym in exclude:
                    continue
                if len(gainers) < top_n:
                    gainers.append((sym, pct, len(gainers) + 1))

            for k, pct in reversed(sorted_all):
                sym = to_symbol(k)
                if sym in exclude:
                    continue
                if len(losers) < top_n:
                    losers.append((sym, pct, -(len(losers) + 1)))

            # 去重（涨榜优先保留rank）
            seen:   set[str] = set()
            result: list[tuple[str, float, int]] = []
            for sym, chg, rank in gainers + losers:
                if sym not in seen:
                    seen.add(sym)
                    result.append((sym, chg, rank))

            log.info(f"山寨榜单：涨榜{len(gainers)}个 跌榜{len(losers)}个 合并{len(result)}个")
            return result

        except Exception as e:
            if attempt < _RETRY_TIMES - 1:
                log.debug(f"获取涨跌榜第{attempt+1}次失败，5秒后重试: {e}")
                time.sleep(_RETRY_WAIT)
            else:
                log.error(f"获取涨跌榜失败（三次重试耗尽）: {e}")
                return []
    return []
