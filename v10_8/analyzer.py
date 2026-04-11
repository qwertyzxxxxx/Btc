"""
V10.8.4 — 宏观分析器 (Macro Analyzer)
F&G 指数 · BTC.D · 黄金/原油 · 美股代币溢价套利检测
+ CryptoQuant 链上意图：交易所净流量 · 鲸鱼比例 · SSR
"""
import requests, time
from .common import init_futures, init_spot, safe_ohlcv, PROXIES, now_bjt, load_json, save_json
from .data_bus import get_btc_exchange_flow, get_whale_ratio, get_ssr

STATE_FILE = "v10_8_macro_state.json"

# ── F&G 指数（alternative.me）──────────────────────────────────
def get_fear_greed() -> dict:
    try:
        r = requests.get(
            "https://api.alternative.me/fng/?limit=1",
            proxies=PROXIES, timeout=15
        )
        d = r.json()["data"][0]
        val = int(d.get("value", 50))
        label = d.get("value_classification", "Neutral")
        zone = "极度恐惧" if val < 25 else ("恐惧" if val < 45 else ("贪婪" if val > 60 else ("极度贪婪" if val > 80 else "中性")))
        return {"value": val, "label": label, "zone": zone, "ok": True}
    except Exception as e:
        return {"value": 50, "label": "Neutral", "zone": "中性", "ok": False, "error": str(e)[:40]}

# ── BTC 主导地位（CoinGecko 免费端点）──────────────────────────
def get_btc_dominance() -> dict:
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/global",
            proxies=PROXIES, timeout=20,
            headers={"User-Agent": "Mozilla/5.0"}
        )
        data = r.json().get("data", {})
        dom  = data.get("market_cap_percentage", {}).get("btc", 0)
        total_mcap = data.get("total_market_cap", {}).get("usd", 0)
        return {
            "btc_dom":    round(dom, 2),
            "total_mcap": round(total_mcap / 1e9, 1),
            "ok":         True,
            "trend":      "BTC主导强势(山寨承压)" if dom > 55 else ("山寨季来临" if dom < 45 else "均衡"),
        }
    except Exception as e:
        return {"btc_dom": 0, "ok": False, "error": str(e)[:40]}

# ── 黄金代币价格（PAXG 或 XAUT）──────────────────────────────
def get_gold_price(spot_ex=None) -> dict:
    ex = spot_ex or init_spot()
    for sym in ["PAXG/USDT", "XAUT/USDT"]:
        try:
            tk = ex.fetch_ticker(sym)
            price = tk.get("last", 0)
            pct24 = tk.get("percentage", 0) or 0
            if price:
                return {
                    "symbol": sym,
                    "price":  round(price, 2),
                    "pct24":  round(pct24, 2),
                    "ok":     True,
                    "trend":  "黄金上涨(避险)" if pct24 > 0.5 else ("黄金下跌(风险偏好)" if pct24 < -0.5 else "黄金横盘"),
                }
        except Exception:
            continue
    return {"symbol": "GOLD", "price": 0, "ok": False}

# ── 原油代理（CRUDE/USDT 如有，否则跳过）──────────────────────
def get_oil_trend(futures_ex=None) -> dict:
    ex = futures_ex or init_futures()
    for sym in ["WTI/USDT:USDT", "OIL/USDT:USDT", "CRUDESUSDT"]:
        try:
            tk = ex.fetch_ticker(sym)
            price = tk.get("last", 0)
            pct24 = tk.get("percentage", 0) or 0
            if price:
                return {
                    "symbol": sym,
                    "price":  round(price, 2),
                    "pct24":  round(pct24, 2),
                    "ok":     True,
                    "trend":  "油价上涨(通胀压力)" if pct24 > 0.5 else ("油价下跌(衰退信号)" if pct24 < -0.5 else "油价稳定"),
                }
        except Exception:
            continue
    # 无原油数据不影响系统运行
    return {"symbol": "OIL", "price": 0, "ok": False, "trend": "无数据(跳过)"}

