"""
notifier.py — Telegram推送
每个信号推送两条消息：
  1. 大白话版：给普通用户看，简单易懂
  2. 后端版：技术详情，给懂行的人看
"""
import time
import requests
import logging
from datetime import datetime
from config import TG_TOKEN, TG_MAJOR, TG_ALT

log = logging.getLogger(__name__)

# ── 推送去重（防双进程或意外重调用）──────────────────────
# key = "BTCUSDT_LONG"，value = 上次推送时间戳
# 同币种同方向 60 秒内只推一次
_sent_cache: dict[str, float] = {}

def _is_duplicate(symbol: str, direction: str, window_sec: int = 60) -> bool:
    key = f"{symbol}_{direction}"
    now = time.time()
    if key in _sent_cache and now - _sent_cache[key] < window_sec:
        log.warning(f"[去重] {symbol} {direction} 60s内已推送，跳过重复消息")
        return True
    _sent_cache[key] = now
    return False


# ══════════════════════════════════════
# 工具函数
# ══════════════════════════════════════

def fmt(x: float) -> str:
    """自动判断价格精度，保持好看"""
    if x >= 10000: return f"${x:,.1f}"
    if x >= 1000:  return f"${x:,.2f}"
    if x >= 10:    return f"${x:,.3f}"
    if x >= 1:     return f"${x:,.4f}"
    return f"${x:,.6f}"


def fmt_pct(x: float) -> str:
    """涨跌幅格式，带正负号"""
    return f"{x*100:+.1f}%"


def send(chat_id: str, text: str):
    """发送Telegram消息"""
    if not TG_TOKEN or not chat_id:
        log.warning("Telegram未配置（缺少TOKEN或CHAT_ID）")
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=10,
        )
        if r.status_code != 200:
            log.error(f"推送失败 {r.status_code}: {r.text[:120]}")
    except Exception as e:
        log.error(f"推送异常: {e}")


# ══════════════════════════════════════
# 仓位评分
# ══════════════════════════════════════

def _calc_score(vol_ratio: float, funding: float,
                rr: float, sl_pct: float) -> int:
    """
    量比 / 资金费 / 盈亏比 / 止损 / 五关全过 → 0~12分
    只有通过五关才会调到这里，所以五关分固定+2
    """
    score = 0
    # 量比
    if vol_ratio > 10:      score += 3
    elif vol_ratio >= 5:    score += 2
    elif vol_ratio >= 3:    score += 1
    # 资金费（做多方向负资金费有利）
    if funding < -0.001:    score += 2   # < -0.1%
    elif funding < -0.0005: score += 1   # < -0.05%
    # 盈亏比
    if rr > 3.0:            score += 2
    elif rr >= 2.0:         score += 1
    # 止损幅度
    sl = float(sl_pct)
    if sl < 2.0:            score += 2
    elif sl <= 3.0:         score += 1
    # 五关全过（能走到这里必然全过）
    score += 2
    return score


def _position_hint(score: int) -> str:
    """根据评分输出仓位建议行"""
    if score >= 10:
        return f"💼 仓位建议：💎 重仓机会 30%（评分{score}/12）"
    elif score >= 7:
        return f"💼 仓位建议：🟢 标准信号 15%（评分{score}/12）"
    elif score >= 4:
        return f"💼 仓位建议：🟡 轻仓试探 5%（评分{score}/12）"
    else:
        return f"💼 仓位建议：🔴 仅供参考 建议观望（评分{score}/12）"


# ══════════════════════════════════════
# 大白话消息生成
# ══════════════════════════════════════

