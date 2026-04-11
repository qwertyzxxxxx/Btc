"""
V10.8.4 — 单频道通知器 (Notifier)
🔵 MAJOR · 🟡 MACRO · 🔴 ALTCOIN
定时全量审计：06:00 / 12:00 / 18:00 / 00:00 北京时间
V10.8.4 新增：链上状态行 · 数据源状态面板
"""
import time
from datetime import datetime, timezone, timedelta
from .common import send_telegram, now_bjt, load_json
from .evolution import get_latest_log, get_weights
from .analyzer import print_macro_state
from .data_bus import check_api_health

_BJT = timedelta(hours=8)

TRACK_ICON = {
    "MAJOR":   "🔵",
    "MACRO":   "🟡",
    "ALTCOIN": "🔴",
}

# ── V10.8.3 频道白名单：只允许三色 V10.8 信号进入主频道 ─────────
_ALLOWED_TRACKS = {"MAJOR", "MACRO", "ALTCOIN"}

def is_channel_allowed(signal: dict) -> bool:
    """
    白名单过滤：只有 V10.8 三轨信号才允许推送到主频道。
    严禁：15min信号、摸顶信号、V10.3 顶点掠食信号、空单封禁标的的空单建议。
    """
    track = signal.get("track", "")
    if track not in _ALLOWED_TRACKS:
        print(f"  [频道白名单] 拒绝非V10.8信号: track={track}", flush=True)
        return False
    # 空单封禁：若 short_blocked=True，信号仍可推送（通知用户此标的禁止空单），不过滤
    return True

AUDIT_HOURS = {0, 6, 12, 18}   # 每日 00/06/12/18 点推送审计

# ══════════════════════════════════════════════════════════════
# 上次审计时间追踪（防重复）
# ══════════════════════════════════════════════════════════════
_last_audit_hour = -1

def _is_audit_time() -> bool:
    global _last_audit_hour
    now = now_bjt()
    h   = now.hour
    m   = now.minute
    if h in AUDIT_HOURS and m < 5 and h != _last_audit_hour:
        _last_audit_hour = h
        return True
    return False

# ══════════════════════════════════════════════════════════════
# 信号消息格式化
# ══════════════════════════════════════════════════════════════
def format_signal_msg(signal: dict) -> str:
    track   = signal.get("track", "ALTCOIN")
    icon    = TRACK_ICON.get(track, "⚪")
    sym     = signal.get("symbol", "?")
    price   = signal.get("price", 0)
    pct24   = signal.get("pct24", 0)
    score   = signal.get("score", 0)
    ts      = signal.get("timestamp", now_bjt().strftime("%Y-%m-%d %H:%M"))
    sigs    = signal.get("signals", {})
    gamma   = signal.get("gamma_squeeze", False)
    pct_arrow = "📈" if pct24 >= 0 else "📉"

    short_blocked = signal.get("short_blocked", False)
    block_reason  = signal.get("block_reason", "")
    exhaustion_ok = signal.get("exhaustion_ok", False)

    # 门控状态行
    if short_blocked:
        gate_line = f"\n🚫 <b>空单封禁</b>：{block_reason[:60]}"
    elif exhaustion_ok:
        gate_line = "\n✅ <b>4H量价衰竭已确认</b>（允许空单参考）"
    else:
        gate_line = ""

    gamma_line = "\n🛡 <b>Gamma挤压门控：严禁做空！</b>" if gamma else ""

    # V10.8.4：链上状态行（优先使用信号携带的 onchain_status）
    onchain_status = signal.get("onchain_status", "")
    squeeze_alert  = signal.get("squeeze_alert", False)
    dump_defense   = signal.get("dump_defense", False)

    if squeeze_alert:
        onchain_line = "\n🚀 <b>链上状态：轧空预警</b>（上方空单簇>$20M）"
    elif dump_defense:
        onchain_line = "\n🛑 <b>链上状态：DUMP防御</b>（资金费偏高+OI暴增）"
    elif onchain_status and "待接入" not in onchain_status and "不可用" not in onchain_status:
        # 截取鲸鱼信号关键词
        if "鲸鱼加仓" in onchain_status:
            tag = "鲸鱼加仓"
        elif "散户踩踏" in onchain_status:
            tag = "散户踩踏"
        else:
            tag = "数据平稳"
        onchain_line = f"\n📊 <b>链上状态：{tag}</b>"
    else:
        onchain_line = ""

    lines = [
        f"{icon} <b>[V10.8 主权版·{track}轨·爆发信号]</b>  Score={score}/100",
        f"⏰ {ts} 北京时间",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"🪙 <b>{sym}</b>  ${price:.6g}  {pct_arrow} {pct24:+.2f}%/24H",
        "",
        "📡 <b>触发信号</b>",
    ]
    for k, v in sigs.items():
        if v and "正常" not in v and "无" not in v and "跳过" not in v and "数据不足" not in v:
            lines.append(f"  • {v}")
    lines.append(onchain_line)
    lines.append(gate_line)
    lines.append(gamma_line)
    lines.append("")
    lines.append(f"⚠️ 仓位 ≤10%  止损 -15%  仅供参考")
    return "\n".join(l for l in lines if l is not None)

