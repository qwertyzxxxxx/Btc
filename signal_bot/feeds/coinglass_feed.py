"""
V10.9.0 — 数据采集层：CoinGlass（爆仓热力图/OI/资金费率）
════════════════════════════════════════════════════════════════
API Version : V4（官方升级，2025Q1）
Base URL    : https://open-api-v4.coinglass.com
Auth        : Header  CG-API-KEY: <KEY>
Response    : {"code":"0","msg":"success","data":[...]}

端点对照表（V1 → V4）:
  爆仓热力图  /public/v1/futures/liquidation
          → /api/futures/liquidation/aggregated-map
             params: symbol=BTCUSDT（全对名）
             data.buy_map / data.sell_map → [{price, amount}, ...]

  OI变化率   /public/v1/futures/openInterest
          → /api/futures/open-interest/aggregated-history
             params: symbol=BTC（基础币）, interval=1h, limit=2
             data[{t,o,h,l,c}]

  资金费率   /public/v1/futures/fundingRate
          → /api/futures/funding-rate/exchange-list
             params: symbol=BTC（基础币）
             data[{exchange, fundingRate, ...}]

熔断器：连续3次失败 → 静默休眠30分钟（严禁TG刷屏）
V10.8.9新增：get_liquidation_cluster_density() — 强平集群密度
════════════════════════════════════════════════════════════════
"""
import os, sys, time, requests, logging
from typing import Optional

logger = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from signal_bot.config import API_MAX_FAIL_COUNT, API_SLEEP_SECONDS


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


def _base_coin(symbol: str) -> str:
    """BTCUSDT → BTC  （OI / 资金费率端点只接受基础币名）"""
    return symbol.upper().replace("USDT", "").replace("USD", "")


