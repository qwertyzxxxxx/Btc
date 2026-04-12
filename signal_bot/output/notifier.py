"""
V10.8.8 — 输出层：Telegram 推送
单一主频道（TELEGRAM_CHAT_ID）+ REPORT频道（可选）。
三套推送模板：MAJOR / ALTCOIN / 审计日报。
任何推送失败均重试3次，最终失败静默记录日志。
"""
import os, sys, time, requests, logging
from datetime import datetime, timezone, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))


# ── 时区工具 ──────────────────────────────────────────────────
_BJT = timedelta(hours=8)

def now_bjt() -> datetime:
    return datetime.now(timezone.utc) + _BJT

def bjt_str(fmt: str = "%Y-%m-%d %H:%M") -> str:
    return now_bjt().strftime(fmt)


# ── 代理/Token 初始化 ──────────────────────────────────────────
def _normalize_proxy(raw: str) -> str:
    raw = raw.strip()
    if not raw or raw.startswith("http"):
        return raw
    parts = raw.split(":")
    if len(parts) == 4:
        h, p, u, pw = parts
        return f"http://{u}:{pw}@{h}:{p}"
    return f"http://{raw}"

_PROXY_URL = _normalize_proxy(os.environ.get("PROXY_URL", ""))
_PROXIES   = {"http": _PROXY_URL, "https": _PROXY_URL} if _PROXY_URL else {}
_TG_TOKEN  = os.environ.get("TELEGRAM_BOT_TOKEN", "")
_TG_MAIN   = os.environ.get("TELEGRAM_CHAT_ID", "")
_TG_REPORT = os.environ.get("TELEGRAM_CHAT_ID_REPORT", _TG_MAIN)


# ── 审计时刻判断 ───────────────────────────────────────────────
_LAST_AUDIT_HOUR = -1

def _is_audit_time() -> bool:
    """每6小时（00/06/12/18 BJT）推送一次审计报告"""
    global _LAST_AUDIT_HOUR
    from signal_bot.config import REPORT_HOURS_BJT
    now  = now_bjt()
    hr   = now.hour
    mins = now.minute
    if hr in REPORT_HOURS_BJT and mins < 10 and hr != _LAST_AUDIT_HOUR:
        _LAST_AUDIT_HOUR = hr
        return True
    return False