# ══════════════════════════════════════════════════════════════
# 立即推送单信号
# ══════════════════════════════════════════════════════════════
def push_signal(signal: dict) -> bool:
    # V10.8.3 频道白名单：只有三色 V10.8 信号允许入频道
    if not is_channel_allowed(signal):
        return False
    msg = format_signal_msg(signal)
    return send_telegram(msg)

# ══════════════════════════════════════════════════════════════
# 全量审计报告
# ══════════════════════════════════════════════════════════════
def format_audit_report(
    recent_signals: list[dict],
    positions: list[dict],
    macro_state: dict | None,
    pool_count: int = 0,
    api_health: dict | None = None,
) -> str:
    ts  = now_bjt().strftime("%Y-%m-%d %H:%M")
    evo = get_latest_log()
    fg  = (macro_state or {}).get("fear_greed", {})
    btc = (macro_state or {}).get("btc_trend", {})
    dom = (macro_state or {}).get("btc_dom", {})
    bias = (macro_state or {}).get("macro_bias", "—")
    onchain = (macro_state or {}).get("onchain", {})

    # 分轨统计
    major_sigs  = [s for s in recent_signals if s.get("track") == "MAJOR"]
    macro_sigs  = [s for s in recent_signals if s.get("track") == "MACRO"]
    alt_sigs    = [s for s in recent_signals if s.get("track") == "ALTCOIN"]

    # V10.8.4 链上意图板块
    whale_signal  = onchain.get("whale_signal", "—")
    short_ban     = onchain.get("short_ban", False)
    long_bonus    = onchain.get("long_bonus", False)
    flow          = onchain.get("exchange_flow", {})
    ssr           = onchain.get("ssr", {})

    onchain_lines = [
        "",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        "⛓ <b>链上意图（CryptoQuant）</b>",
        f"  📊 链上状态：<b>{whale_signal}</b>",
        f"  🔄 BTC交易所净流量：{flow.get('desc','—')[:50]}",
        f"  📉 SSR：{ssr.get('desc','—')[:50]}",
    ]
    if short_ban:
        onchain_lines.append("  ⛔ <b>MAJOR轨 BTC 空单守卫已激活</b>（持续净流出≥4H）")
    if long_bonus:
        onchain_lines.append("  💰 <b>SSR低位 长线买入奖励激活</b>")

    # V10.8.4 数据源状态面板（每次报告都检测，非18H才检测）
    health = api_health or {}
    cg_status = health.get("coinglass", {})
    cq_status = health.get("cryptoquant", {})
    cg_icon   = "✅" if cg_status.get("ok") else "❌"
    cq_icon   = "✅" if cq_status.get("ok") else "❌"

    datasource_lines = [
        "",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        "🔌 <b>[数据源状态]</b>",
        f"  {cg_icon} CoinGlass（爆仓热力图）：{cg_status.get('msg', '密钥未配置')}",
        f"  {cq_icon} CryptoQuant（链上意图）：{cq_status.get('msg', '密钥未配置')}",
        f"  🕐 检测时间：{health.get('ts', ts)}",
    ]

    lines = [
        f"📊 <b>[V10.8.4 主权版] 三轨全量审计报告</b>",
        f"⏰ {ts} 北京时间",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "🌐 <b>宏观面板</b>",
        f"  F&G={fg.get('value','?')} {fg.get('zone','')}",
        f"  BTC主导={dom.get('btc_dom','?')}%  {dom.get('trend','')}",
        f"  BTC {btc.get('trend','')}  ${btc.get('price','?')}",
        f"  {bias}",
        "",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        "🔵 <b>MAJOR轨</b>（BTC/ETH/SOL）",
    ]
    if major_sigs:
        for s in major_sigs[:3]:
            lines.append(f"  • {s['symbol']} Score={s['score']} ${s['price']:.6g} {s.get('pct24',0):+.2f}%")
    else:
        lines.append("  • 本轮无触发信号")

    lines += [
        "",
        "🟡 <b>MACRO轨</b>（黄金/油/美股代币）",
    ]
    if macro_sigs:
        for s in macro_sigs[:3]:
            lines.append(f"  • {s['symbol']} Score={s['score']} ${s['price']:.6g}")
    else:
        lines.append("  • 本轮无触发信号")

    lines += [
        "",
        f"🔴 <b>ALTCOIN轨</b>（候选池 {pool_count} 个）",
    ]
    if alt_sigs:
        for s in alt_sigs[:5]:
            gamma_tag   = " 🛡Gamma" if s.get("gamma_squeeze") else ""
            squeeze_tag = " 🚀轧空" if s.get("squeeze_alert") else ""
            dump_tag    = " 🛑DUMP" if s.get("dump_defense") else ""
            lines.append(
                f"  • {s['symbol']} Score={s['score']} "
                f"${s['price']:.6g}{gamma_tag}{squeeze_tag}{dump_tag}"
            )
    else:
        lines.append("  • 本轮无触发信号")

    # 链上意图板块（V10.8.4）
    lines += onchain_lines

    # 持仓
    lines += ["", "━━━━━━━━━━━━━━━━━━━━━━━━━━━━", "💼 <b>当前持仓</b>"]
    if positions:
        for p in positions[:8]:
            sym  = p.get("symbol", "?")
            side = p.get("side", "LONG")
            ep   = p.get("entry_price", 0)
            cur  = p.get("current_price", 0)
            pnl  = (cur - ep) / ep * 100 if ep > 0 else 0
            icon = "🟢" if pnl >= 0 else "🔴"
            lines.append(f"  {icon} {sym} {side}  入={ep:.6g} 现={cur:.6g} PnL={pnl:+.2f}%")
    else:
        lines.append("  • 无持仓（影子交易模式）")

    # 进化记录
    lines += ["", "━━━━━━━━━━━━━━━━━━━━━━━━━━━━", "🧬 <b>进化记录（最近3次）</b>"]
    if evo:
        for e in evo[-3:]:
            status_tag = e.get("status", "")
            lines.append(
                f"  第{e.get('cycle','?')}轮 胜率={e.get('win_rate','?')}% | "
                f"{e.get('diagnosis','')[:35]} | 推演状态：{status_tag}"
            )
    else:
        lines.append("  • 暂无进化记录（需 48H 数据积累）")

    # ALTCOIN 当前权重
    w = get_weights("ALTCOIN")
    lines += [
        "",
        "🔧 <b>ALTCOIN当前权重</b>",
        f"  量={w.get('vol_anomaly',0):.2f} BB={w.get('bb_squeeze',0):.2f} "
        f"资金率={w.get('funding_rate',0):.2f} 公告={w.get('announcement',0):.2f} 爆仓={w.get('liq_cluster',0):.2f}",
        "",
        "⚠️ 所有信号仅供参考，请严格执行止损",
    ]

    # 数据源状态面板（V10.8.4，固定在报告末尾）
    lines += datasource_lines

    return "\n".join(lines)

# ══════════════════════════════════════════════════════════════
# 定时推送检查（V10.8.4：自动检测 API 健康并写入报告）
# ══════════════════════════════════════════════════════════════
def maybe_push_audit(recent_signals, positions, macro_state, pool_count) -> bool:
    if _is_audit_time():
        # V10.8.4：每次审计前实时探测数据链路
        try:
            health = check_api_health()
        except Exception:
            health = {}
        msg = format_audit_report(recent_signals, positions, macro_state, pool_count, health)
        return send_telegram(msg)
    return False

# ══════════════════════════════════════════════════════════════
# 宏观事件警报（溢价 > 3%）
# ══════════════════════════════════════════════════════════════
def push_premium_alert(premium_list: list[dict]) -> bool:
    alerts = [p for p in premium_list if p.get("alert")]
    if not alerts:
        return False
    lines = ["🟡 <b>[套利预警] 美股代币溢价异常</b>"]
    for p in alerts:
        d = p.get("direction", "")
        pct = p.get("premium_pct", 0)
        lines.append(
            f"  • {p['symbol']}  代币=${p['token_price']}  现实=${p['real_price']}"
            f"  {d}={abs(pct):.2f}%  ⚠️超3%阈值"
        )
    return send_telegram("\n".join(lines))
