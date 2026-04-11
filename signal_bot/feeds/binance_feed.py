"""
V10.8.8 — 数据采集层：币安（K线/成交量/公告/OI/Ticker）
主战周期 1H，辅助周期 4H。
所有方法均包含 try-except 容错，连续失败自动触发熔断报警。
"""
import os, sys, time, math, requests, ccxt, logging
from datetime import datetime, timezone, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

# 引用上级目录，允许 from signal_bot.config import ... 调用
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from signal_bot.config import (
    ALTCOIN_MIN_VOLUME_USDT, ALTCOIN_TOP_N, ALTCOIN_SCAN_DELAY,
    MAJOR_SYMBOLS, MACRO_SYMBOLS,
    PRIMARY_TF, SECONDARY_TF,
    API_MAX_FAIL_COUNT, API_SLEEP_SECONDS,
)


def _normalize_proxy(raw: str) -> str:
    """将 host:port:user:pass 格式规范化为 http://user:pass@host:port"""
    raw = raw.strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    parts = raw.split(":")
    if len(parts) == 4:
        host, port, user, passwd = parts
        logger.info(f"[代理] 格式修正 → {host}:{port}")
        return f"http://{user}:{passwd}@{host}:{port}"
    return f"http://{raw}"


_RAW_PROXY = os.environ.get("PROXY_URL", "").strip()
PROXY_URL  = _normalize_proxy(_RAW_PROXY)
PROXIES    = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else {}