def _plain_major(symbol: str, direction: str, levels: dict,
                 dist: float, vol_ratio: float = 0.0,
                 funding: float = 0.0) -> str:
    """主流币大白话版"""
    coin = symbol.replace("USDT", "")
    dir_cn = "做多" if direction == "LONG" else "做空"
    emoji  = "🟢" if direction == "LONG" else "🔴"

    if direction == "LONG":
        trend_desc = (
            f"{coin}现在处于上升趋势，"
            f"价格回落到了支撑区域（距EMA20约{dist*100:.2f}%），"
            f"这是顺势做多的机会。"
        )
        entry_desc = "在这个价格挂单等它回来"
        sl_desc    = "如果跌破这里，说明判断错了，立刻止损认错"
        tp_note    = "💡 到TP1先跑一半，TP2减半，TP3留小仓跑"
        op_tip     = "挂限价单等回踩，破止损立出，不要追高"
    else:
        trend_desc = (
            f"{coin}现在处于下降趋势，"
            f"价格反弹到了阻力区域（距EMA20约{dist*100:.2f}%），"
            f"这是顺势做空的机会。"
        )
        entry_desc = "在这个价格挂单等它反弹上来"
        sl_desc    = "如果涨破这里，说明判断错了，立刻止损认错"
        tp_note    = "💡 到TP1先平一半，TP2减半，TP3留小仓吃大肉"
        op_tip     = "挂限价单等反弹，破止损立出，不要追空"

    score = _calc_score(vol_ratio, funding, float(levels['rr']), float(levels['sl_pct']))
    now = datetime.now().strftime("%m-%d %H:%M")
    return (
        f"{emoji} <b>{symbol} {dir_cn}</b>（大白话版）\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"💬 {trend_desc}\n\n"
        f"📌 <b>{entry_desc}</b>\n"
        f"   挂单价：<b>{fmt(levels['entry'])}</b>\n\n"
        f"🛑 <b>{sl_desc}</b>\n"
        f"   止损价：{fmt(levels['sl'])}（亏损约{levels['sl_pct']}%）\n\n"
        f"🎯 <b>获利目标</b>\n"
        f"   TP1：{fmt(levels['tp1'])}\n"
        f"   TP2：{fmt(levels['tp2'])}\n"
        f"   TP3：{fmt(levels['tp3'])}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"✅ 赢的空间是亏的 <b>{levels['rr']}倍</b>，值得做\n"
        f"⚡ 建议杠杆：<b>10倍</b>\n"
        f"{_position_hint(score)}\n"
        f"{tp_note}\n"
        f"📢 {op_tip}\n"
        f"🕐 {now}"
    )


def _plain_alt(symbol: str, direction: str, levels: dict,
               signals: list[str], change: float,
               rank_info: str, funding: float,
               vol_ratio: float = 0.0) -> str:
    """山寨币大白话版"""
    coin = symbol.replace("USDT", "")
    dir_cn = "做多" if direction == "LONG" else "做空"
    emoji  = "🚀" if direction == "LONG" else "💀"

    if direction == "LONG":
        intro = (
            f"{coin}出现了爆量信号——成交量突然放大，说明有大资金在买入。"
            f"这种情况容易快速拉升。"
        )
        op_tip = "轻仓做，当天出场，别拿过夜"
    else:
        intro = (
            f"{coin}今天已经涨了{change*100:.0f}%，涨太多太快了。"
            f"现在成交量在萎缩、做多的人过热——这种情况历史上通常要大幅回调。"
        )
        op_tip = "做空要极轻仓，分批入，快进快出，绝对不能拿过夜"

    # 资金费为正时，做多额外风险提示
    funding_warn = ""
    if direction == "LONG" and funding > 0.0005:
        funding_warn = (
            f"\n⚠️ 注意：当前多头较多（资金费 +{funding*100:.4f}%），"
            f"风险稍高，建议减半仓位"
        )

    score = _calc_score(vol_ratio, funding, float(levels['rr']), float(levels['sl_pct']))
    now = datetime.now().strftime("%m-%d %H:%M")
    return (
        f"{emoji} <b>{symbol} {dir_cn}</b>（大白话版）\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"💬 {intro}\n\n"
        f"📌 <b>在这个价格挂单入场</b>\n"
        f"   挂单价：<b>{fmt(levels['entry'])}</b>\n\n"
        f"🛑 <b>到这里就认错止损</b>\n"
        f"   止损价：{fmt(levels['sl'])}（亏损约{levels['sl_pct']}%）\n\n"
        f"🎯 <b>获利目标</b>\n"
        f"   TP1：{fmt(levels['tp1'])}\n"
        f"   TP2：{fmt(levels['tp2'])}\n"
        f"   TP3：{fmt(levels['tp3'])}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"✅ 赢的空间是亏的 <b>{levels['rr']}倍</b>\n"
        f"⚡ 建议杠杆：<b>3倍</b>（山寨风险大，轻仓！）\n"
        f"{_position_hint(score)}\n"
        f"⚠️ {op_tip}"
        f"{funding_warn}\n"
        f"🕐 {now}"
    )


