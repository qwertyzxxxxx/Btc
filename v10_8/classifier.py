"""
V10.8 — 分类器 (Track Classifier)
严格按照 MAJOR / MACRO / ALTCOIN 三轨路由
每日 00:00 自动更新山寨币候选池，剔除成交量 < 50M USD
"""
import time
from datetime import datetime, timezone, timedelta
from .common import init_futures, init_spot, load_json, save_json, now_bjt, PROXIES
import requests

POOL_FILE = "v10_8_pool.json"
_BJT = timedelta(hours=8)

# ── 固定轨道定义 ────────────────────────────────────────────────
MAJOR_SYMBOLS = {"BTCUSDT", "ETHUSDT", "SOLUSDT"}

# 宏观对冲轨道：黄金/白银合约 + 黄金代币 + 美股代币（如可得）
MACRO_SYMBOLS  = {"PAXGUSDT", "XAUTUSDT", "XAUUSDT", "XAGUSDT"}
MACRO_CANDIDATES = [
    "PAXG/USDT", "XAUT/USDT",
    "XAU/USDT:USDT", "XAG/USDT:USDT",
    "SNDK/USDT", "QQQ/USDT",
]

# 排除出主力轨道之外的已知宏观标的（不进入山寨池）
_EXCLUDED = MAJOR_SYMBOLS | MACRO_SYMBOLS | {"USDCUSDT","BUSDUSDT","TUSDUSDT","USDTUSDT"}

def classify(symbol: str) -> str:
    """
    返回 'MAJOR' | 'MACRO' | 'ALTCOIN'
    symbol 格式：BTCUSDT（无斜杠，大写）
    """
    s = symbol.upper().replace("/", "").replace(":USDT","").replace(":USD","")
    if s in MAJOR_SYMBOLS:
        return "MAJOR"
    if s in MACRO_SYMBOLS:
        return "MACRO"
    return "ALTCOIN"

# ── 山寨币候选池管理 ───────────────────────────────────────────

def _should_refresh(pool_data: dict) -> bool:
    """检查是否需要刷新：超过 23 小时或不存在"""
    last = pool_data.get("updated_at", 0)
    return (time.time() - last) > 23 * 3600

def refresh_altcoin_pool(futures_ex=None) -> list[str]:
    """
    扫描期货全市场，筛选 24H 成交量 > $50M 的标的。
    排除 MAJOR、MACRO、稳定币。
    返回 symbol 列表（BTCUSDT 格式）。
    """
    print("  [分类器] 刷新 ALTCOIN 候选池...", flush=True)
    ex = futures_ex or init_futures()
    try:
        tickers = ex.fetch_tickers()
    except Exception as e:
        print(f"  [分类器] fetch_tickers 失败: {e}", flush=True)
        return []

    pool = []
    for sym, tk in tickers.items():
        raw = sym.replace("/USDT:USDT","USDT").replace("/","").replace(":USDT","")
        if raw in _EXCLUDED:
            continue
        if not sym.endswith("/USDT:USDT") and not sym.endswith("/USDT"):
            continue
        vol_usd = (tk.get("quoteVolume") or 0)
        if vol_usd < 50_000_000:
            continue
        pool.append({
            "symbol": raw,
            "vol_usd": round(vol_usd, 0),
        })

    pool.sort(key=lambda x: x["vol_usd"], reverse=True)
    symbols = [p["symbol"] for p in pool[:80]]  # Top 80 流动性标的

    save_json(POOL_FILE, {
        "updated_at": time.time(),
        "updated_bjt": now_bjt().strftime("%Y-%m-%d %H:%M"),
        "count": len(symbols),
        "symbols": symbols,
    })
    print(f"  [分类器] 候选池已更新：{len(symbols)} 个（Vol>50M）", flush=True)
    return symbols

def get_altcoin_pool(futures_ex=None) -> list[str]:
    """加载候选池，必要时刷新。"""
    data = load_json(POOL_FILE, {})
    if _should_refresh(data):
        return refresh_altcoin_pool(futures_ex)
    return data.get("symbols", [])

def get_macro_available(spot_ex=None) -> list[str]:
    """检查哪些宏观标的实际在币安可用"""
    ex = spot_ex or init_spot()
    available = []
    for sym in MACRO_CANDIDATES:
        try:
            tk = ex.fetch_ticker(sym)
            if tk and tk.get("last"):
                raw = sym.replace("/USDT","USDT").replace("/","")
                available.append(raw)
        except Exception:
            pass
    return available

def print_pool_summary():
    data = load_json(POOL_FILE, {})
    syms = data.get("symbols", [])
    bjt  = data.get("updated_bjt", "未知")
    print(f"  [分类器] 山寨池 {len(syms)} 个 | 更新时间: {bjt}", flush=True)
    print(f"  [分类器] Top10: {syms[:10]}", flush=True)