class BinanceFeed:
    """
    币安 ccxt 封装：
    - 合约行情（期货）
    - 现货行情（回退）
    - 公告抓取（5分钟缓存）
    - 熔断器：连续失败≥3次 → 休眠10分钟 → 推送REPORT告警
    """

    def __init__(self):
        # 期货交易所
        self.ex_futures = ccxt.binance({
            "apiKey":  os.environ.get("BINANCE_KEY", ""),
            "secret":  os.environ.get("BINANCE_SECRET", ""),
            "options": {"defaultType": "future"},
            "timeout": 20000,
            "proxies": PROXIES,
            "enableRateLimit": True,
        })
        # 现货交易所（备用回退）
        self.ex_spot = ccxt.binance({
            "apiKey":  os.environ.get("BINANCE_KEY", ""),
            "secret":  os.environ.get("BINANCE_SECRET", ""),
            "options": {"defaultType": "spot"},
            "timeout": 20000,
            "proxies": PROXIES,
            "enableRateLimit": True,
        })
        # 公告缓存（5分钟TTL）
        self._announce_cache: dict = {"data": [], "ts": 0}
        self._announce_ttl   = 300
        # 熔断状态
        self._fail_count     = 0
        self._circuit_open   = False
        self._circuit_until  = 0.0

    # ── 熔断器检查 ────────────────────────────────────────────
    def _circuit_check(self) -> bool:
        """返回True=熔断中，应跳过请求"""
        if self._circuit_open:
            if time.time() < self._circuit_until:
                return True
            else:
                self._circuit_open  = False
                self._fail_count    = 0
                logger.info("[BinanceFeed] 熔断恢复，重新上线")
        return False

    def _on_fail(self, method_name: str):
        """记录失败，达到阈值触发熔断"""
        self._fail_count += 1
        if self._fail_count >= API_MAX_FAIL_COUNT:
            self._circuit_open  = True
            self._circuit_until = time.time() + API_SLEEP_SECONDS
            logger.error(f"[BinanceFeed] {method_name} 连续{API_MAX_FAIL_COUNT}次失败，熔断{API_SLEEP_SECONDS//60}分钟")
            # 推送熔断告警（延迟导入避免循环依赖）
            try:
                from signal_bot.output.notifier import push_api_alert
                push_api_alert("Binance", method_name)
            except Exception:
                pass

    def _on_success(self):
        self._fail_count = 0

    # ── 工具：symbol 格式转换 ─────────────────────────────────
    @staticmethod
    def _to_ccxt(symbol: str) -> str:
        if "USDT" in symbol and "/" not in symbol:
            return symbol.replace("USDT", "/USDT:USDT")
        return symbol

    @staticmethod
    def _to_spot_ccxt(symbol: str) -> str:
        if "USDT" in symbol and "/" not in symbol:
            return symbol.replace("USDT", "/USDT")
        return symbol

    # ── OHLCV 抓取（期货优先，现货回退）────────────────────────
    def get_ohlcv(self, symbol: str, tf: str = "1h", limit: int = 22) -> Optional[list]:
        """返回 ccxt 标准OHLCV列表，失败返回None"""
        if self._circuit_check():
            return None
        sym = self._to_ccxt(symbol)
        try:
            bars = self.ex_futures.fetch_ohlcv(sym, tf, limit=limit)
            self._on_success()
            return bars
        except Exception:
            pass
        # 现货回退
        try:
            bars = self.ex_spot.fetch_ohlcv(self._to_spot_ccxt(symbol), tf, limit=limit)
            self._on_success()
            return bars
        except Exception as e:
            logger.warning(f"[BinanceFeed] ohlcv {symbol} {tf}: {str(e)[:80]}")
            self._on_fail("get_ohlcv")
            return None

    # ── 当前价格 ──────────────────────────────────────────────
    def get_current_price(self, symbol: str) -> float:
        if self._circuit_check():
            return 0.0
        sym = self._to_ccxt(symbol)
        try:
            tk = self.ex_futures.fetch_ticker(sym)
            self._on_success()
            return float(tk.get("last") or 0)
        except Exception as e:
            logger.warning(f"[BinanceFeed] price {symbol}: {str(e)[:60]}")
            self._on_fail("get_current_price")
            return 0.0

    # ── 24H Ticker（涨幅/成交量）──────────────────────────────
    def get_ticker(self, symbol: str) -> dict:
        if self._circuit_check():
            return {}
        sym = self._to_ccxt(symbol)
        try:
            tk = self.ex_futures.fetch_ticker(sym)
            self._on_success()
            return tk
        except Exception as e:
            logger.warning(f"[BinanceFeed] ticker {symbol}: {str(e)[:60]}")
            self._on_fail("get_ticker")
            return {}

    def get_24h_volume(self, symbol: str) -> float:
        """24H成交额（USDT）"""
        tk = self.get_ticker(symbol)
        return float(tk.get("quoteVolume") or 0)

    def get_24h_price_change(self, symbol: str) -> float:
        """24H价格涨跌幅（0.80 = +80%）"""
        tk = self.get_ticker(symbol)
        pct = tk.get("percentage") or 0
        return float(pct) / 100.0

    def get_4h_price_change(self, symbol: str) -> float:
        """4H价格变化率"""
        bars = self.get_ohlcv(symbol, SECONDARY_TF, limit=2)
        if not bars or len(bars) < 2:
            return 0.0
        prev  = bars[-2][1]  # open
        cur   = bars[-1][4]  # close
        return (cur - prev) / prev if prev > 0 else 0.0

    # ── ATR 计算（True Range 均值，20根1H）───────────────────
    def get_atr(self, symbol: str, period: int = 20) -> float:
        bars = self.get_ohlcv(symbol, PRIMARY_TF, limit=period + 1)
        if not bars or len(bars) < 2:
            return 0.0
        trs = []
        for i in range(1, len(bars)):
            h     = bars[i][2]
            l     = bars[i][3]
            prev_c = bars[i-1][4]
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
            trs.append(tr)
        return sum(trs) / len(trs) if trs else 0.0

    # ── 量价衰竭检测（4H级别）───────────────────────────────
    def check_volume_exhaustion(self, symbol: str) -> bool:
        """返回True=量能已萎缩（允许摸顶）"""
        bars = self.get_ohlcv(symbol, SECONDARY_TF, limit=4)
        if not bars or len(bars) < 3:
            return False
        cur_vol   = bars[-1][5]
        prev_avg  = (bars[-3][5] + bars[-2][5]) / 2
        return cur_vol < prev_avg * 0.60  # 量萎缩至前2根均值60%以下

    def check_price_stagnation(self, symbol: str) -> bool:
        """返回True=价格滞涨（收盘≤前一根收盘）"""
        bars = self.get_ohlcv(symbol, SECONDARY_TF, limit=3)
        if not bars or len(bars) < 2:
            return False
        return bars[-1][4] <= bars[-2][4]

    # ── 买力估算（近似：上涨K线占比）──────────────────────────
    def get_buy_ratio(self, symbol: str) -> float:
        bars = self.get_ohlcv(symbol, PRIMARY_TF, limit=4)
        if not bars:
            return 0.5
        up = sum(1 for b in bars if b[4] >= b[1])
        return up / len(bars)

    # ── 全市场USDT永续合约列表 ────────────────────────────────
    def get_all_usdt_perps(self) -> list:
        try:
            markets = self.ex_futures.load_markets()
            result  = []
            for k, v in markets.items():
                if (v.get("quote") == "USDT" and
                        v.get("type") in ("swap","future") and
                        v.get("linear")):
                    base = v["base"] + "USDT"
                    result.append(base)
            self._on_success()
            return result
        except Exception as e:
            logger.error(f"[BinanceFeed] load_markets 失败: {e}")
            self._on_fail("get_all_usdt_perps")
            return []

    # ── 资金费率 ──────────────────────────────────────────────
    def get_funding_rate(self, symbol: str) -> Optional[float]:
        if self._circuit_check():
            return None
        sym = self._to_ccxt(symbol)
        try:
            info = self.ex_futures.fetch_funding_rate(sym)
            self._on_success()
            return float(info.get("fundingRate") or 0)
        except Exception as e:
            logger.warning(f"[BinanceFeed] funding {symbol}: {str(e)[:60]}")
            self._on_fail("get_funding_rate")
            return None

    # ── OI 变化 ───────────────────────────────────────────────
    def get_oi_change(self, symbol: str) -> dict:
        if self._circuit_check():
            return {"gamma_squeeze": False, "pct24": 0, "oi_val": 0}
        sym = self._to_ccxt(symbol)
        try:
            oi_info = self.ex_futures.fetch_open_interest(sym)
            oi_val  = float(oi_info.get("openInterestAmount") or 0)
            tk      = self.ex_futures.fetch_ticker(sym)
            pct24   = float(tk.get("percentage") or 0) / 100.0
            gamma   = abs(pct24) > 0.10  # 24H涨跌>10%触发Gamma检测
            self._on_success()
            return {
                "gamma_squeeze": gamma,
                "pct24":         round(pct24 * 100, 2),
                "oi_val":        round(oi_val, 0),
                "change_pct":    pct24,
            }
        except Exception as e:
            logger.warning(f"[BinanceFeed] oi {symbol}: {str(e)[:60]}")
            self._on_fail("get_oi_change")
            return {"gamma_squeeze": False, "pct24": 0, "oi_val": 0, "change_pct": 0}

    # ── 币安官方公告（5分钟缓存）─────────────────────────────
    def get_binance_announcements(self) -> list:
        if time.time() - self._announce_cache["ts"] < self._announce_ttl:
            return self._announce_cache["data"]
        url = (
            "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
            "?type=1&pageNo=1&pageSize=20"
        )
        try:
            r = requests.get(url, proxies=PROXIES, timeout=15,
                             headers={"User-Agent": "Mozilla/5.0"})
            items = r.json().get("data", {}).get("articles", [])
            self._announce_cache = {"data": items, "ts": time.time()}
            self._on_success()
            return items
        except Exception as e:
            logger.warning(f"[BinanceFeed] 公告抓取失败: {e}")
            return self._announce_cache["data"]

    def check_binance_announcement(self, coin: str) -> Optional[str]:
        """有命中公告返回公告标题，否则返回None"""
        articles = self.get_binance_announcements()
        base = coin.replace("USDT", "").upper()
        for a in articles:
            title = (a.get("title") or "").upper()
            if base in title:
                return a.get("title", "")[:60]
        return None
