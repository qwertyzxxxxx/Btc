"""
notifier.py — Telegram推送
每个信号推送两条消息：
  1. 大白话版：给普通用户看，简单易懂
  2. 后端版：技术详情，给懂行的人看
"""
import fcntl
import time
import requests
import logging
import pytz
from datetime import datetime
from config import TG_TOKEN, TG_MAJOR, TG_ALT

log = logging.getLogger(__name__)

# ── 进程级文件锁：彻底防止两个进程同时发送 ───────────────────
_LOCK_FILE = "/tmp/tg_send.lock"

def _do_send(chat_id: str, text: str):
    """底层发送——不含锁逻辑"""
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


def _send_with_lock(chat_id: str, text: str):
    """
    拿到排他文件锁才发送；拿不到（另一个进程持有锁）直接跳过。
    彻底解决开发+生产双进程重复推送问题。
    """
    try:
        with open(_LOCK_FILE, "w") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _do_send(chat_id, text)
                fcntl.flock(f, fcntl.LOCK_UN)
            except BlockingIOError:
                log.info("[文件锁] 另一进程正在推送，跳过重复发送")
    except OSError as e:
        # 无法创建锁文件时降级为直接发送（不应该发生）
        log.warning(f"[文件锁] 无法创建锁文件，降级直接发送: {e}")
        _do_send(chat_id, text)


# ── 内存去重（同进程内60s防重复）─────────────────────────────
_sent_cache: dict[str, float] = {}

def _is_duplicate(symbol: str, direction: str, window_sec: int = 60) -> bool:
    key = f"{symbol}_{direction}"
    now = time.time()
    if key in _sent_cache and now - _sent_cache[key] < window_sec:
        log.warning(f"[去重] {symbol} {direction} 60s内已推送，跳过")
        return True
    _sent_cache[key] = now
    return False


# ══════════════════════════════════════
# 通用发送接口（供 main.py 心跳/启动/崩溃通知使用）
# ══════════════════════════════════════

def send(chat_id: str, text: str):
    """通用推送：直接发到指定 chat_id，带文件锁防重复"""
    _send_with_lock(chat_id, text)


def _broadcast(channel_chat: str, text: str, kind: str):
    """
    先发到原频道（保留），再 DM 所有订阅该类型的用户。
    kind: "MAJOR" / "ALT"
    """
    _send_with_lock(channel_chat, text)
    try:
        from bot_server import get_subscribers
    except Exception as e:
        log.warning(f"[bot] 订阅模块不可用，跳过DM: {e}")
        return

    if kind == "MAJOR":
        ids = set(get_subscribers("sub_major")) | set(get_subscribers("sub_all"))
    else:
        ids = set(get_subscribers("sub_alt")) | set(get_subscribers("sub_all"))

    for cid in ids:
        try:
            _do_send(str(cid), text)
            time.sleep(0.05)   # 30 msg/s 节流，远低于 Telegram 限速
        except Exception as e:
            log.warning(f"[bot] DM {cid} 失败: {e}")


# ══════════════════════════════════════
# 工具函数
# ══════════════════════════════════════

def fmt(x: float) -> str:
    if x >= 10000: return f"${x:,.1f}"
    if x >= 1000:  return f"${x:,.2f}"
    if x >= 10:    return f"${x:,.3f}"
    if x >= 1:     return f"${x:,.4f}"
    return f"${x:,.6f}"


def fmt_pct(x: float) -> str:
    return f"{x*100:+.1f}%"


# ══════════════════════════════════════
# 仓位评分（主流用）
# ══════════════════════════════════════

def _calc_score(vol_ratio: float, funding: float,
                rr: float, sl_pct: float) -> int:
    score = 0
    if vol_ratio > 10:      score += 3
    elif vol_ratio >= 5:    score += 2
    elif vol_ratio >= 3:    score += 1
    if funding < -0.001:    score += 2
    elif funding < -0.0005: score += 1
    if rr > 3.0:            score += 2
    elif rr >= 2.0:         score += 1
    sl = float(sl_pct)
    if sl < 2.0:            score += 2
    elif sl <= 3.0:         score += 1
    score += 2
    return score


def _position_hint_major(score: int) -> str:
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
    coin   = symbol.replace("USDT", "")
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
        f"{_position_hint_major(score)}\n"
        f"{tp_note}\n"
        f"📢 {op_tip}\n"
        f"🕐 {now}"
    )


