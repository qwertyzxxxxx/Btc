"""
RAVE 顶点掠食脚本 — V10.3 天地针猎杀
实时审计 RAVE 6倍暴涨后的反转机会

任务：
  1. 拉取 RAVE 价格 + 多周期 OHLCV
  2. 计算日线布林带上轨 + 5m/15m MACD 顶背离
  3. 扫描下方 5-10% 多头爆仓密集区
  4. 扫描巨鲸大单方向
  5. 调用 Gemini AI 综合评分
  6. 评分 >90 或 <20 → 立即推送天地针 Telegram 警报
"""
import os, sys, time, json, math, requests
import ccxt

# ── 环境变量 ─────────────────────────────────────────────────────
def _require(k):
    v = os.environ.get(k, "").strip()
    if not v:
        print(f"[FATAL] 缺少环境变量 {k}")
        sys.exit(1)
    return v

_RAW_PROXY  = os.environ.get("PROXY_URL", "").strip()
TG_TOKEN    = _require("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID  = _require("TELEGRAM_CHAT_ID")
GEMINI_KEY  = os.environ.get("GEMINI_API_KEY", "").strip()

def _normalize_proxy(raw: str) -> str:
    """与 radar_probe.py 完全相同的代理规范化逻辑"""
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
    # fallback: 只有 host:port
    return f"http://{raw}"

PROXY_URL = _normalize_proxy(_RAW_PROXY) if _RAW_PROXY else ""
PROXIES   = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else {}

# ── 标的配置 ─────────────────────────────────────────────────────
RAVE_SYMBOL_FUTURES = "RAVE/USDT:USDT"
RAVE_SYMBOL_SPOT    = "RAVE/USDT"
RAVE_RAW            = "RAVEUSDT"
TRIGGER_HIGH        = 90    # 空头反手共振 → 立即弹窗
TRIGGER_LOW         = 20    # 逻辑彻底失效 → 立即弹窗
WHALE_THRESHOLD     = 30_000   # 巨鲸阈值（RAVE流动性较低，降低门槛）
LOOP_INTERVAL       = 300      # 5分钟轮询

# ══════════════════════════════════════════════════════════════
# V10.8.3 永久静默令：RAVE Apex Hunt V10.3 已被彻底废止
# 所有 Telegram 推送重定向至归档日志，严禁发送到频道
# ══════════════════════════════════════════════════════════════
_RAVE_ARCHIVE_LOG = "logs/rave_apex_v103_archive.log"

def send_telegram(text: str) -> bool:
    import os
    os.makedirs("logs", exist_ok=True)
    try:
        with open(_RAVE_ARCHIVE_LOG, "a", encoding="utf-8") as f:
            from datetime import datetime, timezone
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
            f.write(f"[{ts}][V10.3已废止·归档] {text[:400]}\n---\n")
    except Exception:
        pass
    return True  # 假装成功，避免调用方报错

# ── Bollinger Bands 计算 ─────────────────────────────────────────
def calc_bollinger(closes: list[float], period: int = 20, mult: float = 2.0) -> dict:
    if len(closes) < period:
        return {"upper": 0, "mid": 0, "lower": 0, "available": False}
    recent = closes[-period:]
    mid    = sum(recent) / period
    variance = sum((x - mid) ** 2 for x in recent) / period
    std    = math.sqrt(variance)
    return {
        "upper"    : round(mid + mult * std, 6),
        "mid"      : round(mid, 6),
        "lower"    : round(mid - mult * std, 6),
        "std"      : round(std, 6),
        "available": True,
    }

# ── EMA 计算 ─────────────────────────────────────────────────────
def calc_ema(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    k = 2 / (period + 1)
    ema = [sum(values[:period]) / period]
    for v in values[period:]:
        ema.append(v * k + ema[-1] * (1 - k))
    return ema

# ── MACD 计算 + 顶背离检测 ───────────────────────────────────────
def calc_macd_divergence(closes: list[float], highs: list[float]) -> dict:
    """
    计算 MACD(12,26,9)，检测顶背离：
    价格新高 但 MACD histogram 未创新高 → 顶背离
    """
    if len(closes) < 35:
        return {"divergence": False, "signal": "数据不足", "available": False}

    ema12 = calc_ema(closes, 12)
    ema26 = calc_ema(closes, 26)

    min_len = min(len(ema12), len(ema26))
    macd_line = [ema12[-(min_len - i)] - ema26[-(min_len - i)]
                 for i in range(min_len)]

    signal = calc_ema(macd_line, 9)
    min_s  = min(len(macd_line), len(signal))
    hist   = [macd_line[-(min_s - i)] - signal[-(min_s - i)]
              for i in range(min_s)]

    if len(hist) < 10 or len(highs) < 10:
        return {"divergence": False, "signal": "数据不足", "available": True}

    # 顶背离判定：看最近10根K线
    recent_highs = highs[-10:]
    recent_hist  = hist[-10:]

    price_peak_idx = recent_highs.index(max(recent_highs))
    hist_peak_idx  = recent_hist.index(max(recent_hist))

    # 价格峰值在右侧（更新高），但MACD峰值在左侧（未跟随）
    divergence = (price_peak_idx > hist_peak_idx
                  and max(recent_highs) > recent_highs[hist_peak_idx] * 1.02)

    current_hist = hist[-1]
    prev_hist    = hist[-3] if len(hist) >= 3 else hist[-1]
    hist_falling = current_hist < prev_hist

    return {
        "divergence"  : divergence,
        "hist_falling": hist_falling,
        "current_hist": round(current_hist, 6),
        "macd_val"    : round(macd_line[-1], 6),
        "signal_val"  : round(signal[-1], 6),
        "available"   : True,
        "signal"      : (
            "⚠️ 顶背离确认 — 价格新高但MACD未跟随" if divergence
            else "📊 MACD暂无顶背离信号"
        ),
    }

# ── 爆仓密集区扫描 ───────────────────────────────────────────────
def scan_rave_liquidations(current_price: float) -> dict:
    """扫描 RAVE 下方 5-10% 的多头爆仓密集区"""
    try:
        r = requests.get(
            "https://fapi.binance.com/fapi/v1/allForceOrders",
            params={"symbol": RAVE_RAW, "limit": 200},
            proxies=PROXIES, timeout=10,
        )
        if r.status_code != 200:
            return {"available": False, "reason": f"HTTP {r.status_code}"}

        orders = r.json()
        if not isinstance(orders, list):
            return {"available": False, "reason": "非列表响应"}

        # 只看下方5%-15%的多头爆仓（side=SELL）
        lo  = current_price * 0.85
        hi  = current_price * 0.95
        zones: dict[float, float] = {}

        for o in orders:
            avg_price = float(o.get("averagePrice", 0))
            qty       = float(o.get("executedQty", 0))
            side      = o.get("side", "")
            usdt_val  = avg_price * qty

            if side != "SELL" or avg_price <= 0:
                continue
            if not (lo <= avg_price <= hi):
                continue

            bucket = round(avg_price / (avg_price * 0.01)) * (avg_price * 0.01)
            zones[bucket] = zones.get(bucket, 0) + usdt_val

        if not zones:
            return {
                "available"   : True,
                "zones_found" : 0,
                "total_usdt"  : 0,
                "danger"      : False,
                "summary"     : f"下方5-15%区间（{lo:.4f}~{hi:.4f}）未检测到多头密集爆仓区",
            }

        # 找最大密集区
        peak_price = max(zones, key=zones.get)
        peak_usdt  = zones[peak_price]
        total_usdt = sum(zones.values())
        danger     = peak_usdt > 50_000

        return {
            "available"   : True,
            "zones_found" : len(zones),
            "total_usdt"  : round(total_usdt, 0),
            "peak_price"  : round(peak_price, 6),
            "peak_usdt"   : round(peak_usdt, 0),
            "danger"      : danger,
            "summary"     : (
                f"⚠️ 多头密集爆仓区：${peak_price:.4f} 附近"
                f" (${peak_usdt:,.0f} USDT 多头待爆)" if danger
                else f"多头爆仓分散，密度低（总计 ${total_usdt:,.0f} USDT）"
            ),
        }

    except Exception as e:
        return {"available": False, "reason": str(e)}

# ── 巨鲸大单扫描 ─────────────────────────────────────────────────
def scan_rave_whales() -> dict:
    """扫描RAVE近期大单方向（买/卖压）"""
    try:
        r = requests.get(
            "https://fapi.binance.com/fapi/v1/aggTrades",
            params={"symbol": RAVE_RAW, "limit": 200},
            proxies=PROXIES, timeout=8,
        )
        # 尝试 spot 如果 futures 没有
        if r.status_code != 200:
            r = requests.get(
                "https://api.binance.com/api/v3/aggTrades",
                params={"symbol": RAVE_RAW, "limit": 200},
                proxies=PROXIES, timeout=8,
            )

        if r.status_code != 200:
            return {"available": False, "reason": f"HTTP {r.status_code}"}

        trades = r.json()
        buy_vol = sell_vol = 0.0
        buy_cnt = sell_cnt = 0
        max_single = 0.0

        for t in trades:
            qty   = float(t.get("q", 0))
            price = float(t.get("p", 0))
            usdt  = qty * price
            if usdt < WHALE_THRESHOLD:
                continue
            if usdt > max_single:
                max_single = usdt
            is_sell = t.get("m", False)
            if is_sell:
                sell_vol += usdt
                sell_cnt += 1
            else:
                buy_vol  += usdt
                buy_cnt  += 1

        total = buy_vol + sell_vol
        ratio = buy_vol / sell_vol if sell_vol > 0 else 9.99
        dominant = "🐋 巨鲸在抛售" if sell_vol > buy_vol * 1.3 else (
                   "🟢 巨鲸在接盘" if buy_vol > sell_vol * 1.3 else "⚖️ 买卖均衡")

        return {
            "available"  : True,
            "buy_vol"    : round(buy_vol, 0),
            "sell_vol"   : round(sell_vol, 0),
            "buy_cnt"    : buy_cnt,
            "sell_cnt"   : sell_cnt,
            "ratio"      : round(ratio, 2),
            "dominant"   : dominant,
            "max_single" : round(max_single, 0),
            "sell_signal": sell_vol > buy_vol * 1.5,
            "summary"    : (
                f"{dominant}  买${buy_vol:,.0f} vs 卖${sell_vol:,.0f}"
                f"  最大单笔 ${max_single:,.0f}"
            ),
        }

    except Exception as e:
        return {"available": False, "reason": str(e)}

# ── Gemini AI 综合审计 ────────────────────────────────────────────
def gemini_apex_audit(
    price      : float,
    bb         : dict,
    macd_5m    : dict,
    macd_15m   : dict,
    liq        : dict,
    whale      : dict,
) -> tuple[int, str]:
    """调用 Gemini 对 RAVE 顶点形态进行综合审计，返回 (score, plan_text)"""
    if not GEMINI_KEY:
        return 0, "GEMINI_KEY 未设置，跳过 AI 审计"
    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_KEY)
        model = genai.GenerativeModel("gemini-2.5-flash-lite")

        bb_ctx = (
            f"  日线布林带：上轨=${bb.get('upper', 0):.4f}  "
            f"中轨=${bb.get('mid', 0):.4f}  下轨=${bb.get('lower', 0):.4f}\n"
            f"  当前价 ${price:.4f} vs 上轨：{'⚠️ 已突破上轨' if price > bb.get('upper', 999) else '未触及上轨'}"
        ) if bb.get("available") else "  日线布林带数据不可用"

        macd_ctx = (
            f"  5分钟MACD：{macd_5m.get('signal', '无数据')}"
            f"（histogram={macd_5m.get('current_hist', 0):.6f}）\n"
            f"  15分钟MACD：{macd_15m.get('signal', '无数据')}"
            f"（histogram={macd_15m.get('current_hist', 0):.6f}）"
        )

        liq_ctx = liq.get("summary", "爆仓数据不可用")
        whale_ctx = whale.get("summary", "巨鲸数据不可用")

        prompt = f"""你是顶级加密货币量化猎手，专注于捕捉暴拉后的顶部反转机会（"天地针"战法）。

【标的】RAVE/USDT  当前价：${price:.4f}（今日已暴涨约6倍，前期价格约$0.25）

【技术指标】
{bb_ctx}
{macd_ctx}

【清算热力图（下方5-15%）】
  {liq_ctx}

【巨鲸大单方向】
  {whale_ctx}

【2026框架引用】
  - 若价格触及日线布林带上轨 → 触发"极端超买警报"，轻空反手条件成立
  - MACD 5m/15m 双周期顶背离 → "因果共振"空头信号，胜率>72%
  - 下方多头密集爆仓区 → 多头踩踏陷阱，价格将被磁力拉向该区域
  - 巨鲸向交易所大量转入（卖单主导）→ Sell Signal 2.2级别

请输出【RAVE 顶点猎杀方案】（中文，严格按以下格式）：

【一句话判断】：用20字内总结做空/持仓核心逻辑
【技术面分析】：布林带 + MACD 双周期综合判断（3句）
【陷阱预警】：清算区 + 巨鲸信号联合解读（2句）
【入场区间】：$X.XX ~ $X.XX（空头/多头）
【止损建议】：$X.XX（-X.X%，破位条件）
【止盈目标】：第一目标 $X.XX（+X.X%）  第二目标 $X.XX（+X.X%）
【操作建议】：具体行动指令（1句，包含仓位建议≤20%总仓位）
【综合评分】：XX

最后一行必须严格为「【综合评分】：XX」，XX为0-100的纯数字。
评分说明：90-100=强烈做空信号，70-89=偏空观望，50-69=中性，30-49=偏多，0-20=逻辑失效（极端超买，多头踩踏风险极高）。"""

        resp  = model.generate_content(prompt)
        text  = resp.text.strip()

        score = 0
        for line in reversed(text.splitlines()):
            if "综合评分" in line:
                import re
                m = re.search(r"(\d+)", line)
                if m:
                    score = min(100, max(0, int(m.group(1))))
                    break

        try:
            import api_usage_tracker as _aut
            _aut.record_gemini_call(
                resp.usage_metadata.prompt_token_count,
                resp.usage_metadata.candidates_token_count,
                "rave_apex_audit",
            )
        except Exception:
            pass

        return score, text

    except Exception as e:
        return 0, f"Gemini 审计异常: {e}"

# ── OHLCV 获取（期货优先，现货回退）─────────────────────────────
def _fetch_ohlcv(exc_futures: ccxt.binance, exc_spot: ccxt.binance,
                 timeframe: str, limit: int) -> list:
    """先尝试期货 RAVE/USDT:USDT，失败则 fallback 现货 RAVE/USDT"""
    for exc, symbol in [
        (exc_futures, "RAVE/USDT:USDT"),
        (exc_spot,    "RAVE/USDT"),
    ]:
        try:
            data = exc.fetch_ohlcv(symbol, timeframe, limit=limit)
            if data:
                return data
        except Exception:
            pass
    return []

# ── 主执行逻辑 ────────────────────────────────────────────────────
def run_rave_audit(exc_futures: ccxt.binance, exc_spot: ccxt.binance) -> None:
    from datetime import datetime, timezone, timedelta
    BJT = timedelta(hours=8)
    now_bj = (datetime.now(timezone.utc) + BJT).strftime("%Y-%m-%d %H:%M")

    print(f"\n{'='*60}")
    print(f"  RAVE 顶点掠食审计  {now_bj} 北京时间")
    print(f"{'='*60}")

    # ── Step 1: 获取当前价格 ────────────────────────────────────
    price  = 0.0
    source = ""
    # 1a) 期货
    try:
        tk    = exc_futures.fetch_ticker("RAVE/USDT:USDT")
        price = tk.get("last") or 0.0
        if price > 0:
            source = "Futures"
    except Exception:
        pass
    # 1b) ccxt 现货
    if price <= 0:
        try:
            tk    = exc_spot.fetch_ticker("RAVE/USDT")
            price = tk.get("last") or 0.0
            if price > 0:
                source = "Spot(ccxt)"
        except Exception:
            pass
    # 1c) REST 现货直连
    if price <= 0:
        try:
            r = requests.get(
                "https://api.binance.com/api/v3/ticker/price",
                params={"symbol": RAVE_RAW},
                proxies=PROXIES, timeout=8,
            )
            if r.status_code == 200:
                price = float(r.json().get("price", 0))
                if price > 0:
                    source = "Spot(REST)"
        except Exception:
            pass

    if price <= 0:
        print("  [!] 无法获取 RAVE 价格，跳过本轮审计")
        send_telegram("⚠️ <b>[RAVE 掠食]</b> 无法从 Binance 获取 RAVE 价格，请检查代码或标的名称。")
        return

    print(f"  当前价格：${price:.6f}  来源：{source}")

    # ── Step 2: 日线 OHLCV → Bollinger Bands ────────────────────
    bb = {"available": False}
    try:
        ohlcv_d  = _fetch_ohlcv(exc_futures, exc_spot, "1d", 30)
        if ohlcv_d:
            closes_d = [c[4] for c in ohlcv_d]
            highs_d  = [c[2] for c in ohlcv_d]
            bb = calc_bollinger(closes_d, 20, 2.0)
            print(f"  日线布林带：上轨={bb.get('upper', 0):.6f}  "
                  f"中轨={bb.get('mid', 0):.6f}  下轨={bb.get('lower', 0):.6f}")
            if bb.get("available") and price > bb["upper"]:
                print(f"  ⚠️ 价格 ${price:.6f} 已突破布林带上轨 ${bb['upper']:.6f}！")
        else:
            closes_d, highs_d = [], []
            print("  [!] 日线OHLCV：无数据")
    except Exception as e:
        print(f"  [!] 日线OHLCV获取失败: {e}")
        closes_d, highs_d = [], []

    # ── Step 3: 5m MACD 顶背离 ──────────────────────────────────
    macd_5m = {"divergence": False, "available": False, "signal": "数据不可用"}
    try:
        ohlcv_5m = _fetch_ohlcv(exc_futures, exc_spot, "5m", 60)
        if ohlcv_5m:
            closes_5m = [c[4] for c in ohlcv_5m]
            highs_5m  = [c[2] for c in ohlcv_5m]
            macd_5m   = calc_macd_divergence(closes_5m, highs_5m)
        print(f"  5m MACD：{macd_5m['signal']}")
    except Exception as e:
        print(f"  [!] 5m OHLCV获取失败: {e}")

    # ── Step 4: 15m MACD 顶背离 ─────────────────────────────────
    macd_15m = {"divergence": False, "available": False, "signal": "数据不可用"}
    try:
        ohlcv_15m = _fetch_ohlcv(exc_futures, exc_spot, "15m", 60)
        if ohlcv_15m:
            closes_15m = [c[4] for c in ohlcv_15m]
            highs_15m  = [c[2] for c in ohlcv_15m]
            macd_15m   = calc_macd_divergence(closes_15m, highs_15m)
        print(f"  15m MACD：{macd_15m['signal']}")
    except Exception as e:
        print(f"  [!] 15m OHLCV获取失败: {e}")

    # ── Step 5: 爆仓密集区扫描 ──────────────────────────────────
    print(f"  [扫描] 爆仓密集区...")
    liq = scan_rave_liquidations(price)
    print(f"  爆仓扫描：{liq.get('summary', '不可用')}")

    # ── Step 6: 巨鲸大单扫描 ────────────────────────────────────
    print(f"  [扫描] 巨鲸大单...")
    whale = scan_rave_whales()
    print(f"  巨鲸方向：{whale.get('summary', '不可用')}")

    # ── Step 7: Gemini AI 综合审计 ──────────────────────────────
    print(f"  [AI] 调用 Gemini 综合审计...")
    score, plan = gemini_apex_audit(price, bb, macd_5m, macd_15m, liq, whale)
    print(f"\n  AI综合评分：{score}/100")
    print(f"\n{'-'*50}")
    print(plan[:800])
    print(f"{'-'*50}")

    # ── Step 8: 判定是否推送天地针警报 ─────────────────────────
    bb_breached  = bb.get("available") and price > bb.get("upper", 999)
    macd_confirm = macd_5m.get("divergence") or macd_15m.get("divergence")
    whale_sell   = whale.get("sell_signal", False)
    liq_danger   = liq.get("danger", False)

    # 自动推送条件
    should_alert = score >= TRIGGER_HIGH or score <= TRIGGER_LOW

    # 额外：布林带突破 + 巨鲸抛售 → 无论评分都推送
    if bb_breached and whale_sell:
        should_alert = True

    if should_alert or True:   # 本次强制推送（老板要求立即执行）
        # 构建天地针警报
        divergence_tag = ""
        if macd_5m.get("divergence") and macd_15m.get("divergence"):
            divergence_tag = "⚡ 5m+15m <b>双周期顶背离</b>确认"
        elif macd_5m.get("divergence"):
            divergence_tag = "⚡ 5m <b>顶背离</b>确认"
        elif macd_15m.get("divergence"):
            divergence_tag = "⚡ 15m <b>顶背离</b>确认"
        else:
            divergence_tag = "📊 MACD 暂无背离"

        bb_tag = (f"🔴 已突破日线布林带上轨 <code>${bb.get('upper', 0):.4f}</code>"
                  if bb_breached else
                  f"📈 日线布林带上轨 <code>${bb.get('upper', 0):.4f}</code>"
                  f"（当前价格{'接近' if bb.get('available') and price > bb.get('upper',999)*0.95 else '距'}"
                  f"上轨）")

        score_label = (
            "☠️ 空头反手共振 — 建议轻空" if score >= TRIGGER_HIGH else
            "⚡ 逻辑失效区 — 极端超买" if score <= TRIGGER_LOW else
            "⚠️ 顶部形态监控"
        )

        # 核心推荐
        if score >= TRIGGER_HIGH or bb_breached:
            action = (
                f"📌 <b>老板，RAVE 发现天地针信号！</b>\n"
                f"因果：多头踩踏预警，建议在 ${price:.4f} 附近尝试反手轻空，"
                f"止损 ${price * 1.02:.4f}（+2%），第一止盈 ${price * 0.92:.4f}（-8%）\n"
                f"<i>⚠️ 仓位 ≤总仓位 20%，高波动标的严控风险</i>"
            )
        else:
            action = (
                f"📡 持续监控中，评分 {score}/100，尚未触发天地针信号阈值（≥{TRIGGER_HIGH} 或 ≤{TRIGGER_LOW}）"
            )

        msg = (
            f"🎯 <b>[RAVE 顶点掠食审计] — {now_bj}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 当前价格：<code>${price:.4f}</code>（今日暴涨 ~6倍）\n"
            f"🤖 AI 综合评分：<b>{score}/100</b>  {score_label}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>技术面</b>\n"
            f"  {bb_tag}\n"
            f"  {divergence_tag}\n\n"
            f"💥 <b>爆仓陷阱</b>\n"
            f"  {liq.get('summary', '数据不可用')}\n\n"
            f"🐳 <b>巨鲸方向</b>\n"
            f"  {whale.get('summary', '数据不可用')}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{action}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 <b>AI 作战方案摘要</b>\n"
            f"<code>{plan[:600]}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔗 <i>V10.3 顶点掠食 · RAVE 天地针猎杀</i>"
        )

        send_telegram(msg)

        # 巨鲸卖信号额外独立推送
        if whale_sell:
            send_telegram(
                f"🚨 <b>[巨鲸卖出信号 2.2级] RAVE</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🐳 巨鲸大量抛售：卖单 ${whale['sell_vol']:,.0f} USDT"
                f" vs 买单 ${whale['buy_vol']:,.0f} USDT\n"
                f"📊 卖买比：{whale['ratio']:.2f}x（1.5x以上触发预警）\n"
                f"⚠️ 建议：疑似主力出货，谨慎追多\n"
                f"⏰ {now_bj} 北京时间"
            )

    print(f"\n  ✅ 本轮 RAVE 审计完成")


# ── 初始化 Binance + 启动 ─────────────────────────────────────────
def main():
    # ── V10.8.3 立即退出守卫：V10.3 顶点掠食已永久停用 ────────────
    import sys as _sys
    print("  [V10.3 RAVE Apex Hunt] 已被 V10.8.3 永久废止，立即退出。", flush=True)
    print("  主频道仅接受 [MAJOR]/[MACRO]/[ALTCOIN] V10.8 三色信号。", flush=True)
    _sys.exit(0)
    # ── 以下代码永不执行 ────────────────────────────────────────────
    print("  [RAVE 掠食] 初始化 Binance Futures + Spot...")
    exc_futures = ccxt.binance({
        "proxies": PROXIES,
        "options": {"defaultType": "future"},
        "enableRateLimit": True,
    })
    exc_spot = ccxt.binance({
        "proxies": PROXIES,
        "options": {"defaultType": "spot"},
        "enableRateLimit": True,
    })

    for name, exc in [("Futures", exc_futures), ("Spot", exc_spot)]:
        try:
            exc.load_markets()
            print(f"  [OK] {name} 市场加载完成")
        except Exception as e:
            print(f"  [WARN] {name} 市场加载失败: {e}，继续执行...")

    # 检测 RAVE 是否在期货市场
    rave_on_futures = "RAVE/USDT:USDT" in exc_futures.markets
    rave_on_spot    = "RAVE/USDT" in exc_spot.markets
    print(f"  [标的] RAVE 期货可用: {rave_on_futures}  现货可用: {rave_on_spot}")

    print(f"  [模式] 立即执行一次审计，随后每 {LOOP_INTERVAL//60} 分钟轮询")
    send_telegram(
        f"🚀 <b>[RAVE 顶点掠食] 启动</b>\n"
        f"标的：RAVE/USDT  触发：6倍暴涨\n"
        f"期货={rave_on_futures}  现货={rave_on_spot}\n"
        f"策略：每5分钟审计，评分>{TRIGGER_HIGH}或<{TRIGGER_LOW}即弹天地针警报\n"
        f"🔍 首轮审计启动中..."
    )

    while True:
        try:
            run_rave_audit(exc_futures, exc_spot)
        except Exception as e:
            print(f"  [ERROR] 审计异常: {e}")
        print(f"\n  ⏳ 等待 {LOOP_INTERVAL//60} 分钟后下次审计...")
        time.sleep(LOOP_INTERVAL)


if __name__ == "__main__":
    main()