# ── 美股代币溢价检测（偏离 > 3% 报警）──────────────────────────
_STOCK_PAIRS = [
    # (代币symbol, 参考现货价格URL, 描述)
    ("QQQUSDT",  None, "QQQ ETF 代理"),
    ("SNDKUSDT", None, "SNDK 代理"),
]

def check_stock_token_premium(futures_ex=None) -> list[dict]:
    """
    尝试检测美股代币相对现实股价的溢价/折扣。
    若 Binance 无对应合约则跳过。
    使用 Yahoo Finance 非官方端点获取参考价格。
    """
    ex = futures_ex or init_futures()
    results = []

    yahoo_map = {
        "QQQ":  "https://query1.finance.yahoo.com/v8/finance/chart/QQQ?interval=1d&range=1d",
        "SNDK": "https://query1.finance.yahoo.com/v8/finance/chart/SNDK?interval=1d&range=1d",
    }

    for sym_raw, _, desc in _STOCK_PAIRS:
        base = sym_raw.replace("USDT","")
        ccxt_sym = f"{base}/USDT:USDT"
        try:
            tk = ex.fetch_ticker(ccxt_sym)
            token_price = tk.get("last", 0)
            if not token_price:
                continue
        except Exception:
            continue

        # 尝试从 Yahoo 获取参考价格
        yurl = yahoo_map.get(base)
        if not yurl:
            continue
        try:
            yr = requests.get(yurl, proxies=PROXIES, timeout=15,
                              headers={"User-Agent": "Mozilla/5.0"})
            meta  = yr.json()["chart"]["result"][0]["meta"]
            real_price = meta.get("regularMarketPrice", 0)
        except Exception:
            real_price = 0

        if real_price > 0:
            premium = (token_price - real_price) / real_price * 100
            alert   = abs(premium) > 3.0
            results.append({
                "symbol":      sym_raw,
                "desc":        desc,
                "token_price": round(token_price, 4),
                "real_price":  round(real_price, 4),
                "premium_pct": round(premium, 2),
                "alert":       alert,
                "direction":   "溢价" if premium > 0 else "折价",
            })

    return results

# ── BTC EMA 趋势状态 ─────────────────────────────────────────
def get_btc_trend(futures_ex=None) -> dict:
    ex = futures_ex or init_futures()
    bars = safe_ohlcv(ex, "BTC/USDT:USDT", "4h", 60)
    if len(bars) < 50:
        return {"ok": False, "trend": "数据不足"}
    closes = [b[4] for b in bars]
    ema21 = closes[-1]
    k = 2 / (21 + 1)
    for c in closes[-21:]:
        ema21 = c * k + ema21 * (1 - k)
    ema84 = closes[-1]
    k84 = 2 / (84 + 1)
    for c in closes[-84:] if len(closes) >= 84 else closes:
        ema84 = c * k84 + ema84 * (1 - k84)
    price = closes[-1]
    bull = price > ema21 > ema84
    bear = price < ema21 < ema84
    label = "多头排列(牛市)" if bull else ("空头排列(熊市)" if bear else "震荡整理")
    return {
        "price": round(price, 0),
        "ema21": round(ema21, 0),
        "ema84": round(ema84, 0),
        "trend": label,
        "bull":  bull,
        "bear":  bear,
        "ok":    True,
    }