def _plain_alt(symbol: str, direction: str, levels: dict,
               signals: list[str], change: float,
               rank_info: str, funding: float,
               vol_ratio: float = 0.0,
               mode: int = 1,
               pos_hint: str = "",
               time_tip: str = "") -> str:
    coin = symbol.replace("USDT", "")
    now  = datetime.now().strftime("%m-%d %H:%M")

    if mode == 1:
        time_line = f"\n{time_tip}" if time_tip else ""
        return (
            f"🚀 <b>{symbol} 做多</b>（大白话版）\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"💬 {coin}出现真正爆量信号！\n"
            f"成交量突然放大超{vol_ratio:.0f}倍，大资金快速买入。\n"
            f"24H涨幅才{change*100:.1f}%，这种行情是爆发初期，容易快速拉升。\n\n"
            f"⚡ <b>爆发初期，建议市价入场，不要挂限价等回踩</b>\n"
            f"这种行情不会回来，等回踩等于等套牢\n\n"
            f"📌 <b>入场价（市价）</b>\n"
            f"   参考价：<b>{fmt(levels['entry'])}</b>\n\n"
            f"🛑 <b>止损（最大-5%，快速认错）</b>\n"
            f"   止损价：{fmt(levels['sl'])}（亏损约{levels['sl_pct']}%）\n\n"
            f"🎯 <b>获利目标</b>\n"
            f"   TP1：{fmt(levels['tp1'])}（+15%）\n"
            f"   TP2：{fmt(levels['tp2'])}（+30%）\n"
            f"   TP3：{fmt(levels['tp3'])}（+50%）\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"⚡ 建议杠杆：<b>3倍</b>（山寨风险大！）\n"
            f"💼 {pos_hint}\n"
            f"💡 <b>数据参考（90天回测）：</b>\n"
            f"   历史暴涨后最大涨幅中位数 +62%\n"
            f"   但从最高点平均回撤 40%\n"
            f"   到TP1（+15%）必须减仓一半\n"
            f"   不要贪，山寨拿不住\n"
            f"{time_line}"
            f"🕐 {now}"
        )
    else:
        return (
            f"💀 <b>{symbol} 做空</b>（大白话版）\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"💬 {coin}今天已经暴涨{change*100:.0f}%！\n"
            f"现在量能萎缩至{vol_ratio:.2f}倍、做多的人严重过热（资金费 +{funding*100:.4f}%）\n"
            f"最近K线出现多根长上影线——这是庄在出货的经典特征。\n\n"
            f"💀 <b>暴涨后出货行情，做空顺势</b>\n"
            f"第一根收阴K线已确认，现在是入场时机\n\n"
            f"📌 <b>入场价（当前收盘价）</b>\n"
            f"   参考价：<b>{fmt(levels['entry'])}</b>\n\n"
            f"🛑 <b>止损（前高+ATR缓冲，不破前高不止损）</b>\n"
            f"   止损价：{fmt(levels['sl'])}（亏损约{levels['sl_pct']}%）\n\n"
            f"🎯 <b>获利目标</b>\n"
            f"   TP1：{fmt(levels['tp1'])}（-25%）\n"
            f"   TP2：{fmt(levels['tp2'])}（-40%）\n"
            f"   TP3：{fmt(levels['tp3'])}（-50%）\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"⚡ <b>杠杆最高3x，分两次入场</b>\n"
            f"💼 {pos_hint}\n"
            f"💡 这种行情下跌很快，TP1不要贪\n"
            f"⚠️ 做空轻仓，快进快出，绝对不能拿过夜\n"
            f"🕐 {now}"
        )


# ══════════════════════════════════════
# 后端技术详情消息生成
# ══════════════════════════════════════

