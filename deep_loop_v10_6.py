#!/usr/bin/env python3.11
"""
Sovereign Hunter V10.6 — Deep-Loop 自迭代收割引擎
=======================================================
1. 载入 RAVE ($0.244 基准) + HYPE 作为特征向量
2. 扫描跌幅 Top 20 → 72H 4H信号历史重演回测
3. Gemini 死因诊断 → 3 轮权重自修正
4. 输出 OK-模式确认报告 + 本月妖币预选 Top5
周期：1H / 4H（不含 15min）
"""

import os, sys, time, json, math, re, statistics
from datetime import datetime, timezone, timedelta

import ccxt
import requests

# ══════════════════════════════════════════════════════════════
# 环境变量
# ══════════════════════════════════════════════════════════════
def _require(key: str) -> str:
    v = os.environ.get(key, "").strip()
    if not v:
        print(f"[FATAL] 缺少必要环境变量: {key}")
        sys.exit(1)
    return v

_RAW_PROXY  = _require("PROXY_URL")
TG_TOKEN    = _require("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID  = _require("TELEGRAM_CHAT_ID")
GEMINI_KEY  = os.environ.get("GEMINI_API_KEY", "").strip()

# ══════════════════════════════════════════════════════════════
# 代理规范化（与 radar_probe.py 完全一致）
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
        normalized = f"http://{user}:{passwd}@{host}:{port}"
        print(f"  [INFO] PROXY_URL 格式已自动修正 → {host}:{port}")
        return normalized
    return f"http://{raw}"

PROXY_URL = _normalize_proxy(_RAW_PROXY)
PROXIES   = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else {}

# ══════════════════════════════════════════════════════════════
# 配置常量
# ══════════════════════════════════════════════════════════════
RAVE_START_PRICE  = 0.244     # RAVE 基准起点（[引用 1.3]）
REF_SYMBOLS       = ["RAVE/USDT", "HYPE/USDT"]   # 基准特征向量
TOP_N_LOSERS      = 20        # 跌幅榜扫描数量
LOOKBACK_H        = 504       # 历史重演窗口（21天 = 126根4H K线，足够回测）
TIMEFRAMES        = ["1h", "4h"]   # 严禁 15min
HOLD_CANDLES_4H   = 3         # 持仓 3×4H = 12H
HIT_THRESHOLD_PCT = 5.0       # 命中阈值（>5%涨幅）
CORRECTION_ROUNDS = 3         # 自我修正轮数
SIGNAL_SCORE_GATE = 42        # 信号触发最低分（熊市降低阈值）
MAX_CANDIDATES    = 5         # 妖币预选数量
MIN_VOL_USD       = 3_000_000 # 跌幅榜最低日成交量（过滤僵尸币）
BJT = timedelta(hours=8)

# ══════════════════════════════════════════════════════════════
# V10.8.2 静默模式：所有推送改为写入日志文件，不发 Telegram
# ══════════════════════════════════════════════════════════════
_V106_LOG = "logs/v10_6_archive.log"

def send_telegram(text: str) -> bool:
    os.makedirs("logs", exist_ok=True)
    try:
        with open(_V106_LOG, "a", encoding="utf-8") as f:
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
            f.write(f"[{ts}][V10.6归档] {text[:300]}\n---\n")
    except Exception:
        pass
    return True

# ══════════════════════════════════════════════════════════════
# 技术指标计算
# ══════════════════════════════════════════════════════════════
def ema_series(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    k   = 2 / (period + 1)
    ema = [sum(values[:period]) / period]
    for v in values[period:]:
        ema.append(v * k + ema[-1] * (1 - k))
    return ema

def rsi_series(closes: list[float], period: int = 14) -> list[float]:
    if len(closes) < period + 1:
        return []
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0))
        losses.append(max(-diff, 0))
    rsi_vals = []
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
        rs = ag / al if al != 0 else 100
        rsi_vals.append(100 - 100 / (1 + rs))
    return rsi_vals

