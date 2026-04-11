"""
V10.8.8 — 数据采集层：CryptoPanic（新闻情绪）
用于情绪维度（23维特征矩阵中的news_score）。
结果缓存5分钟，失败返回中性分50。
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


class CryptoPanicFeed:
    """CryptoPanic v1 API（新闻情绪）"""

    BASE_URL = "https://cryptopanic.com/api/v1"

    def __init__(self):
        self._key         = os.environ.get("CRYPTOPANIC_KEY", "")
        self._cache: dict = {}           # symbol → {score, ts}
        self._ttl         = 300          # 5分钟缓存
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
            logger.error("[CryptoPanicFeed] 连续失败，熔断")

    def get_news_score(self, symbol: str) -> int:
        """
        返回0~100情绪分（50=中性）。
        看涨新闻多→高分；看跌新闻多→低分；无数据→50。
        """
        if self._circuit_check():
            return 50
        coin = symbol.replace("USDT", "").upper()
        if coin in self._cache:
            entry = self._cache[coin]
            if time.time() - entry["ts"] < self._ttl:
                return entry["score"]
        if not self._key:
            return 50
        try:
            r = requests.get(
                f"{self.BASE_URL}/posts/",
                params={"auth_token": self._key, "currencies": coin, "kind": "news", "filter": "important"},
                proxies=_PROXIES,
                timeout=10,
            )
            r.raise_for_status()
            results  = r.json().get("results", [])
            bullish  = sum(1 for a in results if a.get("votes", {}).get("bullish", 0) > 0)
            bearish  = sum(1 for a in results if a.get("votes", {}).get("bearish", 0) > 0)
            total    = bullish + bearish
            score    = int((bullish / total) * 100) if total > 0 else 50
            self._cache[coin] = {"score": score, "ts": time.time()}
            self._fail_count  = 0
            return score
        except Exception as e:
            logger.warning(f"[CryptoPanicFeed] {coin}: {str(e)[:60]}")
            self._on_fail()
            return 50