# ══════════════════════════════════════
# 后端技术详情消息生成
# ══════════════════════════════════════

def _tech_major(symbol: str, direction: str, levels: dict,
                detail: dict, dist: float) -> str:
    """主流币后端技术详情版"""
    emoji  = "🟢" if direction == "LONG" else "🔴"
    dir_cn = "做多" if direction == "LONG" else "做空"
    now    = datetime.now().strftime("%m-%d %H:%M")

    trend_4h  = "↑上升" if detail.get("trend_4h")  == "UP" else "↓下降"
    trend_1h  = "↑上升" if detail.get("trend_1h")  == "UP" else "↓下降"
    trend_15m = "↑上升" if detail.get("trend_15m") == "UP" else "↓下降"

    sw_highs = detail.get("swing_highs", [])
    sw_lows  = detail.get("swing_lows",  [])
    sh_str   = " / ".join(fmt(p) for p in sw_highs) if sw_highs else "-"
    sl_str   = " / ".join(fmt(p) for p in sw_lows)  if sw_lows  else "-"

    return (
        f"{emoji} <b>{symbol} {dir_cn}</b>〔后端详情〕\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 挂单  <b>{fmt(levels['entry'])}</b>  摆动{'低' if direction=='LONG' else '高'}点\n"
        f"🛑 止损  {fmt(levels['sl'])}  次摆动{'低' if direction=='LONG' else '高'}点-ATR×0.3\n"
        f"💰 TP1   {fmt(levels['tp1'])}\n"
        f"💰 TP2   {fmt(levels['tp2'])}\n"
        f"💰 TP3   {fmt(levels['tp3'])}  等距外推\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📊 盈亏比 1:{levels['rr']}  止损 {levels['sl_pct']}%  ATR {fmt(levels['atr'])}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"<code>"
        f"触发\n"
        f"  EMA20回踩偏差  {dist*100:.3f}%（≤1%）\n"
        f"\n"
        f"三周期共振\n"
        f"  4H  {trend_4h}  EMA20={fmt(detail.get('ema20_4h',0))}  EMA50={fmt(detail.get('ema50_4h',0))}\n"
        f"  1H  {trend_1h}  EMA20={fmt(detail.get('ema20_1h',0))}  EMA50={fmt(detail.get('ema50_1h',0))}\n"
        f"  15M {trend_15m}\n"
        f"\n"
        f"量能  {detail.get('vol_ratio','?')}x（≥1.5x）\n"
        f"\n"
        f"结构位偏差  {detail.get('structure_dist_pct','?')}%（≤0.3%）\n"
        f"摆动高点  {sh_str}\n"
        f"摆动低点  {sl_str}\n"
        f"</code>"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"✅ 五关全过  ⚡ 10x  🕐 {now}\n"
        f"⚠️ 挂限价单等回踩，破止损立出"
    )