def macd_histogram(closes: list[float]) -> list[float]:
    e12 = ema_series(closes, 12)
    e26 = ema_series(closes, 26)
    min_l = min(len(e12), len(e26))
    line  = [e12[-min_l + i] - e26[-min_l + i] for i in range(min_l)]
    sig   = ema_series(line, 9)
    min_s = min(len(line), len(sig))
    return [line[-min_s + i] - sig[-min_s + i] for i in range(min_s)]

# ══════════════════════════════════════════════════════════════
# 加权信号引擎（可自修正）
# ══════════════════════════════════════════════════════════════
DEFAULT_WEIGHTS = {
    "ema_cross" : 0.30,   # EMA20 穿越 EMA50 → 趋势确认
    "macd_bull" : 0.25,   # MACD histogram 由负转正
    "rsi_bounce": 0.20,   # RSI <45 后反弹 >50
    "vol_spike" : 0.15,   # 成交量 > 1.5x 均量
    "rave_corr" : 0.10,   # 与 RAVE 启动模式相关性
}

def score_signal(candle_idx: int,
                 closes: list[float],
                 highs:  list[float],
                 lows:   list[float],
                 volumes:list[float],
                 rave_pattern: list[float],
                 weights: dict) -> float:
    """对第 candle_idx 根4H蜡烛计算信号评分(0-100)"""
    if candle_idx < 35:
        return 0.0

    c_slice = closes[:candle_idx + 1]
    v_slice = volumes[:candle_idx + 1]

    e20 = ema_series(c_slice, 20)
    e50 = ema_series(c_slice, 50)
    if len(e20) < 2 or len(e50) < 2:
        return 0.0

    # EMA Cross Score
    ema_score = 0.0
    if e20[-1] > e50[-1]:
        ema_score = 70.0
        if e20[-2] <= e50[-2]:
            ema_score = 100.0   # 刚刚金叉

    # MACD Histogram Score
    hist = macd_histogram(c_slice)
    macd_score = 0.0
    if len(hist) >= 2:
        if hist[-1] > 0 and hist[-2] <= 0:
            macd_score = 100.0  # 刚刚由负转正
        elif hist[-1] > 0:
            macd_score = 60.0
        elif hist[-1] > hist[-2]:
            macd_score = 40.0   # 仍负但在收窄

    # RSI Bounce Score（含极度超卖捕捉）
    rsi_vals = rsi_series(c_slice)
    rsi_score = 0.0
    if len(rsi_vals) >= 3:
        r_now  = rsi_vals[-1]
        r_prev = rsi_vals[-3]
        if r_prev < 45 and r_now > 50:
            rsi_score = 100.0
        elif r_prev < 50 and r_now > r_prev:
            rsi_score = 60.0
        elif r_prev < 25 and r_now > r_prev:
            rsi_score = 85.0   # 极度超卖后任何反弹都有价值
        elif r_now < 25:
            rsi_score = 55.0   # 极度超卖区（潜在弹射点）
        elif r_now < 35:
            rsi_score = 40.0   # 深度超卖

    # Volume Spike Score
    vol_score = 0.0
    if len(v_slice) >= 20:
        avg_vol = sum(v_slice[-20:-1]) / 19
        cur_vol = v_slice[-1]
        ratio   = cur_vol / avg_vol if avg_vol > 0 else 1.0
        if ratio >= 2.5:
            vol_score = 100.0
        elif ratio >= 1.5:
            vol_score = 70.0
        elif ratio >= 1.2:
            vol_score = 40.0

    # RAVE Correlation Score（与基准启动模式相关）
    rave_score = 0.0
    if rave_pattern and len(c_slice) >= len(rave_pattern):
        window = c_slice[-len(rave_pattern):]
        # 计算形态相似度（皮尔逊相关系数的简化版）
        try:
            w_norm = [(x - min(window)) / (max(window) - min(window) + 1e-9) for x in window]
            r_norm = [(x - min(rave_pattern)) / (max(rave_pattern) - min(rave_pattern) + 1e-9) for x in rave_pattern]
            n = len(w_norm)
            mean_w = sum(w_norm) / n
            mean_r = sum(r_norm) / n
            cov = sum((w_norm[i] - mean_w) * (r_norm[i] - mean_r) for i in range(n))
            std_w = math.sqrt(sum((x - mean_w) ** 2 for x in w_norm))
            std_r = math.sqrt(sum((x - mean_r) ** 2 for x in r_norm))
            corr = cov / (std_w * std_r + 1e-9)
            rave_score = max(0.0, corr * 100)
        except Exception:
            rave_score = 0.0

    # 加权汇总
    total = (
        weights.get("ema_cross",  0.3)  * ema_score  +
        weights.get("macd_bull",  0.25) * macd_score +
        weights.get("rsi_bounce", 0.20) * rsi_score  +
        weights.get("vol_spike",  0.15) * vol_score  +
        weights.get("rave_corr",  0.10) * rave_score
    )
    return round(min(total, 100), 1)