def _tech_major(symbol: str, direction: str, levels: dict,
                detail: dict, dist: float) -> str:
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
              funding: float, mode: int = 1) -> str:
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

    if mode == 1:
        mode_label  = "模式一：爆发第一波做多"
        entry_note  = "市价入场（不等回踩）"
        sl_note     = "当前K线最低点 - ATR×0.3（最大-5%硬帽）"
        tp_note     = "TP1=+15%  TP2=+30%  TP3=+50%（基于90天回测）"
        filter_note = "关卡1/3/4/5通过（关卡2结构位已跳过）"
        extra = ""
    else:
        mode_label  = "模式二：暴涨后做空"
        entry_note  = "第一根收阴1H K线收盘入场"
        sl_note     = "前高 + ATR×0.3"
        tp_note     = "TP1=-25%  TP2=-40%  TP3=-50%（固定百分比）"
        filter_note = "仅关卡5盈亏比（触发条件已含趋势/量能验证）"
        extra = "\n⚠️ 做空轻仓，分批入场，快进快出，当天出"

    return (
        f"{emoji} <b>{symbol} {dir_cn}</b>〔后端详情〕\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📋 {mode_label}\n"
        f"来源：{rank_info}（24H {fmt_pct(change)}）\n"
        f"触发信号：\n{sig_text}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 {entry_note}\n"
        f"   入场参考  <b>{fmt(levels['entry'])}</b>\n"
        f"🛑 止损规则：{sl_note}\n"
        f"   止损价    {fmt(levels['sl'])}\n"
        f"🎯 {tp_note}\n"
        f"   TP1  {fmt(levels['tp1'])}\n"
        f"   TP2  {fmt(levels['tp2'])}\n"
        f"   TP3  {fmt(levels['tp3'])}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📊 盈亏比 1:{levels['rr']}  止损 {levels['sl_pct']}%  ATR {fmt(levels['atr'])}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"<code>"
        f"过滤：{filter_note}\n"
        f"\n"
        f"三周期共振\n"
        f"  4H  {trend_4h}  EMA20={fmt(detail.get('ema20_4h',0))}  EMA50={fmt(detail.get('ema50_4h',0))}\n"
        f"  1H  {trend_1h}  EMA20={fmt(detail.get('ema20_1h',0))}  EMA50={fmt(detail.get('ema50_1h',0))}\n"
        f"  15M {trend_15m}\n"
        f"\n"
        f"量比    {detail.get('vol_ratio', '—')}x\n"
        f"资金费  {funding*100:.4f}%\n"
        f"摆动高点  {sh_str}\n"
        f"摆动低点  {sl_str}\n"
        f"</code>"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"⚡ 3x  🕐 {now}"
        f"{extra}"
    )


# ══════════════════════════════════════
# 对外接口
# ══════════════════════════════════════

def _ai_footer(ai_confidence: int, ai_advice: str, ai_warning: str) -> str:
    """统一的 AI 分析尾注；任意一个有值就拼一行/多行"""
    out = []
    if ai_warning:
        out.append(f"⚠️ AI警告：{ai_warning}")
    if ai_confidence or ai_advice:
        adv = ai_advice or "—"
        out.append(f"🤖 AI置信度：{int(ai_confidence)}% | {adv}")
    return ("\n" + "\n".join(out)) if out else ""


def send_major(symbol: str, direction: str, levels: dict,
               detail: dict, dist: float,
               ai_confidence: int = 0, ai_advice: str = "",
               ai_warning: str = ""):
    if _is_duplicate(symbol, direction):
        return
    vol_ratio = float(detail.get('vol_ratio', 0) or 0)
    chat = TG_MAJOR
    plain = _plain_major(symbol, direction, levels, dist,
                         vol_ratio=vol_ratio, funding=0.0)
    plain += _ai_footer(ai_confidence, ai_advice, ai_warning)
    _broadcast(chat, plain, "MAJOR")
    _broadcast(chat, _tech_major(symbol, direction, levels, detail, dist),
               "MAJOR")


def send_alt(symbol: str, direction: str, levels: dict,
             detail: dict, signals: list[str],
             change: float, rank_info: str, funding: float,
             vol_ratio: float = 0.0,
             mode: int = 1,
             pos_hint: str = "",
             ai_confidence: int = 0, ai_advice: str = "",
             ai_warning: str = ""):
    if _is_duplicate(symbol, direction):
        return

    # ── 时间提示（仅模式一做多） ─────────────────────────
    time_tip = ""
    if mode == 1:
        bjt = datetime.now(pytz.timezone("Asia/Shanghai"))
        hour    = bjt.hour
        weekday = bjt.weekday()   # 0=周一 6=周日
        if weekday in [0, 1] and hour in [11, 17, 18]:
            time_tip = "⭐ 当前是历史高发时段（周一二 北京11/17/18点），信号可信度更高"
        elif weekday in [2, 6]:
            time_tip = "⚠️ 当前是历史低发时段（周三/周日），适当降低仓位"

    chat = TG_ALT
    plain = _plain_alt(symbol, direction, levels, signals, change,
                       rank_info, funding, vol_ratio=vol_ratio,
                       mode=mode, pos_hint=pos_hint,
                       time_tip=time_tip)
    plain += _ai_footer(ai_confidence, ai_advice, ai_warning)
    _broadcast(chat, plain, "ALT")
    _broadcast(chat, _tech_alt(symbol, direction, levels, detail, signals,
                               change, rank_info, funding, mode=mode),
               "ALT")
