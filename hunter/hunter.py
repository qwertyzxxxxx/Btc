"""
hunter.py — 信号生成主逻辑
主流：EMA20回踩策略（多空都做）
山寨：
  模式一：爆发第一波做多（量爆+阳线+早期+资金费未过热）
  模式二：暴涨后做空（暴涨+量缩+资金费过热+长上影线）
"""
import ta
import time
import logging
from datetime import datetime, date

import tracker as _tracker

from data      import get_df, get_funding, get_alt_symbols
from structure import get_ema, get_atr, find_swings
from filter    import is_high_confidence
from notifier  import send_major, send_alt
from ai_analyst import AIAnalyst

_ai = AIAnalyst()
from config    import (
    MAJOR_SYMBOLS, ALT_TOP_N,
    MAJOR_LEVERAGE, ALT_LEVERAGE,
    COOLDOWN_MAJOR_H, COOLDOWN_ALT_H,
    MAX_MAJOR_DAY, MAX_ALT_DAY,
    ALT_M1_VOL_MIN, ALT_M1_CHANGE_MAX, ALT_M1_FUND_MAX,
    ALT_M2_CHANGE_MIN, ALT_M2_VOL_MAX, ALT_M2_FUND_MIN, ALT_M2_SHADOW_RATIO,
    ALT_RR_MIN,
    ALT_PUMP_TP1, ALT_PUMP_TP2, ALT_PUMP_TP3, ALT_PUMP_SL,
)

log = logging.getLogger(__name__)

# ══════════════════════════════════════
# 状态管理（内存）
# ══════════════════════════════════════
_cooldown:  dict[str, datetime] = {}
_day_count: dict                = {"date": None, "major": 0, "alt": 0}

# 心跳统计（每4小时由main.py读取并重置）
_stats: dict[str, int] = {"signals": 0, "discards": 0}


def get_and_reset_stats() -> dict[str, int]:
    """获取过去4小时的推送/丢弃统计，并重置计数"""
    result = dict(_stats)
    _stats["signals"]  = 0
    _stats["discards"] = 0
    return result


def _reset_daily():
    today = date.today()
    if _day_count["date"] != today:
        _day_count.update({"date": today, "major": 0, "alt": 0})
        log.info("🌅 新的一天，计数重置")


def _in_cooldown(symbol: str, direction: str, hours: float) -> bool:
    key  = f"{symbol}_{direction}"
    last = _cooldown.get(key)
    if not last:
        return False
    return (datetime.now() - last).total_seconds() / 3600 < hours


def _mark_sent(symbol: str, direction: str):
    _cooldown[f"{symbol}_{direction}"] = datetime.now()


# ══════════════════════════════════════
# 主流信号：EMA20回踩策略
# ══════════════════════════════════════

def scan_major(symbol: str):
    """
    三条件全满足才触发：
    1. 4H趋势（EMA20/50判断多空）
    2. 1H价格回踩到EMA20附近（1%以内）
    3. 最后一根K线实体确认（阳/阴，≥ATR×0.3）
    → 计算结构点位 → 五关过滤 → 推两条Telegram消息
    """
    df = get_df(symbol, "1h", 100)
    if df is None or len(df) < 55:
        return

    ema20   = get_ema(df, 20)
    ema50   = get_ema(df, 50)
    atr     = get_atr(df)
    last    = df.iloc[-1]
    price   = float(last["close"])

    e20 = float(ema20.iloc[-1])
    e50 = float(ema50.iloc[-1])

    uptrend   = e20 > e50
    downtrend = e20 < e50

    # 条件2：回踩到EMA20（1%以内）
    dist = abs(price - e20) / e20
    if dist > 0.01:
        return

    # 条件3：K线实体确认（排除十字星）
    body = abs(float(last["close"]) - float(last["open"]))
    if body < atr * 0.3:
        return

    bullish = float(last["close"]) > float(last["open"])
    bearish = float(last["close"]) < float(last["open"])

    direction = None
    if uptrend and bullish:
        direction = "LONG"
    elif downtrend and bearish:
        direction = "SHORT"
    else:
        return

    if _in_cooldown(symbol, direction, COOLDOWN_MAJOR_H):
        log.debug(f"[{symbol}] {direction} 冷却中，跳过")
        return

    if _day_count["major"] >= MAX_MAJOR_DAY:
        log.debug(f"[主流] 今日已达上限({MAX_MAJOR_DAY}个)")
        return

    from structure import calc_levels
    levels = calc_levels(df, direction)
    if levels is None:
        log.debug(f"[{symbol}] 结构点位计算失败（摆动点不足）")
        return

    passed, reason, detail = is_high_confidence(symbol, direction, levels, "MAJOR")
    if not passed:
        log.info(f"[{symbol}] 主流信号丢弃：{reason}")
        _stats["discards"] += 1
        return

    # ── AI 信号质量判断（不可用时回落默认放行） ───────────
    ai_kwargs = {}
    try:
        history = _tracker.get_stats_by_type("MAJOR_EMA")
        sig_data = {
            "symbol": symbol, "direction": direction,
            "entry": levels.get("entry"), "sl": levels.get("sl"),
            "tp1": levels.get("tp1"), "rr": levels.get("rr"),
            "sl_pct": levels.get("sl_pct"),
            "ema_dist_pct": round(dist * 100, 3),
            "signal_mode": "MAJOR_EMA",
        }
        ai_res = _ai.judge_signal(sig_data, history)
        ai_warn = ""
        ai_adv  = ai_res.get("position_advice", "")
        if (not ai_res.get("approved", True)) and int(ai_res.get("confidence", 0)) > 80:
            ai_warn = ai_res.get("reason", "")
            ai_adv  = "观望"
        ai_kwargs = {
            "ai_confidence": int(ai_res.get("confidence", 0)),
            "ai_advice":     ai_adv,
            "ai_warning":    ai_warn,
        }
    except Exception as e:
        log.warning(f"[ai] 主流信号判断失败（不阻断）: {e}")

    send_major(symbol, direction, levels, detail, dist, **ai_kwargs)
    _tracker.save_signal(
        symbol, direction, levels,
        reason="主流EMA20回踩",
        signal_mode="MAJOR_EMA",
        trigger_count=5,   # 主流必须五关全过
    )
    _stats["signals"] += 1
    _mark_sent(symbol, direction)
    _day_count["major"] += 1
    log.info(f"✅ 主流推送：{symbol} {direction}  盈亏比1:{levels['rr']}  止损{levels['sl_pct']}%")


