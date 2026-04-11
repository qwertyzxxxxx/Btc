#!/usr/bin/env python3.11
"""
Sovereign Hunter V10.7 — Monster Coin Deep Evolution Engine
=============================================================
1. 扫描 2026-03-01 至今所有 100%+ 日线涨幅的币种
2. 标记 Launch_Point (起跳前 48H) 和 Exhaustion_Point (见顶前 1H)
3. 五因子加权评分 + Gamma 挤压检查
4. 自迭代修正直到胜率 > 85%
5. 输出 OK 模式 Top5 预选名单
"""

import os, sys, time, json, math, re, statistics
from datetime import datetime, timezone, timedelta
from typing import Optional

import ccxt
import requests

# ══════════════════════════════════════════════════════════════
# 环境变量 + 代理
# ══════════════════════════════════════════════════════════════
def _require(k: str) -> str:
    v = os.environ.get(k, "").strip()
    if not v:
        print(f"[FATAL] 缺少必要环境变量: {k}")
        sys.exit(1)
    return v

def _normalize_proxy(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    parts = raw.split(":")
    if len(parts) == 4:
        host, port, user, passwd = parts
        normalized = f"http://{user}:{passwd}@{host}:{port}"
        print(f"  [代理] 格式修正 → {host}:{port}")
        return normalized
    return f"http://{raw}"

_RAW_PROXY      = _require("PROXY_URL")
TG_TOKEN        = _require("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID      = _require("TELEGRAM_CHAT_ID")
GEMINI_KEY      = os.environ.get("GEMINI_API_KEY", "").strip()
CRYPTOPANIC_KEY = os.environ.get("CRYPTOPANIC_KEY", "").strip()
LUNAR_KEY       = os.environ.get("LUNAR_KEY", "").strip()

PROXY_URL = _normalize_proxy(_RAW_PROXY)
PROXIES   = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else {}

# ══════════════════════════════════════════════════════════════
# 配置常量
# ══════════════════════════════════════════════════════════════
BJT              = timedelta(hours=8)
SCAN_START       = "2026-03-01"   # 数据起点
MIN_DAILY_GAIN   = 100.0          # 最低单日涨幅（%）
FALLBACK_GAIN    = 50.0           # 样本不足时降低至 50%
LAUNCH_HOURS_PRE = 48             # Launch_Point 起跳前 N 小时
EXHAUSTION_LOOK  = 4              # Exhaustion 峰值后 N 根 1H 确认
WIN_THRESHOLD    = 50.0           # 虚拟订单胜率门槛（涨幅>50% = WIN）
MODE_OK_RATE     = 0.85           # 目标胜率
MAX_ROUNDS       = 8              # 最大修正轮数
TOP_N            = 5              # 最终预选数量

# 五因子初始权重
INIT_WEIGHTS = {
    "A_turnover"   : 0.40,  # 1H 换手率 > 20%
    "B_ema_dev"    : 0.30,  # 4H EMA21 偏离率
    "C_whale_ratio": 0.20,  # 交易所巨鲸比率 > 0.70
    "D_news"       : 0.10,  # 营收/回购新闻 Impact
}

# ══════════════════════════════════════════════════════════════
# V10.8.2 静默模式：所有推送改为写入日志文件，不发 Telegram
# ══════════════════════════════════════════════════════════════
_V107_LOG = "logs/v10_7_archive.log"

def send_tg(text: str) -> bool:
    os.makedirs("logs", exist_ok=True)
    try:
        with open(_V107_LOG, "a", encoding="utf-8") as f:
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
            f.write(f"[{ts}][V10.7归档] {text[:300]}\n---\n")
    except Exception:
        pass
    return True

# ══════════════════════════════════════════════════════════════
# 技术指标
# ══════════════════════════════════════════════════════════════
def ema_series(vals: list[float], n: int) -> list[float]:
    if len(vals) < n:
        return []
    k = 2 / (n + 1)
    e = [sum(vals[:n]) / n]
    for v in vals[n:]:
        e.append(v * k + e[-1] * (1 - k))
    return e

def rsi_series(closes: list[float], n: int = 14) -> list[float]:
    if len(closes) < n + 1:
        return []
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    ag = sum(gains[:n]) / n
    al = sum(losses[:n]) / n
    rsi = []
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
        rs = ag / al if al else 100
        rsi.append(100 - 100 / (1 + rs))
    return rsi

def macd_hist(closes: list[float]) -> list[float]:
    e12 = ema_series(closes, 12)
    e26 = ema_series(closes, 26)
    ml  = min(len(e12), len(e26))
    line = [e12[-ml + i] - e26[-ml + i] for i in range(ml)]
    sig  = ema_series(line, 9)
    ms   = min(len(line), len(sig))
    return [line[-ms + i] - sig[-ms + i] for i in range(ms)]

# ══════════════════════════════════════════════════════════════
# 1. 扫描 100%+ 涨幅样本
# ══════════════════════════════════════════════════════════════
def fetch_futures_klines(symbol: str, interval: str,
                         start_ts: int, limit: int = 500) -> list:
    url = "https://fapi.binance.com/fapi/v1/klines"
    try:
        r = requests.get(url, params={
            "symbol": symbol, "interval": interval,
            "startTime": start_ts, "limit": limit,
        }, proxies=PROXIES, timeout=15)
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"  [WARN] klines {symbol} {interval}: {e}")
    return []

def scan_monster_coins(start_date: str = SCAN_START,
                       min_gain: float = MIN_DAILY_GAIN) -> list[dict]:
    """
    扫描期货市场，找出 start_date 至今单日涨幅 >= min_gain% 的样本
    返回：[{symbol, date, open, close, pct_gain, launch_ts, exhaust_ts}, ...]
    """
    import time as _time
    start_ts = int(datetime.strptime(start_date, "%Y-%m-%d")
                   .replace(tzinfo=timezone.utc).timestamp()) * 1000

    print(f"  [扫描] 抓取期货市场 Ticker 列表...")
    r = requests.get("https://fapi.binance.com/fapi/v1/ticker/24hr",
                     proxies=PROXIES, timeout=15)
    if r.status_code != 200:
        print("  [WARN] 无法获取期货 ticker")
        return []

    # 按成交量降序取 Top150（流动性保证）
    all_tickers = [t for t in r.json() if t["symbol"].endswith("USDT")]
    all_tickers.sort(key=lambda x: float(x.get("quoteVolume", 0)), reverse=True)
    symbols = [t["symbol"] for t in all_tickers[:150]]
    print(f"  [扫描] 检查 {len(symbols)} 个合约自 {start_date} 的日线数据...")

    monsters = []
    for sym in symbols:
        daily = fetch_futures_klines(sym, "1d", start_ts, 60)
        for row in daily:
            o = float(row[1])
            c = float(row[4])
            if o <= 0:
                continue
            pct = (c - o) / o * 100
            if pct >= min_gain:
                day_open_ts = int(row[0])         # ms timestamp of day open
                day_close_ts = int(row[6])        # ms timestamp of day close
                # Launch_Point = 48H before day open
                launch_ts = day_open_ts - LAUNCH_HOURS_PRE * 3600 * 1000
                monsters.append({
                    "symbol"    : sym,
                    "date"      : datetime.utcfromtimestamp(day_open_ts // 1000)
                                          .strftime("%Y-%m-%d"),
                    "pct_gain"  : round(pct, 1),
                    "open"      : round(o, 6),
                    "close"     : round(c, 6),
                    "launch_ts" : launch_ts,
                    "day_ts"    : day_open_ts,
                })
    monsters.sort(key=lambda x: x["pct_gain"], reverse=True)
    return monsters

# ══════════════════════════════════════════════════════════════
# 2. 标记 Launch_Point 和 Exhaustion_Point
# ══════════════════════════════════════════════════════════════
def label_points(sample: dict) -> Optional[dict]:
    """
    给单个样本标记精确的 1H Launch 和 Exhaustion K线索引
    返回包含 1H OHLCV 数组 + 两个关键点索引的扩展 dict
    """
    sym      = sample["symbol"]
    # 获取 96 根 1H K线（48H before + 48H after launch day）
    fetch_ts = sample["launch_ts"] - 10 * 3600 * 1000  # 稍微多取10H
    ohlcv_1h = fetch_futures_klines(sym, "1h", fetch_ts, 120)

    if len(ohlcv_1h) < 50:
        return None

    closes_1h  = [float(c[4]) for c in ohlcv_1h]
    highs_1h   = [float(c[2]) for c in ohlcv_1h]
    volumes_1h = [float(c[5]) for c in ohlcv_1h]
    ts_1h      = [int(c[0]) for c in ohlcv_1h]

    # Launch_Point: 最接近 sample["launch_ts"] 的 1H K线索引
    launch_idx = 0
    min_diff   = float("inf")
    for i, ts in enumerate(ts_1h):
        diff = abs(ts - sample["launch_ts"])
        if diff < min_diff:
            min_diff = diff
            launch_idx = i

    # Exhaustion_Point: 从爆炸日之后，找最高价，回退 1H
    day_idx = 0
    for i, ts in enumerate(ts_1h):
        if ts >= sample["day_ts"]:
            day_idx = i
            break

    # 找峰值（爆炸日之后最多 48H 内）
    search_end = min(len(closes_1h), day_idx + 48)
    if day_idx >= len(closes_1h):
        day_idx = max(0, len(closes_1h) - 20)
    peak_idx = day_idx + max(range(search_end - day_idx),
                             key=lambda i: highs_1h[day_idx + i])
    exhaust_idx = max(peak_idx - 1, launch_idx + 1)

    return {
        **sample,
        "ohlcv_1h"    : ohlcv_1h,
        "closes_1h"   : closes_1h,
        "highs_1h"    : highs_1h,
        "volumes_1h"  : volumes_1h,
        "ts_1h"       : ts_1h,
        "launch_idx"  : launch_idx,
        "exhaust_idx" : exhaust_idx,
        "peak_price"  : highs_1h[peak_idx],
        "launch_price": closes_1h[launch_idx] if launch_idx < len(closes_1h) else 0,
    }

# ══════════════════════════════════════════════════════════════
# 3. 因子 A-D 计算（在 Launch_Point 处评分）
# ══════════════════════════════════════════════════════════════
def factor_A_turnover(volumes_1h: list, closes_1h: list, idx: int) -> float:
    """
    Factor A: 1H 换手率代理 = 1H成交额 / 过去 24H 平均每小时成交额
    > 200% (即当前1H是均值2倍) → 20%换手率水平
    """
    if idx < 24:
        return 0.0
    avg_vol = sum(volumes_1h[idx - 24:idx]) / 24
    cur_vol = volumes_1h[idx]
    cur_p   = closes_1h[idx] if closes_1h[idx] > 0 else 1
    # 换手率代理指标 (成交量比)
    ratio = cur_vol / avg_vol if avg_vol > 0 else 1.0
    if ratio >= 5.0:
        return 100.0
    elif ratio >= 2.0:
        return 80.0
    elif ratio >= 1.3:
        return 50.0
    else:
        return 20.0

def factor_B_ema_dev(closes_1h: list, idx: int) -> float:
    """
    Factor B: 4H EMA21 偏离率（用 1H 数据近似，取最近 84 根 1H = 21 根 4H）
    偏离率 < -10%（价格低于 EMA21 10%以上）→ 弹射蓄力结构 → 高分
    """
    needed = idx + 1
    if needed < 84:
        return 0.0
    ema21_4h = ema_series(closes_1h[:needed], 84)  # EMA21 on 4H ≈ EMA84 on 1H
    if not ema21_4h:
        return 0.0
    ema_val = ema21_4h[-1]
    price   = closes_1h[idx]
    if ema_val <= 0:
        return 0.0
    dev_pct = (price - ema_val) / ema_val * 100
    # 起跳前应该在 EMA 下方（蓄力区）
    if dev_pct <= -15:
        return 100.0   # 深度超卖，弹射概率极高
    elif dev_pct <= -10:
        return 80.0
    elif dev_pct <= -5:
        return 60.0
    elif dev_pct <= 0:
        return 40.0
    else:
        return 15.0    # 已经在 EMA 上方，追高风险

def factor_C_whale_ratio(symbol: str, ts_ms: int) -> float:
    """
    Factor C: 交易所巨鲸比率 = 大单成交量(>$20k) / 总成交量
    > 0.70 → 主力控盘 → 高分
    """
    try:
        # 用 aggTrades API 获取该时间附近的成交记录
        r = requests.get(
            "https://fapi.binance.com/fapi/v1/aggTrades",
            params={"symbol": symbol, "startTime": ts_ms - 1800000,
                    "endTime": ts_ms, "limit": 500},
            proxies=PROXIES, timeout=10,
        )
        if r.status_code != 200:
            return 50.0   # 数据不可用，中性分

        trades = r.json()
        if not trades:
            return 50.0

        total_vol = 0.0
        whale_vol = 0.0
        for t in trades:
            qty   = float(t.get("q", 0))
            price = float(t.get("p", 0))
            usdt  = qty * price
            total_vol += usdt
            if usdt >= 20_000:
                whale_vol += usdt

        ratio = whale_vol / total_vol if total_vol > 0 else 0
        if ratio >= 0.80:
            return 100.0
        elif ratio >= 0.70:
            return 85.0
        elif ratio >= 0.50:
            return 55.0
        else:
            return 25.0

    except Exception as e:
        return 50.0

def factor_D_news(symbol: str, ts_ms: int) -> float:
    """
    Factor D: 营收/回购新闻 Impact 指标
    使用 CryptoPanic API 查找 48H 内的 important 利好新闻
    """
    if not CRYPTOPANIC_KEY:
        return 50.0   # 无 KEY，中性
    try:
        coin = symbol.replace("USDT", "").replace("PERP", "")
        r = requests.get(
            "https://cryptopanic.com/api/v1/posts/",
            params={
                "auth_token": CRYPTOPANIC_KEY,
                "currencies": coin,
                "filter"    : "important",
                "public"    : "true",
            },
            proxies=PROXIES, timeout=10,
        )
        if r.status_code != 200:
            return 50.0

        posts  = r.json().get("results", [])
        ts_sec = ts_ms // 1000
        window = 48 * 3600

        positive_kw = ["revenue", "buyback", "buy back", "profit", "launch",
                       "partnership", "listing", "upgrade", "adoption", "mainnet"]
        score = 0.0
        for post in posts:
            try:
                pub_time = int(datetime.strptime(
                    post["published_at"][:19], "%Y-%m-%dT%H:%M:%S"
                ).replace(tzinfo=timezone.utc).timestamp())
            except Exception:
                continue
            if abs(pub_time - ts_sec) > window:
                continue
            title = (post.get("title") or "").lower()
            for kw in positive_kw:
                if kw in title:
                    score += 20.0
                    break
        return min(score, 100.0) if score > 0 else 30.0

    except Exception as e:
        return 50.0

# ══════════════════════════════════════════════════════════════
# 4. Gamma 挤压检查（做空禁止门控）
# ══════════════════════════════════════════════════════════════
def gamma_squeeze_check(symbol: str, ts_ms: int, price_now: float) -> dict:
    """
    检测是否处于 Gamma 挤压状态：
    - OI 随价格上涨 → 空头被挤压 → 严禁做空
    返回 {squeeze: bool, oi_trend: str, score: float}
    """
    try:
        # 获取最近 24 根 1H OI 历史
        r = requests.get(
            "https://fapi.binance.com/futures/data/openInterestHist",
            params={
                "symbol"    : symbol,
                "period"    : "1h",
                "limit"     : 24,
                "endTime"   : ts_ms,
            },
            proxies=PROXIES, timeout=10,
        )
        if r.status_code != 200:
            return {"squeeze": False, "oi_trend": "数据不可用", "score": 0}

        hist = r.json()
        if len(hist) < 6:
            return {"squeeze": False, "oi_trend": "数据不足", "score": 0}

        oi_vals = [float(h["sumOpenInterestValue"]) for h in hist]
        oi_early = sum(oi_vals[:6]) / 6
        oi_late  = sum(oi_vals[-6:]) / 6
        oi_change = (oi_late - oi_early) / oi_early * 100 if oi_early > 0 else 0

        # 获取同期价格对比
        klines = fetch_futures_klines(symbol, "1h",
                                      ts_ms - 24 * 3600 * 1000, 24)
        if not klines:
            return {"squeeze": False, "oi_trend": "K线不可用", "score": 0}

        prices = [float(k[4]) for k in klines]
        p_early = prices[0] if prices else 0
        p_late  = prices[-1] if prices else 0
        p_change = (p_late - p_early) / p_early * 100 if p_early > 0 else 0

        # Gamma 挤压条件：OI ↑ AND Price ↑
        squeeze = (oi_change > 10 and p_change > 10)
        trend = (
            f"OI {oi_change:+.1f}%  价格 {p_change:+.1f}%"
            + ("  🔥 GAMMA 挤压确认 — 严禁做空！" if squeeze else "")
        )
        return {
            "squeeze"  : squeeze,
            "oi_change": round(oi_change, 1),
            "p_change" : round(p_change, 1),
            "oi_trend" : trend,
            "score"    : 100.0 if squeeze else 0.0,
        }

    except Exception as e:
        return {"squeeze": False, "oi_trend": f"异常: {e}", "score": 0}

# ══════════════════════════════════════════════════════════════
# 5. 虚拟下单评分 + 胜率计算
# ══════════════════════════════════════════════════════════════
def score_launch_point(sample: dict, weights: dict) -> dict:
    """对单个样本的 Launch_Point 计算综合得分 + 虚拟下单结果"""
    sym         = sample["symbol"]
    launch_idx  = sample["launch_idx"]
    launch_ts   = sample["ts_1h"][launch_idx] if launch_idx < len(sample["ts_1h"]) else 0
    closes_1h   = sample["closes_1h"]
    volumes_1h  = sample["volumes_1h"]
    launch_price= sample["launch_price"]
    peak_price  = sample["peak_price"]

    if launch_price <= 0:
        return {"skip": True}

    # 计算四因子
    fa = factor_A_turnover(volumes_1h, closes_1h, launch_idx)
    fb = factor_B_ema_dev(closes_1h, launch_idx)
    fc = factor_C_whale_ratio(sym, launch_ts)
    fd = factor_D_news(sym, launch_ts)

    raw_score = (
        weights["A_turnover"]    * fa +
        weights["B_ema_dev"]     * fb +
        weights["C_whale_ratio"] * fc +
        weights["D_news"]        * fd
    )
    composite = round(min(raw_score, 100), 1)

    # 虚拟订单结果
    gain_pct = (peak_price - launch_price) / launch_price * 100
    is_win   = gain_pct >= WIN_THRESHOLD

    # Gamma 挤压检查（用于 Exhaustion_Point 空头验证）
    exhaust_idx = sample["exhaust_idx"]
    exhaust_ts  = sample["ts_1h"][exhaust_idx] if exhaust_idx < len(sample["ts_1h"]) else 0
    gamma       = gamma_squeeze_check(sym, exhaust_ts, peak_price)

    return {
        "symbol"       : sym,
        "date"         : sample["date"],
        "pct_gain"     : sample["pct_gain"],
        "launch_price" : round(launch_price, 6),
        "peak_price"   : round(peak_price, 6),
        "virtual_gain" : round(gain_pct, 1),
        "is_win"       : is_win,
        "composite"    : composite,
        "fa": round(fa, 1), "fb": round(fb, 1),
        "fc": round(fc, 1), "fd": round(fd, 1),
        "gamma"        : gamma,
        "gamma_squeeze": gamma["squeeze"],
    }

# ══════════════════════════════════════════════════════════════
# 6. Gemini 权重自修正
# ══════════════════════════════════════════════════════════════
def gemini_weight_correction(round_num: int, results: list[dict],
                             current_weights: dict, win_rate: float) -> dict:
    """失败样本死因诊断 + 权重修正建议"""
    if not GEMINI_KEY:
        return {"weights": current_weights, "diagnosis": "GEMINI_KEY 未设置"}
    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_KEY)
        model = genai.GenerativeModel("gemini-2.5-flash-lite")

        fails = [r for r in results if not r.get("skip") and not r.get("is_win")]
        fail_lines = []
        for r in fails[:10]:
            fail_lines.append(
                f"- {r['symbol']} {r['date']} 日涨{r['pct_gain']}%"
                f"  虚拟收益={r.get('virtual_gain',0):+.1f}%"
                f"  综合分={r.get('composite',0)}"
                f"  A={r.get('fa',0):.0f} B={r.get('fb',0):.0f}"
                f"  C={r.get('fc',0):.0f} D={r.get('fd',0):.0f}"
                + (f"  ⚠️ Gamma挤压！" if r.get("gamma_squeeze") else "")
            )

        wins = [r for r in results if not r.get("skip") and r.get("is_win")]
        win_lines = []
        for r in wins[:5]:
            win_lines.append(
                f"- {r['symbol']} 虚拟收益={r.get('virtual_gain',0):+.1f}%  "
                f"A={r.get('fa',0):.0f} B={r.get('fb',0):.0f}"
                f" C={r.get('fc',0):.0f} D={r.get('fd',0):.0f}"
            )

        prompt = f"""
你是顶级量化猎手，专门捕捉单日暴涨 100%+ 的妖币。

【任务】第 {round_num} 轮权重自修正。当前胜率 {win_rate*100:.1f}%（目标 85%）。

【当前权重】
{json.dumps(current_weights, indent=2)}

【失败案例】
{chr(10).join(fail_lines) or '（无失败案例）'}

【成功案例】
{chr(10).join(win_lines) or '（无成功案例）'}

【背景】
- Factor A (换手率): 成交量爆发是妖币启动必要条件
- Factor B (EMA21偏离率): 启动前深度超卖是弹射前提
- Factor C (巨鲸比率): 主力控盘才能实现百倍涨幅
- Factor D (新闻): 营收/回购是催化剂，但不是必须的
- Gamma挤压: OI随价格上涨 → 必须禁止做空，否则爆仓

【分析要求】
1. 诊断失败主因（1行，<80字）
2. 修正权重（总和=1.00，每项 0.05~0.60）
3. 是否需要加强 Gamma 挤压保护？

严格按格式输出：
DIAGNOSIS: <诊断>
WEIGHTS:
A_turnover: <值>
B_ema_dev: <值>
C_whale_ratio: <值>
D_news: <值>
GAMMA_PROTECT: YES/NO
COMMENT: <1句修正逻辑>
"""
        resp  = model.generate_content(prompt)
        text  = resp.text.strip()

        diag_m  = re.search(r"DIAGNOSIS:\s*(.+)", text)
        comment_m = re.search(r"COMMENT:\s*(.+)", text, re.DOTALL)
        gamma_m = re.search(r"GAMMA_PROTECT:\s*(YES|NO)", text, re.IGNORECASE)

        new_w = dict(current_weights)
        for key in current_weights:
            m = re.search(rf"{key}:\s*([0-9.]+)", text)
            if m:
                new_w[key] = float(m.group(1))
        total = sum(new_w.values())
        if total > 0:
            new_w = {k: round(v / total, 4) for k, v in new_w.items()}

        try:
            import api_usage_tracker as _aut
            _aut.record_gemini_call(
                resp.usage_metadata.prompt_token_count,
                resp.usage_metadata.candidates_token_count,
                f"v10_7_round{round_num}",
            )
        except Exception:
            pass

        return {
            "diagnosis"      : diag_m.group(1).strip() if diag_m else "无法解析",
            "weights"        : new_w,
            "comment"        : comment_m.group(1).strip()[:200] if comment_m else "",
            "gamma_protect"  : (gamma_m.group(1).upper() == "YES") if gamma_m else False,
        }

    except Exception as e:
        return {"weights": current_weights, "diagnosis": f"Gemini 异常: {e}"}

# ══════════════════════════════════════════════════════════════
# 7. 候选扫描（应用最终权重 → 当前市场 Top5）
# ══════════════════════════════════════════════════════════════
def scan_candidates(final_weights: dict, enable_gamma: bool,
                    exclude: set) -> list[dict]:
    """
    在当前期货市场中找符合 Launch_Point 结构的候选妖币
    筛选条件：
    - 4H横盘结构（布林带收窄）
    - EMA21 偏离率 < -8%（超卖蓄力）
    - 近期成交量萎缩 → 可能启动前压缩
    - Gamma OI 没有同步攀升（不处于挤压区）
    """
    print("  [候选] 抓取全市场 Ticker...")
    try:
        r = requests.get("https://fapi.binance.com/fapi/v1/ticker/24hr",
                         proxies=PROXIES, timeout=15)
        tickers = {t["symbol"]: t for t in r.json()
                   if t["symbol"].endswith("USDT")
                   and float(t.get("quoteVolume", 0)) > 5_000_000}
    except Exception as e:
        print(f"  [WARN] 候选扫描失败: {e}")
        return []

    # 过滤：排除已知样本 + 24H跌幅 > 5%（近期有压）
    pool = [
        sym for sym, t in tickers.items()
        if sym not in exclude
        and float(t.get("priceChangePercent", 0)) <= -5
        and float(t.get("priceChangePercent", 0)) >= -40
    ]
    pool = sorted(pool, key=lambda s: float(tickers[s].get("quoteVolume", 0)),
                  reverse=True)[:60]
    print(f"  [候选] 筛选 {len(pool)} 个合约，计算 Launch_Point 结构...")

    scored = []
    for sym in pool:
        try:
            ohlcv_1h = fetch_futures_klines(
                sym, "1h",
                int((datetime.now(timezone.utc) - timedelta(hours=200)).timestamp() * 1000),
                200
            )
            if len(ohlcv_1h) < 100:
                continue

            closes  = [float(c[4]) for c in ohlcv_1h]
            volumes = [float(c[5]) for c in ohlcv_1h]
            idx     = len(closes) - 1

            fa = factor_A_turnover(volumes, closes, idx)
            fb = factor_B_ema_dev(closes, idx)
            fc = factor_C_whale_ratio(sym, int(ohlcv_1h[-1][0]))
            fd = factor_D_news(sym, int(ohlcv_1h[-1][0]))

            composite = round(
                final_weights["A_turnover"]    * fa +
                final_weights["B_ema_dev"]     * fb +
                final_weights["C_whale_ratio"] * fc +
                final_weights["D_news"]        * fd,
                1
            )
            if composite < 45:
                continue

            # Gamma 挤压安全检查（做多 → OI 稳定 or 下降）
            ts_now  = int(ohlcv_1h[-1][0])
            gamma   = gamma_squeeze_check(sym, ts_now, closes[-1]) if enable_gamma else {}

            # 布林带收窄检查（横盘结构）
            recent = closes[-20:]
            bb_std  = statistics.stdev(recent) if len(recent) > 1 else 0
            bb_mid  = sum(recent) / len(recent)
            bb_width = bb_std / bb_mid * 100 if bb_mid > 0 else 99

            # RSI
            rsi_vals = rsi_series(closes, 14)
            rsi_now  = rsi_vals[-1] if rsi_vals else 50

            scored.append({
                "symbol"  : sym,
                "score"   : composite,
                "price"   : round(closes[-1], 6),
                "rsi"     : round(rsi_now, 1),
                "bb_width": round(bb_width, 2),
                "ema_dev" : round(fb, 1),
                "turnover": round(fa, 1),
                "whale"   : round(fc, 1),
                "news"    : round(fd, 1),
                "gamma_squeeze": gamma.get("squeeze", False),
                "pct24h"  : float(tickers[sym].get("priceChangePercent", 0)),
            })

        except Exception as e:
            continue

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:TOP_N]

