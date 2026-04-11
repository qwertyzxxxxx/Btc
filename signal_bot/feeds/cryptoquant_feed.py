"""
V10.8.8 — 数据采集层：CryptoQuant（链上数据）
Base URL: https://api.cryptoquant.com/v1
认证：Bearer Token
缓存策略：CQ_CACHE_SECONDS（默认3600s = 1小时）本地缓存，避免频繁消耗API额度。
熔断器：连续3次失败 → 休眠10分钟。
"""
import os, sys, time, requests, logging
from typing import Optional

logger = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from signal_bot.config import (
    API_MAX_FAIL_COUNT, API_SLEEP_SECONDS,
    CQ_CACHE_SECONDS, CQ_NETFLOW_HOURS,
)

def _normalize_proxy(raw: str) -> str:
    raw = raw.strip()
    if not raw or raw.startswith("http"):
        return raw
    parts = raw.split(":")
    if len(parts) == 4:
        host, port, user, passwd = parts
        return f"http://{user}:{passwd}@{host}:{port}"
    return f"http://{raw}"

_PROXY_URL = _normalize_proxy(os.environ.get("PROXY_URL", ""))
_PROXIES   = {"http": _PROXY_URL, "https": _PROXY_URL} if _PROXY_URL else {}


class CryptoQuantFeed:
    """
    CryptoQuant链上数据采集器（1小时本地缓存，节省API额度）。
    涵盖：交易所净流量/巨鲸比例/矿工流向/稳定币流入/SSR/SOPR
    """

    BASE_URL = "https://api.cryptoquant.com/v1"

    def __init__(self):
        key = os.environ.get("CRYPTOQUANT_KEY", "")
        self._headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type":  "application/json",
        }
        self._cache: dict = {}           # path → {"data": ..., "ts": float}
        self._fail_count    = 0
        self._circuit_open  = False
        self._circuit_until = 0.0

    def _circuit_check(self) -> bool:
        if self._circuit_open:
            if time.time() < self._circuit_until:
                return True
            self._circuit_open = False
            self._fail_count   = 0
            logger.info("[CryptoQuantFeed] 熔断恢复")
        return False

    def _on_fail(self, method: str):
        self._fail_count += 1
        if self._fail_count >= API_MAX_FAIL_COUNT:
            self._circuit_open  = True
            self._circuit_until = time.time() + API_SLEEP_SECONDS
            logger.error(f"[CryptoQuantFeed] {method} 连续失败，熔断{API_SLEEP_SECONDS//60}分钟")
            try:
                from signal_bot.output.notifier import push_api_alert
                push_api_alert("CryptoQuant", method)
            except Exception:
                pass

    def _on_success(self):
        self._fail_count = 0

    def _get(self, path: str, params: dict = None, use_cache: bool = True) -> Optional[dict]:
        """带本地缓存的GET请求（默认缓存1小时）"""
        if self._circuit_check():
            return None

        cache_key = f"{path}?{sorted((params or {}).items())}"
        if use_cache and cache_key in self._cache:
            entry = self._cache[cache_key]
            if time.time() - entry["ts"] < CQ_CACHE_SECONDS:
                return entry["data"]  # 直接返回缓存

        try:
            r = requests.get(
                f"{self.BASE_URL}{path}",
                headers=self._headers,
                params=params or {},
                proxies=_PROXIES,
                timeout=15,
            )
            r.raise_for_status()
            data = r.json()
            if use_cache:
                self._cache[cache_key] = {"data": data, "ts": time.time()}
            self._on_success()
            return data
        except Exception as e:
            logger.warning(f"[CryptoQuantFeed] {path}: {str(e)[:80]}")
            self._on_fail(path)
            return None

    # ── 交易所净流量（正=净流入=抛压，负=净流出=囤币）──────────
    def get_exchange_netflow(self, coin: str = "btc", hours: int = 1) -> Optional[float]:
        """返回过去N小时净流量总和（单位：枚）"""
        data = self._get(f"/{coin.lower()}/exchange-flows/netflow", {
            "window":   "hour",
            "limit":    hours,
            "exchange": "all",
        })
        if not data:
            return None
        flows = data.get("result", {}).get("data", [])
        if not flows:
            return None
        return sum(float(f.get("value", 0)) for f in flows[-hours:])

    def get_btc_netflow_status(self, hours: int = None) -> str:
        """
        判断BTC连续N小时净流向。
        返回："outflow" / "inflow" / "mixed" / "unknown"
        """
        hours = hours or CQ_NETFLOW_HOURS
        data  = self._get("/btc/exchange-flows/netflow", {
            "window":   "hour",
            "limit":    hours,
            "exchange": "all",
        })
        if not data:
            return "unknown"
        flows = data.get("result", {}).get("data", [])
        if len(flows) < hours:
            return "unknown"
        recent = flows[-hours:]
        out_count = sum(1 for f in recent if float(f.get("value", 0)) < 0)
        if out_count >= hours:
            return "outflow"
        if out_count == 0:
            return "inflow"
        return "mixed"

    # ── 交易所巨鲸比例 ────────────────────────────────────────
    def get_exchange_whale_ratio(self, coin: str = "btc") -> Optional[float]:
        """Top10大额流入占总流入比例；>0.85=巨鲸主导"""
        data = self._get(f"/{coin.lower()}/flow-indicator/exchange-whale-ratio", {
            "window": "hour",
            "limit":  1,
        })
        if not data:
            return None
        rows = data.get("result", {}).get("data", [])
        return float(rows[-1]["value"]) if rows else None

    # ── 矿工→交易所流量（BTC专用）────────────────────────────
    def get_miner_to_exchange_flow(self, hours: int = 4) -> Optional[float]:
        """矿工向交易所转账总量（单位：BTC）；大=即将卖出"""
        data = self._get("/btc/miner-flows/miner-to-exchange", {
            "window": "hour",
            "limit":  hours,
        })
        if not data:
            return None
        rows = data.get("result", {}).get("data", [])
        return sum(float(r.get("value", 0)) for r in rows[-hours:]) if rows else None

    # ── 稳定币流入变化（USDT买盘弹药）───────────────────────
    def get_stablecoin_inflow_change(self) -> Optional[float]:
        """
        USDT今日流入 vs 昨日流入变化率。
        正值>10%=买盘充裕（看多信号）。
        """
        data = self._get("/usdt/exchange-flows/inflow", {
            "window": "day",
            "limit":  2,
        })
        if not data:
            return None
        rows = data.get("result", {}).get("data", [])
        if len(rows) < 2:
            return None
        today     = float(rows[-1].get("value", 0))
        yesterday = float(rows[-2].get("value", 1))
        return (today - yesterday) / yesterday if yesterday > 0 else 0.0

    # ── SSR 历史分位（稳定币供应比率）────────────────────────
    def get_ssr_percentile(self) -> float:
        """
        取一年SSR历史数据算分位。
        返回0~1；<0.20=历史低位=稳定币充裕=看多背景。
        """
        data = self._get("/usdt/market-indicator/ssr", {
            "window": "day",
            "limit":  365,
        })
        if not data:
            return 0.5
        rows   = data.get("result", {}).get("data", [])
        values = [float(r["value"]) for r in rows if r.get("value")]
        if not values:
            return 0.5
        current = values[-1]
        below   = sum(1 for v in values if v <= current)
        return below / len(values)

    # ── SOPR（已花费输出利润率）──────────────────────────────
    def get_sopr(self, coin: str = "btc") -> Optional[float]:
        """
        <1.0=大多数人亏损卖出（接近底部信号）
        >1.05=大多数人获利了结（注意回调）
        """
        data = self._get(f"/{coin.lower()}/market-indicator/sopr", {
            "window": "hour",
            "limit":  1,
        })
        if not data:
            return None
        rows = data.get("result", {}).get("data", [])
        return float(rows[-1]["value"]) if rows else None

    # ── 健康探针 ──────────────────────────────────────────────
    def health_check(self) -> bool:
        data = self._get("/btc/exchange-flows/netflow", {"window": "hour", "limit": 1}, use_cache=False)
        return data is not None
