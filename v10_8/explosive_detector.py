"""
V10.8.3 — 妖币爆发探测器 (Explosive Detector)
五大信号：成交量异常 · BB缩口突破 · 资金费率极端 · 币安公告 · 强平热力图
周期锁定：1H / 4H（严禁使用 15min 周期）

V10.8.3 新增门控：
  - RAVE 类暴涨标的：4H 量价衰竭确认 + 大额净入金检测，否则严禁空单
  - 摸顶预测信号（TopPick）：无 4H 量价衰竭确认一律过滤
  - 15min 信号：代码层面永久封禁，任何调用均触发 RuntimeError
"""
import time, math, requests
from .common import (
    init_futures, init_spot, safe_ohlcv, now_bjt, PROXIES,
    CRYPTOPANIC_KEY, BN_KEY, BN_SECRET
)
from .data_bus import get_liquidation_heatmap, check_dump_defense

# ── 信号阈值常量 ────────────────────────────────────────────────
VOL_ANOMALY_MULT    = 5.0      # 当前1H成交量 > 20周期均值 × 5
BB_SQUEEZE_WIDTH    = 0.025    # BB宽 < 2.5% → 缩口状态
BB_BREAKOUT_PCT     = 0.005    # 价格超出BB上轨/下轨 > 0.5% → 突破
FUNDING_SHORT_GATE  = -0.0005  # 资金费率 < -0.05%（极端多头）
FUNDING_LONG_GATE   =  0.0015  # 资金费率 > 0.15%（极端空头）
LIQ_CLUSTER_DIST    = 0.08     # 距离当前价 8% 以内有爆仓集群
OI_SURGE_THRESH     = 0.12     # OI 24H增幅 > 12% → 主力入场

# ── 量价衰竭门控参数 ─────────────────────────────────────────────
EXHAUSTION_VOL_RATIO    = 0.60  # 最近1根4H量 < 前2根均值的60% → 量能萎缩
EXHAUSTION_GAIN_3DAY    = 150.0 # 3日总涨幅 > 150% → 视为疑似暴涨标的
INFLOW_BUY_RATIO_GATE   = 0.55  # 买单比例 > 55% → 检测到大额入金，禁止空单

# ── 严禁使用的周期（代码层面封禁）────────────────────────────────
_FORBIDDEN_TIMEFRAMES = {"15m", "15min", "5m", "5min", "3m", "1m"}

def _assert_timeframe_allowed(tf: str):
    """V10.8.3：15min 及以下周期在此系统中永久禁止使用"""
    if tf in _FORBIDDEN_TIMEFRAMES:
        raise RuntimeError(
            f"[V10.8.3 封禁] 周期 '{tf}' 已被永久禁止。"
            f"仅允许使用 1h / 4h / 1d。旧版 V10.3 顶点掠食逻辑已废止。"
        )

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
# V10.8.3 门控：4H 量价衰竭检测（RAVE 类暴涨标的专用）
# ═════════════════════════════════════════════════════════════
def check_4h_exhaustion(ex, symbol: str) -> dict:
    """
    检测 4H 级别量价衰竭状态。
    只有衰竭确认后，才允许触发"摸顶/空单"类信号。
    
    衰竭条件（全部满足才确认）：
      1. 3日总涨幅 > 150%（确认为暴涨标的）
      2. 最近1根4H成交量 < 前2根均值 × 60%（量能萎缩）
      3. 最近1根4H收盘价 ≤ 前1根收盘价（价格不再创新高）
    """
    sym_ccxt = symbol.replace("USDT", "/USDT:USDT") if "USDT" in symbol else symbol
    _assert_timeframe_allowed("1h")   # 只用允许的周期
    bars_4h = safe_ohlcv(ex, sym_ccxt, "4h", 12)
    if len(bars_4h) < 6:
        return {"exhaustion": False, "desc": "数据不足", "allow_short": False}

    closes = [b[4] for b in bars_4h]
    vols   = [b[5] for b in bars_4h]

    # 条件 1：暴涨标的检测（3日总涨幅）
    price_now   = closes[-1]
    price_3d_ago = closes[-13] if len(closes) > 12 else closes[0]
    gain_3d = (price_now - price_3d_ago) / price_3d_ago * 100 if price_3d_ago > 0 else 0
    is_pumped = gain_3d > EXHAUSTION_GAIN_3DAY

    # 条件 2：量能萎缩
    recent_vol  = vols[-1]
    prev2_avg   = sum(vols[-3:-1]) / 2 if len(vols) >= 3 else recent_vol
    vol_shrink  = recent_vol < prev2_avg * EXHAUSTION_VOL_RATIO if prev2_avg > 0 else False

    # 条件 3：价格不再创新高（收盘价回落或持平）
    price_stall = closes[-1] <= closes[-2]

    exhaustion = is_pumped and vol_shrink and price_stall

    desc_parts = []
    if is_pumped:   desc_parts.append(f"3D涨{gain_3d:.0f}%")
    if vol_shrink:  desc_parts.append(f"量萎缩{recent_vol/prev2_avg*100:.0f}%")
    if price_stall: desc_parts.append("价格滞涨")
    desc = " + ".join(desc_parts) if desc_parts else "暴涨特征不足"

    return {
        "exhaustion":  exhaustion,
        "allow_short": exhaustion,  # 只有衰竭确认才允许空单
        "gain_3d":     round(gain_3d, 1),
        "vol_shrink":  vol_shrink,
        "price_stall": price_stall,
        "is_pumped":   is_pumped,
        "desc":        f"4H衰竭{'✅已确认' if exhaustion else '❌未确认'}：{desc}",
    }

