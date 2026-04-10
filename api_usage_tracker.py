"""
API 财务审计模块 — V10.1
实时追踪 Gemini Token 消耗、Binance 请求次数、代理流量。
提供每日对账单与熔断机制。
"""
import json
import os
from datetime import datetime, timezone, timedelta

# ── 定价常量 (gemini-2.5-flash-lite, 2026 定价) ────────────────
GEMINI_INPUT_PRICE_PER_TOK  = 0.10  / 1_000_000   # $0.10 / 1M input tokens
GEMINI_OUTPUT_PRICE_PER_TOK = 0.40  / 1_000_000   # $0.40 / 1M output tokens

# ── 熔断阈值（可通过环境变量覆盖）────────────────────────────────
GEMINI_DAILY_LIMIT_USD = float(os.environ.get("GEMINI_DAILY_LIMIT_USD", "5.0"))

# ── 代理流量估算（KB per 请求类型）────────────────────────────────
PROXY_KB_SMALL     = 2     # 小型 API（ticker 单个）
PROXY_KB_OHLCV     = 8     # OHLCV K 线数据
PROXY_KB_TICKERS   = 80    # 全市场 ticker（fetch_tickers）
PROXY_KB_AGG       = 15    # AggTrade 大单扫描
PROXY_KB_LIQ       = 12    # 清算热力图
PROXY_KB_NEWS      = 20    # 新闻抓取（CryptoPanic）
PROXY_KB_GEMINI    = 5     # Gemini API 请求/响应头

# ── 持久化文件路径 ───────────────────────────────────────────────
_USAGE_FILE = "api_usage_log.json"

# ── 北京时间偏移 ─────────────────────────────────────────────────
_BJT = timedelta(hours=8)


# ════════════════════════════════════════════════════════════════
# 底层 IO
# ════════════════════════════════════════════════════════════════
def _today_key() -> str:
    """当前北京时间日期字符串 YYYY-MM-DD。"""
    return (datetime.now(timezone.utc) + _BJT).strftime("%Y-%m-%d")


