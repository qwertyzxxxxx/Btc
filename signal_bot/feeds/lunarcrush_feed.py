"""
V10.8.9 — 数据采集层：LunarCrush（社交热度）
提供 galaxy_score/alt_rank/social_spike 三个情绪维度特征。
结果缓存10分钟，失败返回中性值。

V10.8.9新增：get_social_spike_score() — 实时Social Spike评分（0-100），
            作为ALTCOIN轨35%权重的核心输入。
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


class LunarCrushFeed:
    """LunarCrush v3 社交热度采集器"""

    BASE_URL = "https://lunarcrush.com/api4/public"

    def __init__(self):
        self._key        = os.environ.get("LUNAR_KEY", "")
        self._cache: dict = {}
        self._ttl         = 600   # 10分钟缓存
        self._fail_count  = 0
        self._circuit_open  = False
        self._circuit_until = 0.0

    def _circuit_check(self) -> bool:
        if self._circuit_open:
            if time.time() < self._circuit_until:
                return True
            self._circuit_open = False
            self._fail_count   = 0
        return False

    def _on_fail(self):
        self._fail_count += 1
        if self._fail_count >= API_MAX_FAIL_COUNT:
            self._circuit_open  = True
            self._circuit_until = time.time() + API_SLEEP_SECONDS
            logger.error("[LunarCrushFeed] 连续失败，熔断")

    def get_social_data(self, symbol: str) -> dict:
        """
        返回：{galaxy_score, alt_rank, social_spike}
        失败时返回中性默认值。
        """
        if self._circuit_check() or not self._key:
            return {"galaxy_score": 50, "alt_rank": 500, "social_spike": 1.0}
        coin = symbol.replace("USDT", "").lower()
        if coin in self._cache:
            entry = self._cache[coin]
            if time.time() - entry["ts"] < self._ttl:
                return entry["data"]
        try:
            r = requests.get(
                f"{self.BASE_URL}/coins/{coin}/v1",
                headers={"Authorization": f"Bearer {self._key}"},
                proxies=_PROXIES,
                timeout=10,
            )
            r.raise_for_status()
            d = r.json().get("data", {})
            result = {
                "galaxy_score": float(d.get("galaxy_score") or 50),
                "alt_rank":     float(d.get("alt_rank") or 500),
                "social_spike": float(d.get("social_volume_24h") or 1) / float(d.get("average_sentiment") or 1),
            }
            self._cache[coin] = {"data": result, "ts": time.time()}
            self._fail_count  = 0
            return result
        except Exception as e:
            logger.warning(f"[LunarCrushFeed] {symbol}: {str(e)[:60]}")
            self._on_fail()
            return {"galaxy_score": 50, "alt_rank": 500, "social_spike": 1.0}

    def get_social_spike_score(self, symbol: str) -> float:
        """
        V10.8.9 — 实时Social Spike评分（0-100），用于ALTCOIN轨35%权重计算。

        算法：
          galaxy_score  → 0-100分直接映射（LunarCrush核心信号，权重50%）
          social_spike  → 异常倍数归一化（权重30%）
          alt_rank_inv  → alt_rank反转分（rank越低分越高，权重20%）

        实时性：利用现有10分钟缓存，热点币自动刷新。
        返回：float 0-100
        """
        if self._circuit_check() or not self._key:
            return 50.0

        coin = symbol.replace("USDT", "").lower()
        cached_entry = self._cache.get(coin)
        if cached_entry and (time.time() - cached_entry["ts"] < self._ttl):
            raw = cached_entry["data"]
        else:
            try:
                r = requests.get(
                    f"{self.BASE_URL}/coins/{coin}/v1",
                    headers={"Authorization": f"Bearer {self._key}"},
                    proxies=_PROXIES,
                    timeout=10,
                )
                r.raise_for_status()
                d    = r.json().get("data", {})
                raw  = {
                    "galaxy_score": float(d.get("galaxy_score") or 50),
                    "alt_rank":     float(d.get("alt_rank") or 500),
                    "social_spike": float(d.get("social_volume_24h") or 1)
                                    / max(float(d.get("average_sentiment") or 1), 0.01),
                }
                self._cache[coin] = {"data": raw, "ts": time.time()}
                self._fail_count  = 0
            except Exception as e:
                logger.warning(f"[LunarCrush-Spike] {symbol}: {str(e)[:60]}")
                self._on_fail()
                return 50.0

        galaxy_score = raw.get("galaxy_score", 50)
        alt_rank     = max(1.0, raw.get("alt_rank", 500))
        social_spike = max(0.0, raw.get("social_spike", 1.0))

        galaxy_n   = min(100.0, galaxy_score)

        spike_n    = min(100.0, (social_spike - 1.0) / 9.0 * 100) if social_spike > 1 else 0.0

        rank_inv_n = max(0.0, min(100.0, (1000.0 - alt_rank) / 10.0))

        score = galaxy_n * 0.50 + spike_n * 0.30 + rank_inv_n * 0.20

        logger.debug(
            f"[LunarCrush] {symbol} SocialSpike={score:.1f} "
            f"(galaxy={galaxy_score:.0f} spike={social_spike:.2f}x rank={alt_rank:.0f})"
        )
        return round(min(100.0, max(0.0, score)), 1)
