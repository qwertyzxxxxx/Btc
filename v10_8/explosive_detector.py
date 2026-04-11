"""
V10.8 — 妖币爆发探测器 (Explosive Detector)
五大信号：成交量异常 · BB缩口突破 · 资金费率极端 · 币安公告 · 强平热力图
周期锁定：1H / 4H（忽略15min）
"""
import time, math, requests
from .common import (
    init_futures, init_spot, safe_ohlcv, now_bjt, PROXIES,
    CRYPTOPANIC_KEY, BN_KEY, BN_SECRET
)

# ── 信号阈值常量 ────────────────────────────────────────────────
VOL_ANOMALY_MULT    = 5.0      # 当前1H成交量 > 20周期均值 × 5
BB_SQUEEZE_WIDTH    = 0.025    # BB宽 < 2.5% → 缩口状态
BB_BREAKOUT_PCT     = 0.005    # 价格超出BB上轨/下轨 > 0.5% → 突破
FUNDING_SHORT_GATE  = -0.0005  # 资金费率 < -0.05%（极端多头）
FUNDING_LONG_GATE   =  0.0015  # 资金费率 > 0.15%（极端空头）
LIQ_CLUSTER_DIST    = 0.08     # 距离当前价 8% 以内有爆仓集群
OI_SURGE_THRESH     = 0.12     # OI 24H增幅 > 12% → 主力入场

# ═════════════════════════════════════════════════════════════
# 信号 A：成交量异常（1H量 > SMA20 × 5）
# ═════════════════════════════════════════════════════════════
def check_volume_anomaly(ex, symbol: str) -> dict:
    bars = safe_ohlcv(ex, symbol.replace("USDT","/USDT:USDT") if "USDT" in symbol else symbol,
                      "1h", 22)
    if len(bars) < 21:
        return {"ok": False, "reason": "数据不足"}
    vols = [b[5] for b in bars[:-1]]  # 过去20根
    sma20 = sum(vols) / len(vols) if vols else 1
    cur_vol = bars[-1][5]
    ratio = cur_vol / sma20 if sma20 > 0 else 0
    triggered = ratio >= VOL_ANOMALY_MULT
    return {
        "ok":        triggered,
        "vol_ratio": round(ratio, 2),
        "sma20_vol": round(sma20, 0),
        "cur_vol":   round(cur_vol, 0),
        "desc":      f"量比={ratio:.1f}x" if triggered else f"量比={ratio:.1f}x(正常)",
    }

# ═════════════════════════════════════════════════════════════
# 信号 B：布林带极度缩口 + 突破
# ═════════════════════════════════════════════════════════════
def check_bb_squeeze(ex, symbol: str, tf: str = "1h") -> dict:
    sym_ccxt = symbol.replace("USDT", "/USDT:USDT") if "USDT" in symbol else symbol
    bars = safe_ohlcv(ex, sym_ccxt, tf, 22)
    if len(bars) < 21:
        return {"ok": False, "reason": "数据不足"}
    closes = [b[4] for b in bars[-21:]]
    highs  = [b[2] for b in bars[-21:]]
    lows   = [b[3] for b in bars[-21:]]
    price  = closes[-1]
    sma20  = sum(closes[:-1]) / 20
    std20  = math.sqrt(sum((c - sma20) ** 2 for c in closes[:-1]) / 20)
    bb_up  = sma20 + 2 * std20
    bb_dn  = sma20 - 2 * std20
    bb_w   = (bb_up - bb_dn) / sma20 if sma20 > 0 else 1
    squeeze = bb_w < BB_SQUEEZE_WIDTH
    breakout_up = price > bb_up * (1 + BB_BREAKOUT_PCT)
    breakout_dn = price < bb_dn * (1 - BB_BREAKOUT_PCT)
    triggered = squeeze or breakout_up or breakout_dn
    direction = "↑突破" if breakout_up else ("↓突破" if breakout_dn else ("缩口" if squeeze else "正常"))
    return {
        "ok":          triggered,
        "bb_width":    round(bb_w * 100, 2),
        "squeeze":     squeeze,
        "breakout_up": breakout_up,
        "breakout_dn": breakout_dn,
        "direction":   direction,
        "desc":        f"BB宽={bb_w*100:.1f}% {direction}",
    }

