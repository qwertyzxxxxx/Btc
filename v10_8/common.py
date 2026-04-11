"""
V10.8 三轨主权版 — 公共基础层
代理规范化 · 交易所初始化 · Telegram · 时区工具
"""
import os, sys, json, time, requests, ccxt
from datetime import datetime, timezone, timedelta
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import api_usage_tracker as _aut

# ══════════════════════════════════════════════════════════════
# 时区
# ══════════════════════════════════════════════════════════════
_BJT = timedelta(hours=8)

def now_bjt() -> datetime:
    return datetime.now(timezone.utc) + _BJT

def bjt_str(fmt="%Y-%m-%d %H:%M") -> str:
    return now_bjt().strftime(fmt)

# ══════════════════════════════════════════════════════════════
# 环境变量
# ══════════════════════════════════════════════════════════════
def _require(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if not val:
        print(f"[FATAL] 缺少必要环境变量：{key}", flush=True)
        sys.exit(1)
    return val

_RAW_PROXY      = os.environ.get("PROXY_URL", "").strip()
TG_TOKEN        = _require("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID      = _require("TELEGRAM_CHAT_ID")
GEMINI_KEY      = os.environ.get("GEMINI_API_KEY", "").strip()
BN_KEY          = os.environ.get("BINANCE_KEY", "").strip()
BN_SECRET       = os.environ.get("BINANCE_SECRET", "").strip()
LUNAR_KEY        = os.environ.get("LUNAR_KEY", "").strip()
CRYPTOPANIC_KEY  = os.environ.get("CRYPTOPANIC_KEY", "").strip()
COINGLASS_KEY    = os.environ.get("COINGLASS_KEY", "").strip()
CRYPTOQUANT_KEY  = os.environ.get("CRYPTOQUANT_KEY", "").strip()

# ══════════════════════════════════════════════════════════════
# 代理规范化
# ══════════════════════════════════════════════════════════════
def _normalize_proxy(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    parts = raw.split(":")
    if len(parts) == 4:
        host, port, user, passwd = parts
        print(f"  [代理] 格式修正 → {host}:{port}", flush=True)
        return f"http://{user}:{passwd}@{host}:{port}"
    return f"http://{raw}"

PROXY_URL = _normalize_proxy(_RAW_PROXY)
PROXIES   = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else {}

# ══════════════════════════════════════════════════════════════
# 交易所初始化
# ══════════════════════════════════════════════════════════════
def init_futures(timeout=20000) -> ccxt.binance:
    ex = ccxt.binance({
        "apiKey":  BN_KEY,
        "secret":  BN_SECRET,
        "options": {"defaultType": "future"},
        "timeout": timeout,
        "proxies": PROXIES,
        "enableRateLimit": True,
    })
    return ex

def init_spot(timeout=20000) -> ccxt.binance:
    ex = ccxt.binance({
        "apiKey":  BN_KEY,
        "secret":  BN_SECRET,
        "options": {"defaultType": "spot"},
        "timeout": timeout,
        "proxies": PROXIES,
        "enableRateLimit": True,
    })
    return ex

# ══════════════════════════════════════════════════════════════
# Telegram
# ══════════════════════════════════════════════════════════════
def send_telegram(text: str, parse_mode="HTML") -> bool:
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    payload = {
        "chat_id":    TG_CHAT_ID,
        "text":       text[:4096],
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    for attempt in range(3):
        try:
            r = requests.post(url, json=payload, proxies=PROXIES, timeout=15)
            if r.status_code == 200:
                return True
            print(f"  [TG] HTTP {r.status_code}: {r.text[:80]}", flush=True)
        except Exception as e:
            print(f"  [TG] 第{attempt+1}次失败: {e}", flush=True)
            time.sleep(3)
    return False

# ══════════════════════════════════════════════════════════════
# JSON 持久化
# ══════════════════════════════════════════════════════════════
def load_json(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}

def save_json(path: str, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"  [SAVE] {path} 写入失败: {e}", flush=True)

# ══════════════════════════════════════════════════════════════
# Gemini AI 调用
# ══════════════════════════════════════════════════════════════
def gemini_call(prompt: str, tag: str = "v10_8") -> str:
    if not GEMINI_KEY:
        return "Gemini key 未配置"
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-2.5-flash-lite:generateContent"
        f"?key={GEMINI_KEY}"
    )
    body = {"contents": [{"parts": [{"text": prompt}]}]}
    try:
        r = requests.post(url, json=body, proxies=PROXIES, timeout=45)
        r.raise_for_status()
        data = r.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
        in_t  = data.get("usageMetadata", {}).get("promptTokenCount", 0)
        out_t = data.get("usageMetadata", {}).get("candidatesTokenCount", 0)
        _aut.record_gemini(tag, in_t, out_t)
        return text
    except Exception as e:
        print(f"  [Gemini] {tag} 调用失败: {e}", flush=True)
        return f"ERROR: {e}"

# ══════════════════════════════════════════════════════════════
# OHLCV 安全抓取（支持 futures/spot 回退）
# ══════════════════════════════════════════════════════════════
def safe_ohlcv(exchange, symbol: str, tf: str, limit: int, spot_ex=None):
    try:
        return exchange.fetch_ohlcv(symbol, tf, limit=limit)
    except Exception as e:
        if spot_ex:
            try:
                return spot_ex.fetch_ohlcv(symbol, tf, limit=limit)
            except Exception:
                pass
        print(f"  [WARN] ohlcv {symbol} {tf}: {str(e)[:80]}", flush=True)
        return []