class CoinglassFeed:
    """
    CoinGlass API V4 封装。
    Base: https://open-api-v4.coinglass.com/api
    核心功能：爆仓热力图（轧空检测）、OI变化率、资金费率、强平集群密度。
    熔断：静默30分钟，不向Telegram推送告警。
    """

    BASE_URL = "https://open-api-v4.coinglass.com"
    API_PFX  = "/api"

    def __init__(self):
        self._key     = os.environ.get("COINGLASS_KEY", "")
        self._headers = {
            "CG-API-KEY":   self._key,
            "accept":       "application/json",
            "Content-Type": "application/json",
        }
        self._fail_count    = 0
        self._circuit_open  = False
        self._circuit_until = 0.0

    # ── 熔断器 ────────────────────────────────────────────────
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
        logger.debug(f"[CoinglassFeed] {method} 失败 ({self._fail_count}/{API_MAX_FAIL_COUNT})")
        if self._fail_count >= API_MAX_FAIL_COUNT:
            self._circuit_open  = True
            self._circuit_until = time.time() + API_SLEEP_SECONDS
            logger.warning(
                f"[CoinglassFeed] 连续{API_MAX_FAIL_COUNT}次失败，"
                f"静默熔断{API_SLEEP_SECONDS//60}分钟（不推送TG）"
            )

    def _on_success(self):
        self._fail_count = 0

    def _get(self, path: str, params: dict = None) -> Optional[dict]:
        if self._circuit_check():
            return None
        if not self._key:
            logger.debug("[CoinglassFeed] COINGLASS_KEY 未配置，跳过")
            return None
        url = f"{self.BASE_URL}{self.API_PFX}{path}"
        try:
            r = requests.get(
                url,
                headers=self._headers,
                params=params or {},
                proxies=_PROXIES,
                timeout=15,
            )
            r.raise_for_status()
            resp = r.json()
            if str(resp.get("code", "")) != "0":
                logger.warning(f"[CoinglassFeed] API非0响应 {path}: code={resp.get('code')} msg={resp.get('msg','')}")
                self._on_fail(path)
                return None
            self._on_success()
            return resp
        except Exception as e:
            logger.warning(f"[CoinglassFeed] {path}: {str(e)[:100]}")
            self._on_fail(path)
            return None

    # ── 爆仓热力图（轧空预警）────────────────────────────────
    def get_liquidation_heatmap(self, symbol: str, price: float) -> dict:
        """
        扫描价格上方3%区间的空单强平簇。
        超过 $20M 触发轧空预警（squeeze_alert=True）。
        端点：/api/futures/liquidation/aggregated-map
        sell_map = 空头爆仓位置（价格 > 当前价 → 上方空单待爆）
        """
        from signal_bot.config import (
            COINGLASS_SHORT_CLUSTER_MIN_USD,
            COINGLASS_SHORT_CLUSTER_RANGE,
        )
        resp = self._get("/futures/liquidation/aggregated-map", {
            "symbol": symbol.upper(),
        })
        if not resp:
            return {"squeeze_alert": False, "short_cluster_usd": 0,
                    "desc": "CoinGlass不可用", "linked": False}

        data     = resp.get("data") or {}
        sell_map = data.get("sell_map") or []

        upper_bound = price * (1 + COINGLASS_SHORT_CLUSTER_RANGE)
        short_cluster = sum(
            float(r.get("amount", 0))
            for r in sell_map
            if isinstance(r, dict) and price < float(r.get("price", 0) or 0) <= upper_bound
        )
        squeeze = short_cluster >= COINGLASS_SHORT_CLUSTER_MIN_USD
        return {
            "squeeze_alert":     squeeze,
            "short_cluster_usd": short_cluster,
            "linked":            True,
            "desc": (
                f"轧空预警：上方${short_cluster/1e6:.1f}M空单待爆"
                if squeeze else f"空单簇${short_cluster/1e6:.1f}M（未达门槛）"
            ),
        }

    # ── V10.8.9 强平集群密度（ALTCOIN衍生品核心因子）────────
    def get_liquidation_cluster_density(self, symbol: str, price: float) -> float:
        """
        计算强平集群密度分（0-100），ALTCOIN轨衍生品40%权重核心输入。
        扫描价格 ±5% 区间内买/卖双向全部强平级别。
        """
        resp = self._get("/futures/liquidation/aggregated-map", {
            "symbol": symbol.upper(),
        })
        if not resp:
            return 50.0

        data     = resp.get("data") or {}
        buy_map  = data.get("buy_map")  or []
        sell_map = data.get("sell_map") or []
        all_rows = buy_map + sell_map

        lo, hi = price * 0.95, price * 1.05
        amounts = []
        for r in all_rows:
            if not isinstance(r, dict):
                continue
            try:
                row_price = float(r.get("price", 0) or 0)
                amount    = float(r.get("amount", 0) or 0)
                if lo <= row_price <= hi and amount > 0:
                    amounts.append(amount)
            except (ValueError, TypeError):
                continue

        if not amounts:
            return 50.0

        total_usd    = sum(amounts)
        top3         = sum(sorted(amounts, reverse=True)[:3])
        concentration = top3 / total_usd if total_usd > 0 else 0

        SCALE_10M  = 10_000_000
        SCALE_100M = 100_000_000
        if total_usd >= SCALE_100M:
            volume_score = 60.0
        elif total_usd >= SCALE_10M:
            volume_score = 20.0 + (total_usd - SCALE_10M) / (SCALE_100M - SCALE_10M) * 40.0
        else:
            volume_score = total_usd / SCALE_10M * 20.0

        density = volume_score + min(40.0, concentration * 40.0)
        return round(min(100.0, density), 1)

    # ── OI 变化率 ─────────────────────────────────────────────
    def get_oi_change(self, symbol: str) -> Optional[dict]:
        """
        OI变化率，用于layer3/layer4判断DUMP防御和Gamma挤压。
        端点：/api/futures/open-interest/aggregated-history
        symbol参数用基础币名（BTC, ETH…）；响应 data[{t,o,h,l,c}]
        """
        base = _base_coin(symbol)
        resp = self._get("/futures/open-interest/aggregated-history", {
            "symbol":   base,
            "interval": "1h",
            "limit":    2,
        })
        if not resp:
            return None
        rows = resp.get("data") or []
        if len(rows) < 2:
            return None
        try:
            prev = float(rows[-2].get("c", 0) or 0)
            curr = float(rows[-1].get("c", 0) or 0)
            change_pct = (curr - prev) / prev if prev > 0 else 0
            return {"current": curr, "change_pct": change_pct}
        except Exception:
            return None

    # ── 资金费率 ──────────────────────────────────────────────
    def get_funding_rate(self, symbol: str) -> Optional[float]:
        """
        端点：/api/futures/funding-rate/exchange-list
        symbol参数用基础币名（BTC, ETH…）；
        取所有交易所 fundingRate 的中位数（避免单所异常）。
        """
        base = _base_coin(symbol)
        resp = self._get("/futures/funding-rate/exchange-list", {
            "symbol": base,
        })
        if not resp:
            return None
        rows = resp.get("data") or []
        if not rows:
            return None
        rates = []
        for row in rows:
            try:
                fr = row.get("fundingRate")
                if fr is not None:
                    rates.append(float(fr))
            except (TypeError, ValueError):
                continue
        if not rates:
            return None
        rates.sort()
        mid = len(rates) // 2
        return rates[mid] if len(rates) % 2 == 1 else (rates[mid-1] + rates[mid]) / 2

    # ── 健康探针 ──────────────────────────────────────────────
    def health_check(self) -> bool:
        resp = self._get("/futures/funding-rate/exchange-list", {"symbol": "BTC"})
        return resp is not None