# ══════════════════════════════════════════════════════════════
# 历史回测引擎
# ══════════════════════════════════════════════════════════════
def backtest_symbol(symbol: str,
                    ohlcv: list,
                    rave_pattern: list[float],
                    weights: dict,
                    gate: float = SIGNAL_SCORE_GATE) -> dict:
    """
    对单个币种的 OHLCV（4H） 进行全历史信号模拟
    返回：hits, misses, total_signals, avg_gain, max_gain, avg_drawdown
    """
    closes  = [c[4] for c in ohlcv]
    highs   = [c[2] for c in ohlcv]
    lows    = [c[3] for c in ohlcv]
    volumes = [c[5] for c in ohlcv]

    hits, misses = [], []
    used_candles  = set()   # 防止信号重叠

    for i in range(35, len(closes) - HOLD_CANDLES_4H):
        if any(j in used_candles for j in range(i, i + HOLD_CANDLES_4H)):
            continue
        sc = score_signal(i, closes, highs, lows, volumes, rave_pattern, weights)
        if sc < gate:
            continue

        entry_price = closes[i]
        exit_slice  = closes[i + 1 : i + 1 + HOLD_CANDLES_4H]
        low_slice   = lows[i + 1 : i + 1 + HOLD_CANDLES_4H]

        if not exit_slice:
            continue

        exit_price  = exit_slice[-1]
        min_low     = min(low_slice)
        gain_pct    = (exit_price - entry_price) / entry_price * 100
        drawdown    = (min_low - entry_price) / entry_price * 100  # 负数

        record = {
            "symbol"    : symbol,
            "candle_idx": i,
            "entry"     : round(entry_price, 6),
            "exit"      : round(exit_price, 6),
            "score"     : sc,
            "gain_pct"  : round(gain_pct, 2),
            "drawdown"  : round(drawdown, 2),
        }

        if gain_pct >= HIT_THRESHOLD_PCT:
            hits.append(record)
        else:
            misses.append(record)

        for j in range(i, i + HOLD_CANDLES_4H):
            used_candles.add(j)

    total = len(hits) + len(misses)
    hit_rate = len(hits) / total * 100 if total > 0 else 0.0

    gains_all = [r["gain_pct"] for r in hits + misses]
    dd_all    = [r["drawdown"] for r in hits + misses]

    return {
        "symbol"       : symbol,
        "total_signals": total,
        "hits"         : len(hits),
        "misses"       : len(misses),
        "hit_rate_pct" : round(hit_rate, 1),
        "avg_gain_pct" : round(statistics.mean(gains_all), 2) if gains_all else 0.0,
        "max_gain_pct" : round(max(gains_all), 2) if gains_all else 0.0,
        "avg_drawdown" : round(statistics.mean(dd_all), 2) if dd_all else 0.0,
        "miss_records" : misses[:5],   # 最多传5条给 Gemini 分析
    }