# ── 核心推送函数 ───────────────────────────────────────────────
def send_telegram(text: str, chat_id: str = None, parse_mode: str = "HTML") -> bool:
    """
    发送Telegram消息，自动重试3次。
    chat_id为None时使用主频道（TELEGRAM_CHAT_ID）。
    """
    if not _TG_TOKEN or not _TG_MAIN:
        logger.warning("[TG] TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID 未配置")
        return False
    target = chat_id or _TG_MAIN
    url    = f"https://api.telegram.org/bot{_TG_TOKEN}/sendMessage"
    payload = {
        "chat_id":    target,
        "text":       text[:4096],
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    for attempt in range(3):
        try:
            r = requests.post(url, json=payload, proxies=_PROXIES, timeout=15)
            if r.status_code == 200:
                return True
            logger.warning(f"[TG] HTTP {r.status_code}: {r.text[:80]}")
        except Exception as e:
            logger.warning(f"[TG] 第{attempt+1}次失败: {e}")
            time.sleep(3)
    return False


def send_to_report_channel(text: str) -> bool:
    """推送到REPORT频道（进化报告/API告警/审计）"""
    return send_telegram(text, chat_id=_TG_REPORT)


# ── API 告警推送 ───────────────────────────────────────────────
def push_api_alert(source: str, method: str):
    """当某数据源连续3次失败时推送告警到REPORT频道"""
    msg = (
        f"🔌 <b>[API链路波动预警]</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"数据源：{source}\n"
        f"方法：{method}\n"
        f"状态：连续{3}次请求失败，系统熔断{10}分钟\n"
        f"⏰ {bjt_str()} BJT\n"
        f"✅ 熔断结束后将自动恢复，无需手动干预"
    )
    send_to_report_channel(msg)


# ── 启动通知 ───────────────────────────────────────────────────
def push_startup():
    msg = (
        f"🚀 <b>V10.9.5 Sovereign Evolution 已上线</b>\n"
        f"⏰ {bjt_str()} 北京时间\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🔵 MAJOR轨：BTC / ETH / SOL\n"
        f"🟡 MACRO轨：黄金代币 / 美股代币\n"
        f"🔴 ALTCOIN轨：Top15高流动性妖币\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🧬 主权进化架构：\n"
        f"  • L5.5 链上审计（CryptoQuant深度验证）\n"
        f"  • DNA自动重组（RandomForest 48H进化）\n"
        f"  • Gamma挤压锁死 | 全模块化解耦\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📊 V10.9.5 灵敏度对齐：\n"
        f"  • 推送门槛：≥60分（激进模式）\n"
        f"  • ⚠️ 弱信号/观察位：60~79分\n"
        f"  • 🔥 强信号/狙击位：≥80分\n"
        f"  • Gemini裁判：≥75分（强信号专属）\n"
        f"  • BB权重：+30 | 量能阈值：2.5x/4x\n"
        f"🔄 扫描周期：5分钟 | 链上缓存：1小时"
    )
    send_telegram(msg)


# ── 信号推送（主要功能）───────────────────────────────────────
def push_signal(sig: dict) -> bool:
    """
    根据轨道选择推送模板：
    MAJOR → MAJOR_TEMPLATE
    ALTCOIN/MACRO → ALTCOIN_TEMPLATE
    """
    track = sig.get("track", "ALTCOIN")
    if track == "MAJOR":
        msg = _format_major(sig)
    else:
        msg = _format_altcoin(sig)
    return send_telegram(msg)


def _direction_cn(direction: str) -> str:
    return {"LONG": "📈 做多", "SHORT": "📉 做空", "NEUTRAL": "⚖️ 中性"}.get(direction, direction)


def _signal_strength_tag(score: int) -> str:
    """V10.9.5：根据评分返回信号强度标签"""
    from signal_bot.config import SIGNAL_STRONG_SCORE, SIGNAL_WEAK_SCORE
    if score >= SIGNAL_STRONG_SCORE:
        return "🔥 强信号 / 狙击位"
    elif score >= SIGNAL_WEAK_SCORE:
        return "⚠️ 弱信号 / 观察位"
    return ""


def _format_major(sig: dict) -> str:
    """MAJOR轨道推送模板（含ATR止盈止损和Gemini分析）"""
    score     = sig.get("score", 0)
    strength  = _signal_strength_tag(score)
    d_cn      = _direction_cn(sig.get("direction", "NEUTRAL"))
    signals   = "\n".join(f"  {s}" for s in sig.get("signals", []))
    onchain   = sig.get("onchain_label", "")
    details_  = "\n".join(f"  {d}" for d in sig.get("onchain_details", []))
    cq_bonus  = sig.get("cq_long_bonus", "")
    warning   = sig.get("warning", "")
    gemini    = sig.get("gemini") or {}
    gemini_sec = ""
    if gemini.get("reason"):
        icon = "✅" if gemini.get("approved") else "❌"
        gemini_sec = (
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 <b>AI裁判</b> {icon}\n"
            f"  {gemini.get('reason','')}\n"
            f"  展望：{gemini.get('outlook','')}\n"
        )

    lines = [
        f"🔵 <b>【主流币信号 V10.9.5】</b>",
        "━━━━━━━━━━━━━━━━━━━",
        f"📌 <b>{sig.get('symbol')}</b> | {d_cn} | 评分 <b>{score}</b>/115",
    ]
    if strength:
        lines.append(f"<b>{strength}</b>")
    lines += [
        signals,
        "━━━━━━━━━━━━━━━━━━━",
        f"🎯 入场：${sig.get('entry', 0):,.4g}",
        f"🛑 止损：${sig.get('stop_loss', 0):,.4g}",
        f"💰 TP1：${sig.get('tp1',0):,.4g}  TP2：${sig.get('tp2',0):,.4g}",
        f"💰 TP3：${sig.get('tp3',0):,.4g}",
        f"⚡ 杠杆：{sig.get('leverage',1)}x（ATR动态）",
        "━━━━━━━━━━━━━━━━━━━",
    ]
    if onchain:
        lines.append(onchain)
    if details_:
        lines.append(details_)
    if cq_bonus:
        lines.append(cq_bonus)
    if warning:
        lines.append(warning)
    if gemini_sec:
        lines.append(gemini_sec)
    lines += [
        "━━━━━━━━━━━━━━━━━━━",
        f"⏰ {sig.get('timestamp', bjt_str())} BJT",
        "⚠️ 严格止损，合约不抗单",
        f"<i>[当前权重模型：{sig.get('weight_model','V10.9.5')}]</i>",
    ]
    return "\n".join(lines)


def _format_altcoin(sig: dict) -> str:
    """ALTCOIN/MACRO轨道推送模板（V10.9.6含宏观熔断横幅）"""
    score     = sig.get("score", 0)
    strength  = _signal_strength_tag(score)
    track     = sig.get("track", "ALTCOIN")

    # V10.9.6：MACRO_EVENT_MODE 横幅
    macro_event = sig.get("macro_event") or {}
    macro_banner = ""
    if track == "MACRO" and macro_event.get("active"):
        level    = macro_event.get("level", "HIGH")
        headline = macro_event.get("headline", "")
        macro_banner = (
            f"⚡ <b>[MACRO_EVENT_MODE {level}]</b>\n"
            f"  宏观权重已切换为 70%宏观 + 30%技术\n"
            f"  触发事件：{headline}\n"
            f"━━━━━━━━━━━━━━━━━━━"
        )

    # V10.9.6：社交热度持续横幅
    social_banner = ""
    if track == "ALTCOIN" and sig.get("social_momentum"):
        social_banner = "🔥 <b>[社交热度持续爆发]</b> 4H均线×1.5+，+10分加成已激活"

    track_tag = {"ALTCOIN": "🔴【山寨信号】⚡", "MACRO": "🟡【宏观信号】"}.get(
        track, "⚪【信号】"
    )
    d_cn      = _direction_cn(sig.get("direction", "NEUTRAL"))
    signals   = "\n".join(f"  {s}" for s in sig.get("signals", []))
    squeeze   = sig.get("squeeze_detail", "")
    dump_warn = "🛑 DUMP防御激活：资金费偏高+OI暴增，警惕多杀多" if sig.get("dump_defense") else ""
    onchain   = sig.get("onchain_label", "")
    details_  = "\n".join(f"  {d}" for d in sig.get("onchain_details", []))
    gemini    = sig.get("gemini") or {}
    gemini_sec = ""
    if gemini.get("reason"):
        icon = "✅" if gemini.get("approved") else "❌"
        gemini_sec = f"🤖 AI裁判 {icon}：{gemini.get('reason','')}"

    lines = [f"{track_tag}"]
    if macro_banner:
        lines.append(macro_banner)
    lines += [
        "━━━━━━━━━━━━━━━━━━━",
        f"📌 <b>{sig.get('symbol')}</b> | {d_cn} | 评分 <b>{score}</b>/115",
    ]
    if strength:
        lines.append(f"<b>{strength}</b>")
    if social_banner:
        lines.append(social_banner)
    lines += [
        signals,
        "━━━━━━━━━━━━━━━━━━━",
    ]
    if squeeze:
        lines.append(squeeze)
    if dump_warn:
        lines.append(dump_warn)
    lines += [
        f"🎯 入场：${sig.get('entry', 0):,.6g}",
        f"🛑 失效：${sig.get('stop_loss', 0):,.6g}",
        f"⚡ 杠杆：{sig.get('leverage',1)}x",
        "━━━━━━━━━━━━━━━━━━━",
    ]
    if onchain:
        lines.append(onchain)
    if details_:
        lines.append(details_)
    if gemini_sec:
        lines.append(gemini_sec)
    lines += [
        "━━━━━━━━━━━━━━━━━━━",
        f"⏰ {sig.get('timestamp', bjt_str())} BJT",
        "⚠️ 山寨极高风险，仓位≤5%，严格止损",
        f"<i>[当前权重模型：{sig.get('weight_model','V10.9.5')}]</i>",
    ]
    return "\n".join(lines)


# ── 审计日报 ───────────────────────────────────────────────────
def maybe_push_audit(macro_state: dict, pool_count: int) -> bool:
    """每6小时检查一次，满足时刻则推送审计报告"""
    if not _is_audit_time():
        return False
    try:
        from signal_bot.output.database import db
        from signal_bot.feeds.cryptoquant_feed import CryptoQuantFeed
        win_rates    = db.get_win_rate_by_track()
        recent_sigs  = db.get_recent_signals(50)
        # 数据源健康探针
        cq           = CryptoQuantFeed()
        cq_ok        = cq.health_check()
        from signal_bot.feeds.coinglass_feed import CoinglassFeed
        cg_ok        = CoinglassFeed().health_check()
    except Exception as e:
        logger.warning(f"[Audit] 准备审计数据失败: {e}")
        win_rates, recent_sigs, cq_ok, cg_ok = {}, [], False, False

    msg = _format_audit(macro_state, win_rates, recent_sigs, pool_count, cq_ok, cg_ok)
    return send_telegram(msg)


def _format_audit(macro_state, win_rates, recent_sigs, pool_count, cq_ok, cg_ok) -> str:
    """格式化审计日报"""
    now = bjt_str()
    hour_map = {0:"午夜", 6:"早间", 12:"午间", 18:"晚间"}
    h_label  = hour_map.get(now_bjt().hour, "")

    # 各轨胜率
    def wr(track):
        d = win_rates.get(track, {})
        return f"{d.get('win_rate',0.0)}% ({d.get('count',0)}笔)"

    # 宏观状态
    macro_bias = "未知"
    onchain_status = "未知"
    if macro_state:
        macro_bias     = macro_state.get("bias", "未知")
        onchain        = macro_state.get("onchain", {})
        onchain_status = onchain.get("status_label", "数据平稳")

    # 最近触发信号
    recent_lines = []
    for s in (recent_sigs or [])[:8]:
        pushed_tag = "✅推" if s.get("pushed") else "📝记"
        recent_lines.append(
            f"  {pushed_tag} {s.get('symbol','?')} {s.get('track','?')} "
            f"Score={s.get('score','?')} {s.get('direction','?')} {s.get('status','pending')}"
        )

    lines = [
        f"📊 <b>V10.8.8 {h_label}审计简报</b>",
        f"⏰ {now} BJT",
        "━━━━━━━━━━━━━━━━━━━",
        f"🔵 MAJOR轨胜率：{wr('MAJOR')}",
        f"🟡 MACRO轨胜率：{wr('MACRO')}",
        f"🔴 ALTCOIN轨胜率：{wr('ALTCOIN')}",
        "━━━━━━━━━━━━━━━━━━━",
        f"🌍 <b>宏观状态</b>：{macro_bias}",
        f"⛓ <b>链上意图</b>：{onchain_status}",
        f"🔴 候选池：{pool_count} 个",
        "━━━━━━━━━━━━━━━━━━━",
        f"📋 <b>近期信号记录</b>",
    ]
    lines += recent_lines if recent_lines else ["  • 本周期无触发"]
    lines += [
        "━━━━━━━━━━━━━━━━━━━",
        "🔌 <b>数据源状态</b>",
        f"  {'✅' if cg_ok else '❌'} CoinGlass（爆仓热力图）",
        f"  {'✅' if cq_ok else '❌'} CryptoQuant（链上意图）",
        "━━━━━━━━━━━━━━━━━━━",
        "🧬 <b>架构版本</b>：V10.8.8 Sovereign Evolution",
        "⚠️ 所有信号仅供参考，请严格执行止损",
    ]
    return "\n".join(lines)


# ── 溢价告警 ──────────────────────────────────────────────────
def push_premium_alert(premium_list: list) -> bool:
    alerts = [p for p in premium_list if p.get("alert")]
    if not alerts:
        return False
    lines = ["🟡 <b>[套利预警] 美股代币溢价异常</b>"]
    for p in alerts:
        d   = p.get("direction", "")
        pct = p.get("premium_pct", 0)
        sym = p.get("symbol", "")
        lines.append(f"  {sym}：{d} 溢价{pct:+.1f}%")
    return send_telegram("\n".join(lines))