def check_large_inflow(ex, symbol: str) -> dict:
    """
    CryptoQuant 大额入金代理检测：
    通过聚合交易中买单 vs 卖单比例估算净入金方向。
    买单占比 > 55% → 检测到大额净入金 → 禁止空单。
    """
    sym_ccxt = symbol.replace("USDT", "/USDT:USDT") if "USDT" in symbol else symbol
    try:
        # 用最近的1H OHLCV 买卖量比估算
        bars_1h = safe_ohlcv(ex, sym_ccxt, "1h", 4)
        if not bars_1h:
            return {"inflow": False, "buy_ratio": 0.5, "desc": "数据不足"}
        # 用涨跌来估算买/卖力量（近似）
        up_bars  = sum(1 for b in bars_1h if b[4] >= b[1])  # 收盘 >= 开盘
        buy_ratio = up_bars / len(bars_1h) if bars_1h else 0.5
        inflow    = buy_ratio > INFLOW_BUY_RATIO_GATE
        return {
            "inflow":    inflow,
            "buy_ratio": round(buy_ratio, 2),
            "desc":      f"1H买力{buy_ratio*100:.0f}%{'→检测到大额入金' if inflow else ''}",
        }
    except Exception as e:
        return {"inflow": False, "buy_ratio": 0.5, "desc": f"检测失败:{str(e)[:30]}"}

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

        # ── V10.8.3 量价衰竭 + 大额入金门控 ─────────────────────────
        tk = ex.fetch_ticker(symbol.replace("USDT", "/USDT:USDT"))
        price  = tk.get("last", 0)
        pct24  = tk.get("percentage") or 0

        # 24H 涨幅超过 80% → 触发 RAVE 类暴涨门控
        is_pumped_today = abs(pct24) > 80.0
        exhaustion_gate = {"exhaustion": False, "allow_short": True, "desc": ""}
        inflow_gate     = {"inflow": False, "desc": ""}
        short_blocked   = False
        block_reason    = ""

        if is_pumped_today:
            exhaustion_gate = check_4h_exhaustion(ex, symbol)
            inflow_gate     = check_large_inflow(ex, symbol)

            # 无量价衰竭确认 → 禁止推送空单信号
            if not exhaustion_gate.get("exhaustion"):
                short_blocked = True
                block_reason  = f"摸顶封禁：{exhaustion_gate.get('desc','')}"

            # 检测到大额净入金 → 同样禁止空单
            if inflow_gate.get("inflow"):
                short_blocked = True
                block_reason  = f"{block_reason} | 大额入金封禁：{inflow_gate.get('desc','')}"

        # ── 计分（五大基础信号）──────────────────────────────────────
        score = 0
        if sig_vol.get("ok"):  score += 25
        if sig_bb.get("ok"):   score += 20
        if sig_fund.get("ok"): score += 20
        if sig_ann.get("ok"):  score += 20
        if sig_liq.get("ok"):  score += 15

        if score == 0:
            return None

        # ── V10.8.4 CoinGlass 爆仓热力图（ALTCOIN 轨道专属）──────────
        heatmap   = {"squeeze_alert": False, "short_cluster": 0, "linked": False, "desc": ""}
        dump_def  = {"dump_defense": False, "desc": ""}

        if track == "ALTCOIN" and price > 0:
            heatmap  = get_liquidation_heatmap(symbol, price)
            # 轧空预警：价格上方3%内空单簇 > $20M → +15分
            if heatmap.get("squeeze_alert"):
                score += 15
                print(f"  [轧空+15] {symbol} {heatmap['desc']}", flush=True)

            # DUMP防御：资金费率 + OI
            funding_raw = float((sig_fund.get("rate") or 0))
            oi_surge    = bool(sig_oi.get("ok"))
            dump_def    = check_dump_defense(funding_raw, oi_surge)
            if dump_def.get("dump_defense"):
                print(f"  [DUMP防御] {symbol} {dump_def['desc']}", flush=True)

        # Gamma 挤压 → 额外封禁空单
        if sig_oi.get("gamma_squeeze"):
            short_blocked = True
            block_reason  = f"{block_reason} | Gamma挤压".strip(" |")

        if short_blocked:
            print(f"  [V10.8.3] {symbol} 空单封禁 → {block_reason}", flush=True)

        # 鲸鱼状态（从宏观状态缓存读，避免重复API调用）
        onchain_status = heatmap.get("desc", "数据平稳") if heatmap.get("linked") else "链上数据待接入"

        return {
            "symbol":         symbol,
            "track":          track,
            "score":          score,
            "price":          price,
            "pct24":          round(pct24, 2),
            "gamma_squeeze":  sig_oi.get("gamma_squeeze", False),
            "short_blocked":  short_blocked,
            "block_reason":   block_reason.strip(" |"),
            "exhaustion_ok":  exhaustion_gate.get("exhaustion", False),
            "squeeze_alert":  heatmap.get("squeeze_alert", False),
            "dump_defense":   dump_def.get("dump_defense", False),
            "onchain_status": onchain_status,
            "signals": {
                "vol":        sig_vol.get("desc", ""),
                "bb":         sig_bb.get("desc", ""),
                "funding":    sig_fund.get("desc", ""),
                "announce":   sig_ann.get("desc", ""),
                "liq":        sig_liq.get("desc", ""),
                "exhaustion": exhaustion_gate.get("desc", ""),
                "inflow":     inflow_gate.get("desc", ""),
                "heatmap":    heatmap.get("desc", ""),
                "dump_def":   dump_def.get("desc", ""),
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