# ══════════════════════════════════════════════════════════════
# Gemini 死因诊断 + 权重修正
# ══════════════════════════════════════════════════════════════
def gemini_death_diagnosis(
    round_num: int,
    backtest_results: list[dict],
    current_weights: dict,
    global_context: str,
) -> dict:
    """
    向 Gemini 传入失败交易摘要 + 当前权重，
    返回修正后的新权重 dict + 诊断文本
    """
    if not GEMINI_KEY:
        return {"weights": current_weights, "diagnosis": "GEMINI_KEY 未设置"}

    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_KEY)
        model = genai.GenerativeModel("gemini-2.5-flash-lite")

        # 构建失败样本摘要
        fail_summary_lines = []
        for r in backtest_results:
            if r["misses"] == 0:
                continue
            fail_summary_lines.append(
                f"- {r['symbol']}: 命中率={r['hit_rate_pct']}%  "
                f"失败次数={r['misses']}  平均回撤={r['avg_drawdown']}%  "
                f"平均收益={r['avg_gain_pct']}%"
            )
            for m in r.get("miss_records", []):
                fail_summary_lines.append(
                    f"    ↳ 信号分={m['score']}  入场={m['entry']:.6f}  "
                    f"结果={m['gain_pct']:+.2f}%  最大回撤={m['drawdown']:.2f}%"
                )

        fail_text = "\n".join(fail_summary_lines[:60]) or "（无失败样本）"

        prompt = f"""
你是量化策略优化专家，专注于山寨币 4H 周期趋势跟踪。

【当前信号权重（第 {round_num} 轮）】
{json.dumps(current_weights, indent=2, ensure_ascii=False)}

【基准参考】
RAVE 启动模式：从 $0.244 开始，6倍暴涨。HYPE 同类型超跌反弹妖币。
市场背景：{global_context}

【本轮失败交易（信号触发但未涨 5% 的交易）】
{fail_text}

【你的任务】
1. 分析失败原因（脱钩？时机错误？趋势过强？成交量假信号？）
2. 给出权重修正建议（每个权重范围 0.05 ~ 0.50，总和必须 = 1.00）
3. 一句话总结"死亡模式"

输出格式（必须严格遵守，不要额外文字）：
DIAGNOSIS: <死亡原因，1句话，<80字>
WEIGHTS:
ema_cross: <0.00~0.50>
macd_bull: <0.00~0.50>
rsi_bounce: <0.00~0.50>
vol_spike: <0.00~0.50>
rave_corr: <0.00~0.50>
COMMENT: <1-2句修正逻辑说明>
"""
        resp = model.generate_content(prompt)
        text = resp.text.strip()

        # 解析 DIAGNOSIS
        diag_match = re.search(r"DIAGNOSIS:\s*(.+)", text)
        diagnosis  = diag_match.group(1).strip() if diag_match else "无法解析诊断"

        # 解析 WEIGHTS
        new_weights = dict(current_weights)
        for key in current_weights:
            m = re.search(rf"{key}:\s*([0-9.]+)", text)
            if m:
                new_weights[key] = float(m.group(1))

        # 确保总和 = 1.0
        total = sum(new_weights.values())
        if total > 0:
            new_weights = {k: round(v / total, 4) for k, v in new_weights.items()}

        # 解析 COMMENT
        comment_match = re.search(r"COMMENT:\s*(.+)", text, re.DOTALL)
        comment = comment_match.group(1).strip()[:200] if comment_match else ""

        # 记录 API 用量
        try:
            import api_usage_tracker as _aut
            _aut.record_gemini_call(
                resp.usage_metadata.prompt_token_count,
                resp.usage_metadata.candidates_token_count,
                f"deep_loop_round{round_num}",
            )
        except Exception:
            pass

        return {
            "diagnosis" : diagnosis,
            "weights"   : new_weights,
            "comment"   : comment,
            "raw"       : text[:500],
        }

    except Exception as e:
        return {"weights": current_weights, "diagnosis": f"Gemini 异常: {e}"}