def _tech_alt(symbol: str, direction: str, levels: dict,
              detail: dict, signals: list[str],
              change: float, rank_info: str,
              funding: float) -> str:
    """山寨币后端技术详情版"""
    emoji  = "🚀" if direction == "LONG" else "💀"
    dir_cn = "做多" if direction == "LONG" else "做空"
    now    = datetime.now().strftime("%m-%d %H:%M")

    trend_4h  = "↑上升" if detail.get("trend_4h")  == "UP" else "↓下降"
    trend_1h  = "↑上升" if detail.get("trend_1h")  == "UP" else "↓下降"
    trend_15m = "↑上升" if detail.get("trend_15m") == "UP" else "↓下降"

    sw_highs = detail.get("swing_highs", [])
    sw_lows  = detail.get("swing_lows",  [])
    sh_str   = " / ".join(fmt(p) for p in sw_highs) if sw_highs else "-"
    sl_str   = " / ".join(fmt(p) for p in sw_lows)  if sw_lows  else "-"

    sig_text = "\n".join(f"  {s}" for s in signals)
    short_note = "\n⚠️ 做空轻仓，分批入场，快进快出，当天出" if direction == "SHORT" else ""

    return (
        f"{emoji} <b>{symbol} {dir_cn}</b>〔后端详情〕\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"来源：{rank_info}（24H {fmt_pct(change)}）\n"
        f"触发信号：\n{sig_text}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 挂单  <b>{fmt(levels['entry'])}</b>  摆动{'低' if direction=='LONG' else '高'}点\n"
        f"🛑 止损  {fmt(levels['sl'])}\n"
        f"💰 TP1   {fmt(levels['tp1'])}\n"
        f"💰 TP2   {fmt(levels['tp2'])}\n"
        f"💰 TP3   {fmt(levels['tp3'])}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📊 盈亏比 1:{levels['rr']}  止损 {levels['sl_pct']}%  ATR {fmt(levels['atr'])}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"<code>"
        f"三周期共振\n"
        f"  4H  {trend_4h}  EMA20={fmt(detail.get('ema20_4h',0))}  EMA50={fmt(detail.get('ema50_4h',0))}\n"
        f"  1H  {trend_1h}  EMA20={fmt(detail.get('ema20_1h',0))}  EMA50={fmt(detail.get('ema50_1h',0))}\n"
        f"  15M {trend_15m}\n"
        f"\n"
        f"量能  {detail.get('vol_ratio','?')}x（≥1.5x）\n"
        f"资金费  {funding*100:.4f}%\n"
        f"结构位偏差  {detail.get('structure_dist_pct','?')}%（≤0.3%）\n"
        f"摆动高点  {sh_str}\n"
        f"摆动低点  {sl_str}\n"
        f"</code>"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"✅ 五关全过  ⚡ 3x  🕐 {now}"
        f"{short_note}"
    )


# ══════════════════════════════════════
# 对外接口：推送主流信号
# ══════════════════════════════════════

def send_major(symbol: str, direction: str, levels: dict,
               detail: dict, dist: float):
    """
    主流信号推送（发两条）
    第一条：大白话，普通人能看懂
    第二条：后端技术详情
    """
    if _is_duplicate(symbol, direction):
        return
    vol_ratio = float(detail.get('vol_ratio', 0) or 0)
    chat = TG_MAJOR
    send(chat, _plain_major(symbol, direction, levels, dist,
                             vol_ratio=vol_ratio, funding=0.0))
    send(chat, _tech_major(symbol, direction, levels, detail, dist))


def send_alt(symbol: str, direction: str, levels: dict,
             detail: dict, signals: list[str],
             change: float, rank_info: str, funding: float,
             vol_ratio: float = 0.0):
    """
    山寨信号推送（发两条）
    第一条：大白话，普通人能看懂
    第二条：后端技术详情
    """
    if _is_duplicate(symbol, direction):
        return
    chat = TG_ALT
    send(chat, _plain_alt(symbol, direction, levels, signals, change, rank_info,
                           funding, vol_ratio=vol_ratio))
    send(chat, _tech_alt(symbol, direction, levels, detail, signals, change, rank_info, funding))