# ── V10.8.4 链上意图汇总（CryptoQuant 三合一）────────────────
def get_btc_onchain_state() -> dict:
    """
    汇总 BTC 链上三大指标：
      - exchange_flow:  交易所净流量（连续4H净流出 → 严禁空单）
      - whale_ratio:    鲸鱼比例（信号：鲸鱼加仓/散户踩踏/数据平稳）
      - ssr:            稳定币供应比率（历史低位 → 激活长线买入奖励）
    """
    flow    = get_btc_exchange_flow(hours=6)
    whale   = get_whale_ratio()
    ssr     = get_ssr()

    # MAJOR 轨道：BTC连续净流出 → 严禁空单（即使价格阴跌）
    short_ban = flow.get("outflow_guard", False)

    # SSR 历史低位 → 长线买入奖励
    long_bonus = ssr.get("long_bonus", False)

    # 合并鲸鱼信号文字
    whale_signal = whale.get("signal", "数据平稳")

    return {
        "exchange_flow":  flow,
        "whale_ratio":    whale,
        "ssr":            ssr,
        "short_ban":      short_ban,        # MAJOR轨专用：净流出守卫
        "long_bonus":     long_bonus,       # SSR历史低位奖励
        "whale_signal":   whale_signal,     # 鲸鱼加仓/散户踩踏/数据平稳
        "any_linked":     flow.get("linked") or whale.get("linked") or ssr.get("linked"),
        "desc": f"鲸鱼={whale_signal} | {flow.get('desc','')} | {ssr.get('desc','')}",
    }

# ── 全量宏观状态汇总 ──────────────────────────────────────────
def get_macro_state(futures_ex=None, spot_ex=None) -> dict:
    fex = futures_ex or init_futures()
    sex = spot_ex   or init_spot()
    fg   = get_fear_greed()
    dom  = get_btc_dominance()
    gold = get_gold_price(sex)
    oil  = get_oil_trend(fex)
    btct = get_btc_trend(fex)
    premium_list = check_stock_token_premium(fex)

    # V10.8.4：链上意图（CryptoQuant）
    print("  [链上] 获取 CryptoQuant 数据...", flush=True)
    onchain = get_btc_onchain_state()
    if onchain.get("short_ban"):
        print(f"  ⛔ [链上守卫] BTC持续净流出，MAJOR轨严禁空单", flush=True)
    if onchain.get("long_bonus"):
        print(f"  💰 [SSR奖励] SSR历史低位，激活长线买入奖励", flush=True)
    print(f"  [链上] {onchain.get('whale_signal','')} | {onchain.get('desc','')[:60]}", flush=True)

    state = {
        "timestamp":     now_bjt().strftime("%Y-%m-%d %H:%M"),
        "fear_greed":    fg,
        "btc_dom":       dom,
        "gold":          gold,
        "oil":           oil,
        "btc_trend":     btct,
        "stock_premium": premium_list,
        "onchain":       onchain,         # V10.8.4 新增
    }
    # 生成宏观建议（融合链上信号）
    if btct.get("bear") and fg.get("value", 50) < 30:
        state["macro_bias"] = "🔴 极度熊市：仅做超卖反弹，仓位≤5%"
    elif btct.get("bull") and fg.get("value", 50) > 60:
        state["macro_bias"] = "🟢 牛市进行：正常仓位，ALTCOIN优先"
    elif onchain.get("long_bonus"):
        state["macro_bias"] = "🟢 SSR低位 + 稳定币充裕：关注长线买入机会"
    else:
        state["macro_bias"] = "🟡 震荡中性：精选高确信度信号"

    save_json(STATE_FILE, state)
    return state

def print_macro_state(state: dict):
    fg   = state.get("fear_greed", {})
    dom  = state.get("btc_dom", {})
    gold = state.get("gold", {})
    btct = state.get("btc_trend", {})
    print(f"  [宏观] F&G={fg.get('value','?')} {fg.get('zone','')}", flush=True)
    print(f"  [宏观] BTC主导={dom.get('btc_dom','?')}%  {dom.get('trend','')}", flush=True)
    print(f"  [宏观] 黄金={gold.get('price','?')} {gold.get('trend','')}", flush=True)
    print(f"  [宏观] BTC={btct.get('price','?')} {btct.get('trend','')}", flush=True)
    print(f"  [宏观] 倾向: {state.get('macro_bias','')}", flush=True)
    for sp in state.get("stock_premium", []):
        if sp.get("alert"):
            print(f"  ⚠️ [溢价] {sp['symbol']} {sp['direction']} {sp['premium_pct']}%", flush=True)