# ══════════════════════════════════════════════════════════════
# 妖币候选扫描（应用最终权重）
# ══════════════════════════════════════════════════════════════
def scan_moonshot_candidates(
    spot: ccxt.binance,
    final_weights: dict,
    rave_pattern: list[float],
    exclude_syms: set,
    top_n: int = MAX_CANDIDATES,
) -> list[dict]:
    """
    在全市场中找现价接近启动位的候选妖币（非跌幅榜自身）
    筛选条件：7d跌幅 > 20%  + 当前1H/4H信号分 ≥ 60
    """
    print("  [候选扫描] 抓取全市场 Ticker...")
    try:
        tickers = spot.fetch_tickers()
    except Exception as e:
        print(f"  [WARN] Ticker 抓取失败: {e}")
        return []

    usdt_tickers = {
        sym: t for sym, t in tickers.items()
        if sym.endswith("/USDT") and t.get("quoteVolume", 0) > 500_000
        and t.get("last", 0) > 0
        and sym not in exclude_syms
        and "/USDT:USDT" not in sym
    }

    # 过滤：7d 跌幅 > 20%（近期腰斩）
    candidates = []
    for sym, t in usdt_tickers.items():
        pct7d = t.get("percentage", 0) or 0
        vol24 = t.get("quoteVolume", 0) or 0
        if pct7d < -15 and vol24 > 1_000_000:
            candidates.append((sym, pct7d, vol24))

    # 按成交量降序限制数量，减少 API 调用
    candidates.sort(key=lambda x: x[2], reverse=True)
    candidates = candidates[:40]

    print(f"  [候选扫描] 过滤后 {len(candidates)} 个候选，计算信号分...")

    scored = []
    for sym, pct7d, vol24 in candidates:
        try:
            ohlcv = spot.fetch_ohlcv(sym, "4h", limit=60)
            if len(ohlcv) < 40:
                continue
            closes  = [c[4] for c in ohlcv]
            highs   = [c[2] for c in ohlcv]
            lows    = [c[3] for c in ohlcv]
            volumes = [c[5] for c in ohlcv]
            sc = score_signal(len(closes) - 1, closes, highs, lows, volumes,
                              rave_pattern, final_weights)
            if sc >= 60:
                scored.append({
                    "symbol"  : sym,
                    "score"   : sc,
                    "price"   : round(closes[-1], 6),
                    "pct7d"   : round(pct7d, 1),
                    "vol24h_m": round(vol24 / 1e6, 2),
                })
        except Exception:
            continue

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_n]