# ═════════════════════════════════════════════════════════════
# 信号 C：资金费率极端值
# ═════════════════════════════════════════════════════════════
def check_funding_rate(ex, symbol: str) -> dict:
    sym_ccxt = symbol.replace("USDT", "/USDT:USDT") if "USDT" in symbol else symbol
    try:
        info = ex.fetch_funding_rate(sym_ccxt)
        rate = info.get("fundingRate", 0) or 0
        extreme_short = rate < FUNDING_SHORT_GATE
        extreme_long  = rate > FUNDING_LONG_GATE
        triggered = extreme_short or extreme_long
        label = "极端多头(超买)" if extreme_long else ("极端空头(超卖)" if extreme_short else "正常")
        return {
            "ok":      triggered,
            "rate":    round(rate * 100, 4),
            "label":   label,
            "desc":    f"资金费率={rate*100:.4f}% {label}",
        }
    except Exception as e:
        return {"ok": False, "reason": str(e)[:50]}

# ═════════════════════════════════════════════════════════════
# 信号 D：币安官方公告 API（Social Pump 预警）
# ═════════════════════════════════════════════════════════════
_ANNOUNCE_CACHE = {"data": [], "ts": 0}
_ANNOUNCE_TTL   = 300  # 5 分钟缓存

def get_binance_announcements() -> list[dict]:
    if time.time() - _ANNOUNCE_CACHE["ts"] < _ANNOUNCE_TTL:
        return _ANNOUNCE_CACHE["data"]
    url = (
        "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
        "?type=1&pageNo=1&pageSize=20"
    )
    try:
        r = requests.get(url, proxies=PROXIES, timeout=15,
                         headers={"User-Agent": "Mozilla/5.0"})
        items = r.json().get("data", {}).get("articles", [])
        _ANNOUNCE_CACHE["data"] = items
        _ANNOUNCE_CACHE["ts"]   = time.time()
        return items
    except Exception as e:
        print(f"  [公告] 抓取失败: {e}", flush=True)
        return []

def check_binance_announcement(symbol: str) -> dict:
    base = symbol.replace("USDT", "")
    articles = get_binance_announcements()
    hits = []
    for a in articles:
        title = (a.get("title") or "").upper()
        if base in title or base.lower() in (a.get("title") or "").lower():
            hits.append(a.get("title", "")[:60])
    return {
        "ok":   len(hits) > 0,
        "hits": hits[:3],
        "desc": f"公告命中:{hits[0][:40]}" if hits else "无公告",
    }

# ═════════════════════════════════════════════════════════════
# 信号 E：强平热力图集群检测
# ═════════════════════════════════════════════════════════════
def check_liquidation_clusters(ex, symbol: str) -> dict:
    sym_ccxt = symbol.replace("USDT", "/USDT:USDT") if "USDT" in symbol else symbol
    try:
        price = ex.fetch_ticker(sym_ccxt).get("last", 0) or 0
        if price <= 0:
            return {"ok": False, "reason": "价格无效"}
        # 用 4H OI 变化估算爆仓密度
        oi_info = ex.fetch_open_interest(sym_ccxt)
        oi = oi_info.get("openInterestAmount", 0) or 0
        # 用 1H K线 OI 近似历史变化
        bars = safe_ohlcv(ex, sym_ccxt, "4h", 12)
        if len(bars) < 2:
            return {"ok": False, "reason": "OI数据不足"}
        # 估算爆仓密度：若 4H 内价格振幅 > 8% 则可能有集群
        for i in range(len(bars) - 3, len(bars)):
            if i < 0:
                continue
            h, l = bars[i][2], bars[i][3]
            swing = (h - l) / l if l > 0 else 0
            if swing > LIQ_CLUSTER_DIST:
                return {
                    "ok":    True,
                    "swing": round(swing * 100, 1),
                    "desc":  f"4H振幅={swing*100:.1f}%→爆仓密集区检测到",
                }
        return {"ok": False, "desc": f"4H振幅正常,无密集爆仓区"}
    except Exception as e:
        return {"ok": False, "reason": str(e)[:50]}

