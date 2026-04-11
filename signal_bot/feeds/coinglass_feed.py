"""
V10.8.8 — 数据采集层：CoinGlass（爆仓热力图/OI/资金费率）
Base URL: https://open-api-v4.coinglass.com
认证：coinglassSecret header
熔断器：连续3次失败 → 休眠10分钟 → 推送REPORT告警
"""
import os, sys, time, requests, logging
from typing import Optional

logger = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from signal_bot.config import API_MAX_FAIL_COUNT, API_SLEEP_SECONDS

# 代理（复用相同格式）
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


class CoinglassFeed:
    """
    CoinGlass API v4 封装。
    核心功能：爆仓热力图（轧空检测）、OI变化率、资金费率。
    """

    BASE_URL = "https://open-api-v4.coinglass.com"

    def __init__(self):
        self._key      = os.environ.get("COINGLASS_KEY", "")
        self._headers  = {
            "coinglassSecret": self._key,
            "Content-Type":    "application/json",
        }
        self._fail_count    = 0
        self._circuit_open  = False
        self._circuit_until = 0.0

    def _circuit_check(self) -> bool:
        if self._circuit_open:
            if time.time() < self._circuit_until:
                return True
            self._circuit_open = False
            self._fail_count   = 0
            logger.info("[CoinglassFeed] 熔断恢复")
        return False

    def _on_fail(self, method: str):
        self._fail_count += 1
        if self._fail_count >= API_MAX_FAIL_COUNT:
            self._circuit_open  = True
            self._circuit_until = time.time() + API_SLEEP_SECONDS
            logger.error(f"[CoinglassFeed] {method} 连续{API_MAX_FAIL_COUNT}次失败，熔断")
            try:
                from signal_bot.output.notifier import push_api_alert
                push_api_alert("CoinGlass", method)
            except Exception:
                pass

    def _on_success(self):
        self._fail_count = 0

    def _get(self, path: str, params: dict = None) -> Optional[dict]:
        if self._circuit_check():
            return None
        if not self._key:
            return None
        try:
            r = requests.get(
                f"{self.BASE_URL}{path}",
                headers=self._headers,
                params=params or {},
                proxies=_PROXIES,
                timeout=15,
            )
            r.raise_for_status()
            self._on_success()
            return r.json()
        except Exception as e:
            logger.warning(f"[CoinglassFeed] {path}: {str(e)[:80]}")
            self._on_fail(path)
            return None

    # ── 爆仓热力图 ────────────────────────────────────────────
    def get_liquidation_heatmap(self, symbol: str, price: float) -> dict:
        """
        扫描价格上方3%区间的空单强平簇。
        超过$20M触发轧空预警（squeeze_alert=True）。
        返回：{squeeze_alert, short_cluster_usd, desc, linked}
        """
        from signal_bot.config import (
            COINGLASS_SHORT_CLUSTER_MIN_USD,
            COINGLASS_SHORT_CLUSTER_RANGE,
        )
        base = symbol.replace("USDT", "")
        data = self._get("/api/futures/liquidation/heatmap", {
            "symbol":    base,
            "priceRange": COINGLASS_SHORT_CLUSTER_RANGE,
        })
        if not data:
            return {"squeeze_alert": False, "short_cluster_usd": 0, "desc": "CoinGlass不可用", "linked": False}

        rows = data.get("data") or []
        short_cluster = sum(
            float(r.get("amount", 0)) for r in rows
            if isinstance(r, dict) and float(r.get("price", 0)) > price
        )
        squeeze = short_cluster >= COINGLASS_SHORT_CLUSTER_MIN_USD
        return {
            "squeeze_alert":    squeeze,
            "short_cluster_usd": short_cluster,
            "linked":           True,
            "desc": (
                f"轧空预警：上方${short_cluster/1e6:.1f}M空单待爆"
                if squeeze else f"空单簇${short_cluster/1e6:.1f}M（未达门槛）"
            ),
        }

    # ── OI 变化率（通过CoinGlass补充）──────────────────────────
    def get_oi_change(self, symbol: str) -> Optional[dict]:
        """OI变化率，用于layer3/layer4判断DUMP防御和Gamma挤压"""
        base = symbol.replace("USDT", "")
        data = self._get("/api/futures/openInterest/ohlc-history", {
            "symbol": base,
            "interval": "h1",
            "limit": 2,
        })
        if not data:
            return None
        rows = (data.get("data") or {}).get("list", [])
        if len(rows) < 2:
            return None
        prev = float(rows[-2].get("c", 0) or 0)
        curr = float(rows[-1].get("c", 0) or 0)
        change_pct = (curr - prev) / prev if prev > 0 else 0
        return {"current": curr, "change_pct": change_pct}

    # ── 资金费率 ──────────────────────────────────────────────
    def get_funding_rate(self, symbol: str) -> Optional[float]:
        base = symbol.replace("USDT", "")
        data = self._get("/api/futures/funding-rate/oes", {
            "symbol": base,
        })
        if not data:
            return None
        rows = data.get("data") or []
        if not rows:
            return None
        try:
            return float(rows[0].get("fundingRate") or 0)
        except Exception:
            return None

    # ── 健康探针 ──────────────────────────────────────────────
    def health_check(self) -> bool:
        data = self._get("/api/futures/funding-rate/oes", {"symbol": "BTC"})
        return data is not None