# ══════════════════════════════════════
# 山寨辅助：上影线检测
# ══════════════════════════════════════

def _has_upper_shadow(df, n: int = 3, ratio: float = None) -> bool:
    """
    最近 n 根已完成K线，至少有1根上影线长度 > 实体长度 × ratio
    上影线 = high - max(open, close)
    """
    if ratio is None:
        ratio = ALT_M2_SHADOW_RATIO
    recent = df.iloc[-(n + 1):-1]   # 不含正在形成中的K线
    for _, row in recent.iterrows():
        o = float(row["open"])
        c = float(row["close"])
        h = float(row["high"])
        body         = abs(c - o)
        upper_shadow = h - max(o, c)
        if body > 0 and upper_shadow > body * ratio:
            return True
    return False


# ══════════════════════════════════════
# 山寨信号：两种模式
# ══════════════════════════════════════

def scan_alt(symbol: str, change: float, rank_info: str):
    """
    模式一（爆发第一波做多）— 全部满足才触发：
      量比>8 + 当前K线收阳 + 24H涨幅<30% + 资金费<+0.05%
      入场：市价入场（当前收盘价）
      止损：当前K线最低点 - ATR*0.3
      止盈：TP1=+20%，TP2=+35%，TP3=+50%

    模式二（暴涨后做空）— 全部满足才触发：
      24H涨>100% + 量比<0.5 + 资金费>+0.08% + 最近3根1H有长上影线
      触发条件：等第一根收阴的1H K线收盘
      入场：当前K线收盘价（已确认收阴）
      止损：最近摆动高点 + ATR*0.3
      止盈：TP1=-25%，TP2=-40%，TP3=-50%
    """
    # ── 黑名单跳过（连亏3次的币暂停24h）────────────────
    try:
        from learner import is_blacklisted
        if is_blacklisted(symbol):
            log.debug(f"[{symbol}] 在黑名单中，跳过")
            return
    except Exception:
        pass

    df = get_df(symbol, "1h", 25)
    if df is None or len(df) < 22:
        return

    last    = df.iloc[-1]
    vol_now = float(last["volume"])
    vol_avg = float(df["volume"].iloc[-21:-1].mean())
    ratio   = vol_now / vol_avg if vol_avg > 0 else 0
    fr      = get_funding(symbol)
    price   = float(last["close"])
    atr     = get_atr(df)
    bullish = price > float(last["open"])
    bearish = price < float(last["open"])

    # ── 模式一：爆发第一波做多 ──────────────────────────────
    m1_vol   = ratio > ALT_M1_VOL_MIN          # 量比 > 8倍
    m1_bull  = bullish                          # 当前K线收阳
    m1_early = change < ALT_M1_CHANGE_MAX       # 24H涨幅 < 30%
    m1_fund  = fr < ALT_M1_FUND_MAX             # 资金费 < +0.05%
    mode1_ok = m1_vol and m1_bull and m1_early and m1_fund

    # ── 模式二：暴涨后做空 ──────────────────────────────────
    m2_surge  = change > ALT_M2_CHANGE_MIN          # 24H涨 > 100%
    m2_shrink = ratio  < ALT_M2_VOL_MAX             # 量比 < 0.5
    m2_fund   = fr     > ALT_M2_FUND_MIN            # 资金费 > +0.08%
    m2_shadow = _has_upper_shadow(df)               # 最近3根有长上影线
    m2_bear   = bearish                             # 当前K线收阴（等确认）
    mode2_ok  = m2_surge and m2_shrink and m2_fund and m2_shadow and m2_bear

    # ── 决策 ──────────────────────────────────────────────
    if mode1_ok:
        direction = "LONG"
        mode      = 1
        signals   = [
            f"📊 量比 {ratio:.1f}x（>8x 真正爆量）",
            f"🕯 K线收阳确认动能",
            f"📈 24H涨幅 {change*100:.1f}%（<30% 仍在早期）",
            f"💰 资金费 {fr*100:.4f}%（<+0.05% 多头未过热）",
        ]
    elif mode2_ok:
        direction = "SHORT"
        mode      = 2
        conds_met = sum([m2_surge, m2_shrink, m2_fund, m2_shadow])
        signals   = [
            f"📉 24H涨幅 {change*100:.0f}%（>100% 真正暴涨）",
            f"📊 量比 {ratio:.2f}x（<0.5 量能明显萎缩）",
            f"💸 资金费 +{fr*100:.4f}%（>+0.08% 多头过热在付钱）",
            f"🕯 最近3根1H出现长上影线（实体{ALT_M2_SHADOW_RATIO}倍）",
            f"🔴 当前K线收阴，空头确认",
        ]
    else:
        # 预过滤日志
        m1_ok = (
            f"量{ratio:.1f}x{'✅' if m1_vol else '❌'} "
            f"阳{'✅' if m1_bull else '❌'} "
            f"涨{change*100:.0f}%{'✅' if m1_early else '❌'} "
            f"费{fr*100:.4f}%{'✅' if m1_fund else '❌'}"
        )
        m2_ok_str = (
            f"涨{change*100:.0f}%{'✅' if m2_surge else '❌'} "
            f"量{ratio:.2f}x{'✅' if m2_shrink else '❌'} "
            f"费{fr*100:.4f}%{'✅' if m2_fund else '❌'} "
            f"影{'✅' if m2_shadow else '❌'} "
            f"阴{'✅' if m2_bear else '❌'}"
        )
        log.info(f"[{symbol}] 预过滤跳过 | 模式一：{m1_ok} | 模式二：{m2_ok_str}")
        return

    # ── 冷却 & 每日上限 ───────────────────────────────────
    if _in_cooldown(symbol, direction, COOLDOWN_ALT_H):
        log.debug(f"[{symbol}] {direction} 冷却中，跳过")
        return

    if _day_count["alt"] >= MAX_ALT_DAY:
        log.debug(f"[山寨] 今日已达上限({MAX_ALT_DAY}个)")
        return

    # ── 计算点位 ──────────────────────────────────────────
    if mode == 1:
        # 市价入场，止损=当前K线最低点-ATR*0.3，TP百分比固定（基于回测数据）
        entry  = price
        sl     = float(last["low"]) - atr * 0.3
        sl     = max(sl, entry * (1 - ALT_PUMP_SL))   # 止损硬帽：最大亏5%
        tp1    = entry * (1 + ALT_PUMP_TP1)
        tp2    = entry * (1 + ALT_PUMP_TP2)
        tp3    = entry * (1 + ALT_PUMP_TP3)
    else:
        # 入场=当前收盘价，止损=近期摆动高点+ATR*0.3，TP百分比固定
        df_100 = get_df(symbol, "1h", 100)
        highs, _ = find_swings(df_100 if df_100 is not None else df)
        if highs:
            recent_high = highs[0]["price"]
        else:
            # 找不到摆动高点时用近20根K线最高价兜底
            recent_high = float(df["high"].iloc[-20:].max())
        entry = price
        sl    = recent_high + atr * 0.3
        tp1   = entry * 0.75
        tp2   = entry * 0.60
        tp3   = entry * 0.50

    risk = abs(entry - sl)
    if risk <= 0 or entry <= 0:
        log.debug(f"[{symbol}] 点位计算异常，跳过")
        return

    rr     = round(abs(tp1 - entry) / risk, 2)
    sl_pct = round(risk / entry * 100, 2)

    levels = {
        "entry":  entry,
        "sl":     sl,
        "tp1":    tp1,
        "tp2":    tp2,
        "tp3":    tp3,
        "rr":     rr,
        "sl_pct": sl_pct,
        "atr":    atr,
    }

    # ── 仓位建议 ──────────────────────────────────────────
    if mode == 1:
        if ratio > 15:
            pos_hint = f"💎 可以上15%仓位（量比{ratio:.1f}x 超15倍爆量）"
        else:
            pos_hint = f"🟡 轻仓5-10%（量比{ratio:.1f}x，8-15倍区间）"
    else:
        conds_met = sum([m2_surge, m2_shrink, m2_fund, m2_shadow])
        if conds_met >= 4:
            pos_hint = "🟢 标准仓位10%（四条件全中）"
        else:
            pos_hint = "🟡 轻仓5%（三条件，减半仓）"

    # ── 五关过滤 ──────────────────────────────────────────
    # 模式一：关卡1/3/4/5（跳过关卡2结构位）
    # 模式二：仅关卡5盈亏比（趋势/量能已由触发逻辑自保证）
    sym_type = "ALT_MODE1" if mode == 1 else "ALT_MODE2"
    passed, reason, detail = is_high_confidence(symbol, direction, levels, sym_type)
    if not passed:
        log.info(f"[{symbol}] 山寨模式{mode}信号丢弃：{reason}")
        _stats["discards"] += 1
        return

    # ── AI 信号质量判断（不可用时回落默认放行） ───────────
    sig_mode = "ALT_PUMP" if mode == 1 else "ALT_DUMP"
    ai_kwargs = {}
    try:
        history = _tracker.get_stats_by_type(sig_mode)
        sig_data = {
            "symbol": symbol, "direction": direction,
            "entry": levels.get("entry"), "sl": levels.get("sl"),
            "tp1": levels.get("tp1"), "rr": levels.get("rr"),
            "sl_pct": levels.get("sl_pct"),
            "change_24h_pct": round(change, 2),
            "vol_ratio": round(ratio, 2),
            "funding_rate": fr,
            "trigger_count": len(signals),
            "signal_mode": sig_mode,
        }
        ai_res = _ai.judge_signal(sig_data, history)
        ai_warn = ""
        ai_adv  = ai_res.get("position_advice", "")
        if (not ai_res.get("approved", True)) and int(ai_res.get("confidence", 0)) > 80:
            ai_warn = ai_res.get("reason", "")
            ai_adv  = "观望"
        ai_kwargs = {
            "ai_confidence": int(ai_res.get("confidence", 0)),
            "ai_advice":     ai_adv,
            "ai_warning":    ai_warn,
        }
    except Exception as e:
        log.warning(f"[ai] 山寨信号判断失败（不阻断）: {e}")

    # ── 推送 ─────────────────────────────────────────────
    send_alt(symbol, direction, levels, detail, signals, change, rank_info, fr,
             vol_ratio=ratio, mode=mode, pos_hint=pos_hint, **ai_kwargs)
    _tracker.save_signal(
        symbol, direction, levels,
        reason=f"山寨模式{'一爆发做多' if mode == 1 else '二暴涨做空'}",
        signal_mode=sig_mode,
        trigger_count=len(signals),
    )
    _stats["signals"] += 1
    _mark_sent(symbol, direction)
    _day_count["alt"] += 1
    log.info(
        f"✅ 山寨模式{mode}推送：{symbol} {direction}  "
        f"量比{ratio:.1f}x  盈亏比1:{rr}  止损{sl_pct}%"
    )


# ══════════════════════════════════════
# 主扫描入口（每10分钟调用一次）
# ══════════════════════════════════════

def scan_all():
    """
    完整扫描一轮：
    1. 先扫3个主流币
    2. 抓实时涨跌榜，扫山寨
    """
    _reset_daily()
    log.info(
        f"{'─'*50}\n"
        f"扫描开始 {datetime.now().strftime('%H:%M:%S')} | "
        f"今日主流{_day_count['major']}个 山寨{_day_count['alt']}个"
    )

    for symbol in MAJOR_SYMBOLS:
        try:
            scan_major(symbol)
        except Exception as e:
            log.error(f"[{symbol}] 主流扫描异常: {e}")
        time.sleep(1)

    alt_list = get_alt_symbols(ALT_TOP_N)

    for sym, chg, rank in alt_list:
        try:
            rank_str = (
                f"涨榜第{rank}名（{chg*100:+.1f}%）" if rank > 0
                else f"跌榜第{abs(rank)}名（{chg*100:+.1f}%）"
            )
            scan_alt(sym, chg, rank_str)
        except Exception as e:
            log.error(f"[{sym}] 山寨扫描异常: {e}")
        time.sleep(0.5)

    log.info("本轮扫描完成")