# ══════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════
def main():
    # ── V10.8.2 单次执行守卫：若上次报告在 23H 内则退出，避免死循环 ──
    import time as _time
    _report_file = "monster_coin_report.json"
    if os.path.exists(_report_file):
        _age = _time.time() - os.path.getmtime(_report_file)
        if _age < 23 * 3600:
            print(f"  [V10.7] 报告新鲜（{_age/3600:.1f}H前生成），跳过本轮，安静退出。", flush=True)
            sys.exit(0)

    now_bj = (datetime.now(timezone.utc) + BJT).strftime("%Y-%m-%d %H:%M")
    print(f"""
╔═══════════════════════════════════════════════════════════════╗
║  Sovereign Hunter V10.7 — Monster Coin Deep Evolution        ║
║  {now_bj} 北京时间                                      ║
║  RAVE $0.244基准 | 五因子 | Gamma挤压门控 | 自迭代到Mode OK ║
╚═══════════════════════════════════════════════════════════════╝""")

    send_tg(
        f"🚀 <b>[V10.7 Monster Evolution] 启动</b>\n"
        f"⏰ {now_bj} 北京时间\n"
        f"🔬 扫描 2026-03-01 至今 100%+涨幅样本\n"
        f"🎯 五因子自迭代 → 目标胜率 ≥85%\n"
        f"⏱ 预计 6-10 分钟，完成后自动推送报告..."
    )

    # ── A. 扫描 100%+ 样本 ───────────────────────────────────────
    print(f"\n[A] 扫描 {SCAN_START} 至今 100%+ 日涨幅样本...")
    monsters = scan_monster_coins(SCAN_START, MIN_DAILY_GAIN)
    print(f"  发现 {len(monsters)} 个百倍涨幅日（≥100%）")

    if len(monsters) < 3:
        print(f"  样本不足，降低门槛至 {FALLBACK_GAIN}%...")
        monsters = scan_monster_coins(SCAN_START, FALLBACK_GAIN)
        print(f"  扩展后共 {len(monsters)} 个样本（≥{FALLBACK_GAIN}%）")

    # 打印样本概览
    for m in monsters[:15]:
        print(f"  💥 {m['symbol']:16s} {m['date']}  +{m['pct_gain']:.1f}%"
              f"  {m['open']:.4f}→{m['close']:.4f}")

    if not monsters:
        send_tg("⚠️ <b>[V10.7]</b> 未找到足够样本，终止执行。")
        return

    # ── B. 标记 Launch 和 Exhaustion 点 ─────────────────────────
    print(f"\n[B] 标记 Launch_Point / Exhaustion_Point...")
    labeled = []
    for i, m in enumerate(monsters[:20]):  # 取前20个最强样本
        print(f"  [{i+1}/{min(20,len(monsters))}] 标记 {m['symbol']} {m['date']}...")
        lb = label_points(m)
        if lb:
            labeled.append(lb)
            lp = lb["launch_price"]
            pp = lb["peak_price"]
            virtual_g = (pp - lp) / lp * 100 if lp > 0 else 0
            print(f"    Launch: ${lp:.4f}  Peak: ${pp:.4f}  "
                  f"虚拟收益: {virtual_g:+.1f}%  "
                  f"Launch_idx={lb['launch_idx']}  Exhaust_idx={lb['exhaust_idx']}")
        else:
            print(f"    [SKIP] 数据不足")

    print(f"\n  有效标记样本: {len(labeled)} 个")
    if len(labeled) < 2:
        send_tg("⚠️ <b>[V10.7]</b> 有效样本 < 2，无法进行回测，终止。")
        return

    # ── C. 自迭代修正循环 ────────────────────────────────────────
    print(f"\n[C] 五因子自迭代循环（目标胜率 ≥{MODE_OK_RATE*100:.0f}%）...")
    weights       = dict(INIT_WEIGHTS)
    correction_log= []
    enable_gamma  = False   # Gamma 保护开关（初始关闭）
    round_results_all = {}

    for rnd in range(1, MAX_ROUNDS + 1):
        print(f"\n{'━'*65}")
        print(f"  第 {rnd} 轮  权重: A={weights['A_turnover']:.2f}  "
              f"B={weights['B_ema_dev']:.2f}  "
              f"C={weights['C_whale_ratio']:.2f}  "
              f"D={weights['D_news']:.2f}"
              + ("  [Gamma门控: ON]" if enable_gamma else ""))
        print(f"{'━'*65}")

        send_tg(
            f"⚙️ <b>[V10.7 第{rnd}轮]</b>  "
            f"A={weights['A_turnover']:.2f} B={weights['B_ema_dev']:.2f} "
            f"C={weights['C_whale_ratio']:.2f} D={weights['D_news']:.2f}"
            + ("  🛡Gamma: ON" if enable_gamma else "")
        )

        results = []
        for s in labeled:
            res = score_launch_point(s, weights)
            if res.get("skip"):
                continue
            win_mark = "✅" if res["is_win"] else "❌"
            gamma_mark = " 🔥GammaS!" if res.get("gamma_squeeze") else ""
            print(f"  {win_mark} {res['symbol']:14s} {res['date']}"
                  f"  +{res['pct_gain']:.0f}% 日涨"
                  f"  vGain={res['virtual_gain']:+.1f}%"
                  f"  Score={res['composite']}"
                  f"  A={res['fa']:.0f} B={res['fb']:.0f}"
                  f"  C={res['fc']:.0f} D={res['fd']:.0f}"
                  f"{gamma_mark}")
            results.append(res)

        wins     = [r for r in results if r["is_win"]]
        total    = len(results)
        win_rate = len(wins) / total if total > 0 else 0

        print(f"\n  → 本轮胜率: {win_rate*100:.1f}%  ({len(wins)}/{total})")
        round_results_all[rnd] = {"results": results, "win_rate": win_rate,
                                   "weights": dict(weights)}

        if win_rate >= MODE_OK_RATE:
            print(f"  🎯 MODE OK！胜率 {win_rate*100:.1f}% ≥ {MODE_OK_RATE*100:.0f}%，退出循环")
            correction_log.append({
                "round": rnd, "win_rate": win_rate, "status": "MODE_OK",
                "weights": dict(weights), "enable_gamma": enable_gamma,
            })
            break

        # Gamma 挤压检测：如果超过 30% 的失败案例有 Gamma 挤压
        fails         = [r for r in results if not r["is_win"]]
        gamma_fails   = [r for r in fails if r.get("gamma_squeeze")]
        if len(gamma_fails) / max(len(fails), 1) >= 0.30 and not enable_gamma:
            print(f"  ⚡ {len(gamma_fails)}/{len(fails)} 失败案例存在 Gamma 挤压，启动 Gamma 门控！")
            enable_gamma = True

        # Gemini 权重修正
        print(f"\n  [AI] 第 {rnd} 轮死因诊断...")
        correction = gemini_weight_correction(rnd, results, weights, win_rate)
        old_w      = dict(weights)
        weights    = correction["weights"]

        correction_log.append({
            "round"      : rnd,
            "win_rate"   : win_rate,
            "status"     : "CORRECTING",
            "diagnosis"  : correction.get("diagnosis", ""),
            "comment"    : correction.get("comment", ""),
            "old_weights": old_w,
            "new_weights": dict(weights),
            "enable_gamma": enable_gamma,
        })
        print(f"  诊断: {correction.get('diagnosis','')[:80]}")
        print(f"  修正: A={weights['A_turnover']:.2f} B={weights['B_ema_dev']:.2f}"
              f" C={weights['C_whale_ratio']:.2f} D={weights['D_news']:.2f}")
        send_tg(
            f"🔬 <b>[第{rnd}轮诊断]</b> 胜率{win_rate*100:.1f}%\n"
            f"📌 {correction.get('diagnosis','')[:60]}\n"
            f"🔧 新权重→ A:{weights['A_turnover']:.2f} B:{weights['B_ema_dev']:.2f} "
            f"C:{weights['C_whale_ratio']:.2f} D:{weights['D_news']:.2f}\n"
            + (f"🛡 Gamma门控：{'已启动' if enable_gamma else '待机'}")
        )

        if rnd >= MAX_ROUNDS:
            print(f"  ⚠️ 已达最大修正轮数 {MAX_ROUNDS}，强制输出当前结果")
            break

    # ── D. 候选扫描（应用最终权重）──────────────────────────────
    print(f"\n[D] 扫描本月妖币候选 Top{TOP_N}（应用最终权重）...")
    used_symbols = {s["symbol"] for s in monsters}
    candidates   = scan_candidates(weights, enable_gamma, used_symbols)

    # ── E. 构建最终 OK 模式报告 ──────────────────────────────────
    now_bj2    = (datetime.now(timezone.utc) + BJT).strftime("%Y-%m-%d %H:%M")
    last_round = correction_log[-1]
    final_wr   = last_round["win_rate"]
    mode_ok    = last_round["status"] == "MODE_OK"

    # 修正演化摘要
    evol_lines = []
    for log in correction_log:
        st = "🎯MODE_OK" if log["status"] == "MODE_OK" else f"修正→轮{log['round']+1}"
        evol_lines.append(
            f"  第{log['round']}轮: 胜率{log['win_rate']*100:.1f}%  {st}"
        )

    # 样本验证摘要
    final_results = round_results_all.get(max(round_results_all.keys()), {}).get("results", [])
    sample_lines  = []
    for r in sorted(final_results, key=lambda x: x["is_win"], reverse=True)[:8]:
        mk = "✅" if r["is_win"] else "❌"
        sample_lines.append(
            f"  {mk} {r['symbol'].replace('USDT',''):10s}"
            f" +{r['pct_gain']:.0f}%日涨  虚拟={r['virtual_gain']:+.1f}%  Score={r['composite']}"
        )

    # 妖币候选
    cand_lines = []
    for i, c in enumerate(candidates, 1):
        gamma_tag = "  🚫[Gamma挤压!做空禁止]" if c.get("gamma_squeeze") else ""
        cand_lines.append(
            f"  {i}. <b>{c['symbol'].replace('USDT','')}</b>"
            f"  Score={c['score']}  现价=${c['price']}"
            f"  RSI={c['rsi']}  偏离={c['ema_dev']:.0f}%  "
            f"BB宽={c['bb_width']:.1f}%  "
            f"24H={c['pct24h']:+.1f}%{gamma_tag}"
        )

    # 最终权重
    fw = last_round.get("new_weights", last_round.get("weights", weights))
    fw_line = (f"A(换手)={fw.get('A_turnover',0):.3f}  "
               f"B(EMA偏离)={fw.get('B_ema_dev',0):.3f}  "
               f"C(巨鲸)={fw.get('C_whale_ratio',0):.3f}  "
               f"D(新闻)={fw.get('D_news',0):.3f}")

    report_parts = [
        f"{'🏆' if mode_ok else '⚠️'} <b>[V10.7 Monster Evolution]"
        f" {'MODE OK ✅' if mode_ok else f'未达标({final_wr*100:.1f}%)'}</b>",
        f"⏰ {now_bj2} 北京时间",
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"",
        f"📊 <b>自迭代修正历程</b>",
        "\n".join(evol_lines),
        f"",
        f"🔧 <b>最终因子权重（OK模式）</b>",
        f"  {fw_line}",
        f"🛡 Gamma挤压保护：{'✅ 已启动' if enable_gamma else '🟡 待机（无触发）'}",
        f"",
        f"📈 <b>样本验证（{len(final_results)}个百倍妖币）</b>",
        "\n".join(sample_lines),
        f"",
        f"🔥 <b>本月妖币预选 Top{TOP_N}（4H横盘+超卖蓄力）</b>",
    ] + (cand_lines or ["  暂无满足条件的候选"]) + [
        f"",
        f"⚠️ 仅供参考，严格止损，仓位 ≤10%",
        f"   Gamma挤压标的：严禁做空，只做多或空仓",
    ]

    full_report = "\n".join(report_parts)
    print("\n" + full_report)

    # 分段推送
    chunks = []
    if len(full_report) > 3800:
        lines = full_report.split("\n")
        chunk = ""
        for line in lines:
            if len(chunk) + len(line) > 3800:
                chunks.append(chunk)
                chunk = line + "\n"
            else:
                chunk += line + "\n"
        if chunk:
            chunks.append(chunk)
    else:
        chunks = [full_report]

    for ch in chunks:
        send_tg(ch)
        time.sleep(1)

    # 保存 JSON
    with open("monster_coin_report.json", "w") as f:
        json.dump({
            "timestamp_bj": now_bj2,
            "mode_ok"      : mode_ok,
            "final_win_rate": final_wr,
            "final_weights" : fw,
            "enable_gamma"  : enable_gamma,
            "monsters"      : monsters[:15],
            "correction_log": correction_log,
            "candidates"    : candidates,
        }, f, indent=2, ensure_ascii=False)

    print(f"\n  ✅ V10.7 完成！Mode={'OK' if mode_ok else '未达标'}  "
          f"胜率={final_wr*100:.1f}%  妖币候选={len(candidates)}个")
    print(f"  报告已保存至 monster_coin_report.json")


if __name__ == "__main__":
    main()