def _load() -> dict:
    try:
        with open(_USAGE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def _save(data: dict) -> None:
    try:
        with open(_USAGE_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"  [WARN] api_usage_tracker 保存失败: {e}")


def _today_record() -> dict:
    """获取今日的使用记录（如不存在则初始化）。"""
    data = _load()
    key  = _today_key()
    if key not in data:
        data[key] = {
            "gemini_input_tokens" : 0,
            "gemini_output_tokens": 0,
            "gemini_calls"        : 0,
            "gemini_cost_usd"     : 0.0,
            "binance_market_calls": 0,
            "binance_trade_calls" : 0,
            "proxy_kb"            : 0.0,
            "circuit_tripped"     : False,
            "circuit_tripped_at"  : "",
        }
    return data, key


# ════════════════════════════════════════════════════════════════
# 公开接口 — 记录函数
# ════════════════════════════════════════════════════════════════
def record_gemini_call(
    input_tokens : int,
    output_tokens: int,
    fn_name      : str = "",
) -> float:
    """
    记录一次 Gemini API 调用及其 token 消耗。
    返回本次调用的美元成本。
    """
    cost = (input_tokens  * GEMINI_INPUT_PRICE_PER_TOK
          + output_tokens * GEMINI_OUTPUT_PRICE_PER_TOK)

    data, key = _today_record()
    rec = data[key]
    rec["gemini_input_tokens"]  += input_tokens
    rec["gemini_output_tokens"] += output_tokens
    rec["gemini_calls"]         += 1
    rec["gemini_cost_usd"]       = round(rec["gemini_cost_usd"] + cost, 6)
    rec["proxy_kb"]             += PROXY_KB_GEMINI   # 请求/响应头流量
    _save(data)

    tag = f" [{fn_name}]" if fn_name else ""
    print(f"  [💰 API审计]{tag} Gemini +{input_tokens}in/{output_tokens}out tokens "
          f"≈ ${cost:.4f}  今日累计 ${rec['gemini_cost_usd']:.4f}")
    return cost


def record_binance_calls(count: int = 1, call_type: str = "market") -> None:
    """
    记录 Binance API 请求次数。
    call_type: "market"（行情）| "trade"（下单）
    """
    data, key = _today_record()
    rec = data[key]
    if call_type == "trade":
        rec["binance_trade_calls"]  += count
        rec["proxy_kb"]             += PROXY_KB_SMALL * count
    else:
        rec["binance_market_calls"] += count
        rec["proxy_kb"]             += PROXY_KB_SMALL * count
    _save(data)


def record_proxy_kb(kb: float) -> None:
    """直接追加代理流量（KB）。"""
    data, key = _today_record()
    data[key]["proxy_kb"] = round(data[key]["proxy_kb"] + kb, 1)
    _save(data)


# ════════════════════════════════════════════════════════════════
# 熔断机制
# ════════════════════════════════════════════════════════════════
def check_circuit_breaker() -> tuple[bool, float]:
    """
    检查今日 Gemini 成本是否超过阈值。
    返回: (tripped: bool, cost_usd: float)
    """
    data = _load()
    key  = _today_key()
    if key not in data:
        return False, 0.0
    rec  = data[key]
    cost = rec.get("gemini_cost_usd", 0.0)
    return cost >= GEMINI_DAILY_LIMIT_USD, cost


def trip_circuit(cost_usd: float) -> None:
    """标记熔断已触发，记录触发时间。"""
    data, key = _today_record()
    data[key]["circuit_tripped"]    = True
    data[key]["circuit_tripped_at"] = datetime.now(timezone.utc).isoformat()
    _save(data)
    print(f"  [🔴 熔断] Gemini 日消耗 ${cost_usd:.4f} 超过阈值 ${GEMINI_DAILY_LIMIT_USD}！"
          f" 系统已降频至 1h/次")


# ════════════════════════════════════════════════════════════════
# 查询接口
# ════════════════════════════════════════════════════════════════
def get_today_summary() -> dict:
    """
    获取今日完整的 API 使用摘要。
    返回:
    {
        date, gemini_calls, gemini_input_tokens, gemini_output_tokens,
        gemini_cost_usd, binance_market_calls, binance_trade_calls,
        proxy_mb, circuit_tripped
    }
    """
    data = _load()
    key  = _today_key()
    if key not in data:
        return {
            "date": key, "gemini_calls": 0,
            "gemini_input_tokens": 0, "gemini_output_tokens": 0,
            "gemini_cost_usd": 0.0, "binance_market_calls": 0,
            "binance_trade_calls": 0, "proxy_mb": 0.0,
            "circuit_tripped": False,
        }
    rec = data[key]
    return {
        "date"                 : key,
        "gemini_calls"         : rec.get("gemini_calls", 0),
        "gemini_input_tokens"  : rec.get("gemini_input_tokens", 0),
        "gemini_output_tokens" : rec.get("gemini_output_tokens", 0),
        "gemini_cost_usd"      : rec.get("gemini_cost_usd", 0.0),
        "binance_market_calls" : rec.get("binance_market_calls", 0),
        "binance_trade_calls"  : rec.get("binance_trade_calls", 0),
        "proxy_mb"             : round(rec.get("proxy_kb", 0.0) / 1024, 3),
        "circuit_tripped"      : rec.get("circuit_tripped", False),
    }


def get_history_summary(days: int = 7) -> list[dict]:
    """
    获取过去 N 天的使用记录（不含今日）。
    """
    data   = _load()
    today  = _today_key()
    result = []
    for i in range(1, days + 1):
        d = ((datetime.now(timezone.utc) + _BJT) - timedelta(days=i)).strftime("%Y-%m-%d")
        if d in data and d != today:
            rec = data[d]
            result.append({
                "date"           : d,
                "gemini_cost_usd": rec.get("gemini_cost_usd", 0.0),
                "binance_calls"  : rec.get("binance_market_calls", 0)
                                   + rec.get("binance_trade_calls", 0),
                "proxy_mb"       : round(rec.get("proxy_kb", 0) / 1024, 3),
            })
    return result


def build_cost_audit_block() -> str:
    """
    生成【API 成本审计】Telegram 板块（用于 08:30 自进化简报）。
    """
    s    = get_today_summary()
    hist = get_history_summary(days=3)

    cost    = s["gemini_cost_usd"]
    bn_tot  = s["binance_market_calls"] + s["binance_trade_calls"]
    pmb     = s["proxy_mb"]
    tripped = s["circuit_tripped"]

    # 熔断标志
    circuit_line = ""
    if tripped:
        circuit_line = (
            "  🔴 <b>熔断已触发！</b> Gemini 日消耗已超阈值 "
            f"<code>${GEMINI_DAILY_LIMIT_USD:.2f}</code>，巡检已降至 1h/次\n"
        )

    # 历史均值
    hist_avg_cost = (sum(h["gemini_cost_usd"] for h in hist) / len(hist)) if hist else 0.0

    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n",
        "💰 <b>【API 成本审计】</b>\n",
        f"  🤖 Gemini AI：<code>{s['gemini_calls']}</code> 次调用  "
        f"<code>{s['gemini_input_tokens']:,}</code>in / "
        f"<code>{s['gemini_output_tokens']:,}</code>out tokens  "
        f"≈ <b>${cost:.4f}</b>\n",
        f"  📊 Binance API：行情 <code>{s['binance_market_calls']}</code> 次  "
        f"下单 <code>{s['binance_trade_calls']}</code> 次  "
        f"合计 <code>{bn_tot}</code> 次\n",
        f"  🌐 代理流量：约 <code>{pmb:.2f} MB</code>\n",
    ]

    if hist:
        lines.append(
            f"  📅 近 {len(hist)} 日 Gemini 均值：<code>${hist_avg_cost:.4f}/日</code>  "
            f"预估月耗：<code>${hist_avg_cost * 30:.2f}</code>\n"
        )

    # 阈值进度条
    pct = min(1.0, cost / GEMINI_DAILY_LIMIT_USD)
    bar_n = int(pct * 10)
    bar   = "█" * bar_n + "░" * (10 - bar_n)
    lines.append(
        f"  🔋 日预算进度：[<code>{bar}</code>] "
        f"<code>{cost:.4f}</code> / <code>${GEMINI_DAILY_LIMIT_USD:.2f}</code>\n"
    )

    if circuit_line:
        lines.append(circuit_line)

    return "".join(lines)
