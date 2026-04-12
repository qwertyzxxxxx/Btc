"""
V10.9.6 — 数据采集层：CryptoPanic（新闻情绪 + 宏观熔断检测）
两个核心方法：
  get_news_score()       → 币种情绪分 0~100（用于 ALTCOIN 社交维度）
  get_macro_event_mode() → 全局宏观事件检测，返回 MACRO_EVENT_MODE 状态

V10.9.6 新增：
  宏观熔断（MACRO_EVENT_MODE）：检测 Critical 级别地缘/监管新闻，
  激活时将 MACRO 轨权重切换为宏观70% + 技术30%。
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
    """CryptoPanic v1 API（新闻情绪 + 宏观熔断监测）"""

    BASE_URL = "https://cryptopanic.com/api/v1"

    def __init__(self):
        self._key           = os.environ.get("CRYPTOPANIC_KEY", "")
        self._cache: dict   = {}        # symbol → {score, ts}
        self._ttl           = 300       # 5分钟缓存
        self._fail_count    = 0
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

    # ── 币种情绪分（原有功能）────────────────────────────────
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
                params={"auth_token": self._key, "currencies": coin,
                        "kind": "news", "filter": "important"},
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

    # ── V10.9.6 宏观熔断检测（全局新闻）────────────────────
    def get_macro_event_mode(self) -> dict:
        """
        V10.9.6 新增：检测是否触发 MACRO_EVENT_MODE（宏观熔断）。

        触发条件（任意一项）：
          1. 新闻标题包含 MACRO_EVENT_KEYWORDS 中的关键词
          2. 单篇新闻 bearish 票数 > 15（极端负面情绪）
          3. 连续 3 条以上 important 新闻均偏空（空方共识形成）

        激活效果：MACRO 轨权重临时切换为 宏观70% + 技术30%
        缓存：10分钟（MACRO_EVENT_CACHE_TTL）

        返回：{
          active:   bool,   是否激活
          level:    str,    "CRITICAL" / "HIGH" / ""
          headline: str,    触发标题前60字
          count:    int,    命中新闻数
        }
        """
        from signal_bot.config import MACRO_EVENT_CACHE_TTL, MACRO_EVENT_KEYWORDS

        _KEY = "__macro_event__"
        if _KEY in self._cache:
            entry = self._cache[_KEY]
            if time.time() - entry["ts"] < MACRO_EVENT_CACHE_TTL:
                return entry["data"]

        _null = {"active": False, "level": "", "headline": "", "count": 0}

        if self._circuit_check() or not self._key:
            return _null

        try:
            r = requests.get(
                f"{self.BASE_URL}/posts/",
                params={
                    "auth_token": self._key,
                    "kind":       "news",
                    "filter":     "important",
                    "regions":    "en",
                    "public":     "true",
                },
                proxies=_PROXIES,
                timeout=12,
            )
            r.raise_for_status()
            results = r.json().get("results", [])

            critical_items = []
            for item in results:
                title  = (item.get("title") or "").lower()
                votes  = item.get("votes") or {}
                bearish_v = votes.get("bearish", 0) or 0
                neg_v     = votes.get("negative", 0) or 0

                # 关键词命中
                kw_hit = any(kw in title for kw in MACRO_EVENT_KEYWORDS)
                # 极端负面投票
                vote_hit = bearish_v > 15 or neg_v > 10

                if kw_hit or vote_hit:
                    critical_items.append(item.get("title", ""))

            count = len(critical_items)
            if count >= 3:
                level = "CRITICAL"
            elif count >= 1:
                level = "HIGH"
            else:
                level = ""

            result = {
                "active":   count > 0,
                "level":    level,
                "headline": critical_items[0][:60] if critical_items else "",
                "count":    count,
            }

            self._cache[_KEY] = {"data": result, "ts": time.time()}
            self._fail_count  = 0

            if result["active"]:
                logger.warning(
                    f"[CryptoPanic] 🚨 MACRO_EVENT_MODE 激活！"
                    f" level={level} count={count} headline={result['headline']}"
                )
            return result

        except Exception as e:
            logger.warning(f"[CryptoPanic-MacroEvent]: {str(e)[:60]}")
            self._on_fail()
            return _null