# ═════════════════════════════════════════════════════════════
# 4H OI 涌入检测（辅助 Gamma 门控）
# ═════════════════════════════════════════════════════════════
def check_oi_surge(ex, symbol: str) -> dict:
    sym_ccxt = symbol.replace("USDT", "/USDT:USDT") if "USDT" in symbol else symbol
    try:
        oi_now = ex.fetch_open_interest(sym_ccxt)
        oi_val = oi_now.get("openInterestAmount", 0) or 0
        # 用 24H 价格变化估算 OI 变化方向
        tk = ex.fetch_ticker(sym_ccxt)
        pct24 = (tk.get("percentage") or 0) / 100
        # Gamma 挤压判断：OI 增加（间接）且价格同向大涨
        gamma = abs(pct24) > 0.10  # 24H 涨跌 > 10%
        return {
            "ok":      gamma,
            "pct24":   round(pct24 * 100, 2),
            "oi_val":  round(oi_val, 0),
            "gamma_squeeze": gamma,
            "desc":    f"Gamma挤压！24H={pct24*100:.1f}%" if gamma else f"OI正常 24H={pct24*100:.1f}%",
        }
    except Exception as e:
        return {"ok": False, "gamma_squeeze": False, "reason": str(e)[:50]}

# ═════════════════════════════════════════════════════════════
# 综合扫描入口
# ═════════════════════════════════════════════════════════════
def scan_symbol(ex, symbol: str, track: str = "ALTCOIN") -> dict | None:
    """
    扫描单个标的，返回信号字典 or None（无信号）
    """
    try:
        sig_vol  = check_volume_anomaly(ex, symbol)
        sig_bb   = check_bb_squeeze(ex, symbol, "1h")
        sig_fund = check_funding_rate(ex, symbol)
        sig_ann  = check_binance_announcement(symbol)
        sig_liq  = check_liquidation_clusters(ex, symbol)
        sig_oi   = check_oi_surge(ex, symbol)

        # 计分
        score = 0
        if sig_vol.get("ok"):  score += 25
        if sig_bb.get("ok"):   score += 20
        if sig_fund.get("ok"): score += 20
        if sig_ann.get("ok"):  score += 20
        if sig_liq.get("ok"):  score += 15

        if score == 0:
            return None

        tk = ex.fetch_ticker(symbol.replace("USDT", "/USDT:USDT"))
        price = tk.get("last", 0)

        return {
            "symbol":        symbol,
            "track":         track,
            "score":         score,
            "price":         price,
            "pct24":         round(tk.get("percentage") or 0, 2),
            "gamma_squeeze": sig_oi.get("gamma_squeeze", False),
            "signals": {
                "vol":      sig_vol.get("desc", ""),
                "bb":       sig_bb.get("desc", ""),
                "funding":  sig_fund.get("desc", ""),
                "announce": sig_ann.get("desc", ""),
                "liq":      sig_liq.get("desc", ""),
            },
            "timestamp":  now_bjt().strftime("%Y-%m-%d %H:%M"),
        }
    except Exception as e:
        print(f"  [扫描] {symbol} 失败: {e}", flush=True)
        return None

def scan_all(ex, pool: list[str], track_map: dict | None = None) -> list[dict]:
    """
    扫描候选池，返回有信号的排序结果（Score 降序）
    track_map: {symbol: track}
    """
    from .classifier import classify
    results = []
    for sym in pool:
        track = (track_map or {}).get(sym, classify(sym))
        sig = scan_symbol(ex, sym, track)
        if sig:
            results.append(sig)
        time.sleep(0.3)  # 限速

    results.sort(key=lambda x: x["score"], reverse=True)
    return results