# ══════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════
def main():
    # ── V10.8.3 单次守卫：若报告在 23H 内则退出，避免无效重跑 ──────
    import time as _t, sys as _sys
    _rpt = "deep_loop_report.json"
    if os.path.exists(_rpt):
        _age = _t.time() - os.path.getmtime(_rpt)
        if _age < 23 * 3600:
            print(f"  [V10.6] 报告新鲜（{_age/3600:.1f}H前生成），跳过本轮，安静退出。", flush=True)
            _sys.exit(0)

    now_bj = (datetime.now(timezone.utc) + BJT).strftime("%Y-%m-%d %H:%M")
    print(f"""
╔══════════════════════════════════════════════════════════╗
║  Sovereign Hunter V10.6 — Deep-Loop 自迭代收割引擎      ║
║  {now_bj} 北京时间                                  ║
║  周期: 1H/4H  |  RAVE基准: $0.244  |  3轮权重自修正     ║
╚══════════════════════════════════════════════════════════╝""")

    send_telegram(
        f"🚀 <b>[V10.6 Deep-Loop] 启动</b>\n"
        f"⏰ {now_bj} 北京时间\n"
        f"🔬 RAVE $0.244基准载入 | 72H 4H历史重演 | 3轮自修正\n"
        f"📊 扫描跌幅Top{TOP_N_LOSERS}，运行时间约 5-8 分钟..."
    )

    # ── A. 初始化交易所 ─────────────────────────────────────────
    print("\n[A] 初始化 Binance Spot + Futures...")
    exc_spot = ccxt.binance({
        "proxies": PROXIES,
        "options": {"defaultType": "spot"},
        "enableRateLimit": True,
    })
    exc_futures = ccxt.binance({
        "proxies": PROXIES,
        "options": {"defaultType": "future"},
        "enableRateLimit": True,
    })
    try:
        exc_spot.load_markets()
        print("  [OK] Spot 市场加载完成")
    except Exception as e:
        print(f"  [WARN] Spot 市场加载失败: {e}")

    # ── B. 载入基准特征向量 (RAVE + HYPE) ──────────────────────
    print("\n[B] 载入基准特征向量...")
    rave_pattern: list[float] = []
    hype_summary: str = "HYPE 数据不可用"

    for ref_sym in REF_SYMBOLS:
        try:
            ohlcv_ref = exc_spot.fetch_ohlcv(ref_sym, "4h", limit=42)
            closes_ref = [c[4] for c in ohlcv_ref]
            low_price  = min(closes_ref)
            high_price = max(closes_ref)
            gain_x     = high_price / low_price if low_price > 0 else 1

            if ref_sym.startswith("RAVE"):
                # 截取启动前 18 根 K 线作为模式
                bottom_idx = closes_ref.index(min(closes_ref))
                rave_pattern = closes_ref[max(0, bottom_idx - 3) : bottom_idx + 15]
                print(f"  RAVE 启动模式：低点=${min(closes_ref):.6f}  "
                      f"高点=${max(closes_ref):.6f}  最大涨幅={gain_x:.1f}x")
            else:
                print(f"  {ref_sym}：7d低={low_price:.4f}  高={high_price:.4f}  "
                      f"涨幅={gain_x:.1f}x")
                hype_summary = (f"HYPE 近期 {gain_x:.1f}x 行情，"
                                f"低={low_price:.4f} 高={high_price:.4f}")
        except Exception as e:
            print(f"  [WARN] {ref_sym} 加载失败: {e}")

    # ── C. 获取跌幅 Top20 ────────────────────────────────────────
    print(f"\n[C] 扫描跌幅 Top{TOP_N_LOSERS}...")
    try:
        tickers = exc_spot.fetch_tickers()
        usdt_t = {
            sym: t for sym, t in tickers.items()
            if sym.endswith("/USDT")
            and t.get("quoteVolume", 0) > 500_000
            and t.get("last", 0) > 0
            and "/USDT:USDT" not in sym
        }
        # 强制过滤僵尸币：日成交量 > MIN_VOL_USD，价格 > $0.00001
        active_t = {
            sym: t for sym, t in usdt_t.items()
            if t.get("quoteVolume", 0) >= MIN_VOL_USD
            and t.get("last", 0) > 0.00001
        }
        losers = sorted(
            active_t.items(),
            key=lambda x: x[1].get("percentage", 0) or 0,
        )[:TOP_N_LOSERS]
        losers_syms = [sym for sym, _ in losers]
        print(f"  跌幅 Top{TOP_N_LOSERS}：{[s.split('/')[0] for s in losers_syms]}")
    except Exception as e:
        print(f"  [WARN] Ticker 获取失败: {e}，使用默认列表")
        losers_syms = [
            "RAVE/USDT","ALT/USDT","NEIRO/USDT","MEW/USDT","MOODENG/USDT",
            "PNUT/USDT","GOAT/USDT","ACT/USDT","BOME/USDT","WIF/USDT",
            "POPCAT/USDT","BRETT/USDT","DOG/USDT","BABYDOGE/USDT","SHIB/USDT",
            "FLOKI/USDT","PEPE/USDT","NOT/USDT","HMSTR/USDT","DOGS/USDT",
        ]

    # ── D. 72H 4H 历史重演（Round 1：默认权重）─────────────────
    candles_needed = (LOOKBACK_H // 4) + 80  # 504H/4=126K线 + 80根指标预热

    weights = dict(DEFAULT_WEIGHTS)
    correction_log = []
    round_results  = {}

    global_ctx = (
        f"当前加密市场：山寨币普跌，RAVE 完成 6x 暴涨后回调，"
        f"{hype_summary}，宏观环境偏谨慎。"
    )

    for rnd in range(1, CORRECTION_ROUNDS + 1):
        print(f"\n{'━'*60}")
        print(f"[D-Round {rnd}/{CORRECTION_ROUNDS}] 权重：{json.dumps(weights)}")
        print(f"{'━'*60}")
        send_telegram(
            f"⚙️ <b>[Deep-Loop 第 {rnd} 轮]</b> 权重已{'初始化' if rnd==1 else '自修正'}\n"
            + "\n".join(f"  {k}: {v:.3f}" for k, v in weights.items())
        )

        results_this_round = []
        for sym in losers_syms:
            try:
                ohlcv = exc_spot.fetch_ohlcv(sym, "4h", limit=candles_needed)
                if len(ohlcv) < 40:
                    print(f"  [{sym}] 数据不足，跳过")
                    continue
                res = backtest_symbol(sym, ohlcv, rave_pattern, weights)
                results_this_round.append(res)
                star = "✅" if res["hit_rate_pct"] >= 60 else (
                       "⚠️" if res["hit_rate_pct"] >= 40 else "❌")
                print(f"  {star} {sym:16s} | 信号={res['total_signals']:2d} "
                      f"命中率={res['hit_rate_pct']:5.1f}%  "
                      f"均收益={res['avg_gain_pct']:+.1f}%  "
                      f"最大涨={res['max_gain_pct']:+.1f}%  "
                      f"均回撤={res['avg_drawdown']:.1f}%")
            except Exception as e:
                print(f"  [WARN] {sym} 回测失败: {e}")
                continue

        round_results[rnd] = results_this_round

        # 汇总本轮统计
        hit_rates = [r["hit_rate_pct"] for r in results_this_round if r["total_signals"] > 0]
        avg_hr    = round(statistics.mean(hit_rates), 1) if hit_rates else 0.0
        print(f"\n  → 本轮综合命中率：{avg_hr}%  (共 {len(results_this_round)} 币种)")

        if rnd < CORRECTION_ROUNDS:
            # ── Gemini 死因诊断 + 权重修正 ──────────────────────
            print(f"\n  [AI] 第 {rnd} 轮 Gemini 死因诊断...")
            diag_result = gemini_death_diagnosis(rnd, results_this_round, weights, global_ctx)
            old_w = dict(weights)
            weights = diag_result["weights"]

            correction_log.append({
                "round"    : rnd,
                "diagnosis": diag_result["diagnosis"],
                "comment"  : diag_result.get("comment", ""),
                "old_w"    : old_w,
                "new_w"    : dict(weights),
                "avg_hr"   : avg_hr,
            })

            print(f"  诊断：{diag_result['diagnosis']}")
            print(f"  修正：{json.dumps(weights)}")
            send_telegram(
                f"🔬 <b>[第{rnd}轮死因诊断]</b>\n"
                f"📌 {diag_result['diagnosis']}\n"
                f"📊 本轮综合命中率：{avg_hr}%\n"
                f"💡 {diag_result.get('comment','')}\n"
                f"🔧 新权重：ema={weights.get('ema_cross',0):.2f} "
                f"macd={weights.get('macd_bull',0):.2f} "
                f"rsi={weights.get('rsi_bounce',0):.2f} "
                f"vol={weights.get('vol_spike',0):.2f} "
                f"rave={weights.get('rave_corr',0):.2f}"
            )
        else:
            correction_log.append({
                "round"    : rnd,
                "diagnosis": "最终轮 — 无需再修正",
                "avg_hr"   : avg_hr,
                "new_w"    : dict(weights),
            })

    # ── E. OK-模式确认 ──────────────────────────────────────────
    print(f"\n[E] 生成 OK-模式确认报告...")
    final_results = round_results[CORRECTION_ROUNDS]
    ok_coins = [r for r in final_results if r["hit_rate_pct"] >= 60 and r["total_signals"] >= 2]
    ok_coins.sort(key=lambda x: (x["hit_rate_pct"], x["avg_gain_pct"]), reverse=True)

    hr_final  = [r["hit_rate_pct"] for r in final_results if r["total_signals"] > 0]
    avg_final = round(statistics.mean(hr_final), 1) if hr_final else 0.0

    # ── F. 妖币候选扫描 ─────────────────────────────────────────
    print(f"\n[F] 扫描本月妖币候选...")
    exclude_set = set(losers_syms)
    moonshots = scan_moonshot_candidates(exc_spot, weights, rave_pattern, exclude_set)
    print(f"  妖币预选 Top{MAX_CANDIDATES}：{[m['symbol'] for m in moonshots]}")

    # ── G. 构建 Telegram 最终报告 ──────────────────────────────
    print(f"\n[G] 推送最终报告...")
    now_bj2 = (datetime.now(timezone.utc) + BJT).strftime("%Y-%m-%d %H:%M")

    # 修正演化摘要
    evol_lines = []
    for log in correction_log:
        if log["round"] < CORRECTION_ROUNDS:
            evol_lines.append(
                f"  第{log['round']}轮 → 命中率 {log['avg_hr']}%\n"
                f"  诊断：{log['diagnosis'][:60]}"
            )
        else:
            evol_lines.append(f"  第{log['round']}轮(终) → 命中率 {log['avg_hr']}%  ✅ 收敛")

    # OK 币种列表
    ok_lines = []
    for r in ok_coins[:8]:
        ok_lines.append(
            f"  ✅ {r['symbol'].split('/')[0]:10s} "
            f"命中率={r['hit_rate_pct']:.0f}%  "
            f"均收={r['avg_gain_pct']:+.1f}%  "
            f"均回撤={r['avg_drawdown']:.1f}%"
        )

    # 妖币预选
    moon_lines = []
    for i, m in enumerate(moonshots, 1):
        moon_lines.append(
            f"  {i}. {m['symbol'].split('/')[0]:10s} "
            f"信号={m['score']:.0f}分  "
            f"7d={m['pct7d']:+.1f}%  "
            f"量={m['vol24h_m']:.1f}M  "
            f"现价=${m['price']}"
        )

    # 最终权重
    fw = correction_log[-1]["new_w"]
    weight_line = (
        f"ema={fw.get('ema_cross',0):.3f}  "
        f"macd={fw.get('macd_bull',0):.3f}  "
        f"rsi={fw.get('rsi_bounce',0):.3f}  "
        f"vol={fw.get('vol_spike',0):.3f}  "
        f"rave={fw.get('rave_corr',0):.3f}"
    )

    report_parts = [
        f"🏆 <b>[V10.6 Deep-Loop] OK模式确认报告</b>",
        f"⏰ {now_bj2} 北京时间",
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"",
        f"📊 <b>自修正演化（3轮）</b>",
        "\n".join(evol_lines),
        f"",
        f"🔧 <b>最终权重向量</b>",
        f"  {weight_line}",
        f"",
        f"✅ <b>OK模式命中率（最终轮）：{avg_final}%</b>",
        f"  回测周期 = 72H 4H信号 | 基准 RAVE $0.244",
        f"",
        f"🏅 <b>OK币种（最终轮命中率≥60%）</b>",
    ] + (ok_lines or ["  暂无高命中率币种"]) + [
        f"",
        f"🔥 <b>本月妖币预选 Top{MAX_CANDIDATES}</b>",
    ] + (moon_lines or ["  暂无候选"]) + [
        f"",
        f"⚠️ 策略仅供参考，严格止损，控制仓位 ≤15%",
    ]

    full_report = "\n".join(report_parts)
    print(full_report)

    # Telegram 分段推送（避免超长）
    if len(full_report) > 4000:
        mid = len(full_report) // 2
        split_at = full_report.rfind("\n", 0, mid)
        send_telegram(full_report[:split_at])
        time.sleep(1)
        send_telegram(full_report[split_at:])
    else:
        send_telegram(full_report)

    # ── H. 保存报告 JSON ──────────────────────────────────────
    report_data = {
        "timestamp_bj": now_bj2,
        "correction_log": correction_log,
        "final_weights" : fw,
        "final_avg_hit_rate": avg_final,
        "ok_coins"      : ok_coins,
        "moonshots"     : moonshots,
    }
    with open("deep_loop_report.json", "w") as f:
        json.dump(report_data, f, indent=2, ensure_ascii=False)

    print(f"\n  ✅ Deep-Loop V10.6 完成！报告已保存至 deep_loop_report.json")
    print(f"  最终综合命中率：{avg_final}%  OK币种：{len(ok_coins)}个  妖币候选：{len(moonshots)}个")

if __name__ == "__main__":
    main()
