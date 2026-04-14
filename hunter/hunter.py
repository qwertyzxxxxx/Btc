"""
hunter.py — 信号生成主逻辑
主流：EMA20回踩策略（多空都做）
山寨：爆拉做多 / 暴涨顶部做空（量能+资金费驱动）
"""
import ta
import time
import logging
from datetime import datetime, date

import tracker as _tracker

from data      import get_df, get_funding, get_24h_change, get_alt_symbols
from structure import get_ema, get_atr, calc_levels
from filter    import is_high_confidence
from notifier  import send_major, send_alt
from config    import (
    MAJOR_SYMBOLS, ALT_TOP_N,
    MAJOR_LEVERAGE, ALT_LEVERAGE,
    COOLDOWN_MAJOR_H, COOLDOWN_ALT_H,
    MAX_MAJOR_DAY, MAX_ALT_DAY,
    ALT_VOL_RATIO, ALT_FUNDING_LOW,
    ALT_SURGE_MIN, ALT_VOL_SHRINK, ALT_FUNDING_HIGH,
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
    """每天零点重置计数"""
    today = date.today()
    if _day_count["date"] != today:
        _day_count.update({"date": today, "major": 0, "alt": 0})
        log.info("🌅 新的一天，计数重置")


def _in_cooldown(symbol: str, direction: str, hours: float) -> bool:
    """检查该币种该方向是否在冷却期内"""
    key  = f"{symbol}_{direction}"
    last = _cooldown.get(key)
    if not last:
        return False
    return (datetime.now() - last).total_seconds() / 3600 < hours


def _mark_sent(symbol: str, direction: str):
    """记录推送时间，用于冷却管理"""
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

    # 综合判断方向
    direction = None
    if uptrend and bullish:
        direction = "LONG"
    elif downtrend and bearish:
        direction = "SHORT"
    else:
        return

    # 冷却检查
    if _in_cooldown(symbol, direction, COOLDOWN_MAJOR_H):
        log.debug(f"[{symbol}] {direction} 冷却中，跳过")
        return

    # 每日上限
    if _day_count["major"] >= MAX_MAJOR_DAY:
        log.debug(f"[主流] 今日已达上限({MAX_MAJOR_DAY}个)")
        return

    # 计算结构点位（用1H K线）
    levels = calc_levels(df, direction)
    if levels is None:
        log.debug(f"[{symbol}] 结构点位计算失败（摆动点不足）")
        return

    # 五关过滤
    passed, reason, detail = is_high_confidence(symbol, direction, levels, "MAJOR")
    if not passed:
        log.info(f"[{symbol}] 主流信号丢弃：{reason}")
        _stats["discards"] += 1
        return

    # 推送（两条消息）
    send_major(symbol, direction, levels, detail, dist)
    _tracker.save_signal(symbol, direction, levels, reason="主流EMA20回踩")
    _stats["signals"] += 1
    _mark_sent(symbol, direction)
    _day_count["major"] += 1
    log.info(f"✅ 主流推送：{symbol} {direction}  盈亏比1:{levels['rr']}  止损{levels['sl_pct']}%")


# ══════════════════════════════════════
# 山寨信号：量能+资金费驱动
# ══════════════════════════════════════

def scan_alt(symbol: str, change: float, rank_info: str):
    """
    做多（满足≥2个）：
      - 量比 ≥ 5倍 且 K线收阳
      - 资金费 < -0.05%（空头严重过热，等轧空）

    做空（三个必须全中）：
      - 24H涨幅 > 50%（涨太多了）
      - 当前量 < 均量60%（量在萎缩，无力继续）
      - 资金费 > +0.10%（多头严重过热，等回调）

    → 计算结构点位 → 五关过滤 → 推两条Telegram消息
    """
    df = get_df(symbol, "1h", 25)
    if df is None or len(df) < 22:
        return

    last    = df.iloc[-1]
    vol_now = float(last["volume"])
    vol_avg = float(df["volume"].iloc[-21:-1].mean())
    ratio   = vol_now / vol_avg if vol_avg > 0 else 0
    fr      = get_funding(symbol)

    # ── 做多：A / B / C 三个独立条件，任意2个满足触发 ──────
    # A: 量比 > 3x（不管阳阴，量爆就是主力进场）
    # B: 当前K线收阳（价格动能确认）
    # C: 资金费 < -0.05%（空头严重过热，轧空前兆）
    cond_a = ratio >= ALT_VOL_RATIO
    cond_b = float(last["close"]) > float(last["open"])
    cond_c = fr < ALT_FUNDING_LOW

    long_reasons: list[str] = []
    if cond_a: long_reasons.append(f"📊 量比 {ratio:.1f}x 爆量进场")
    if cond_b: long_reasons.append("🕯 K线收阳确认")
    if cond_c: long_reasons.append(f"💰 资金费 {fr*100:.4f}% 空头过热→轧空")

    # ── 做空：X + Y 同时满足即触发（Z 可选加强）──────────
    # X: 24H涨幅 > 80%（暴涨过热）
    # Y: 量比 < 0.6（量能萎缩，无力续涨）
    # Z: 资金费 > +0.05%（多头偏热，加速回调）
    cond_x = change > ALT_SURGE_MIN
    cond_y = ratio < ALT_VOL_SHRINK
    cond_z = fr > ALT_FUNDING_HIGH

    short_reasons: list[str] = []
    if cond_x: short_reasons.append(f"📉 24H涨{change*100:.0f}% 暴涨过热")
    if cond_y: short_reasons.append(f"📉 量能萎缩至 {ratio:.2f}x 无力续涨")
    if cond_z: short_reasons.append(f"💸 资金费 +{fr*100:.4f}% 多头偏热")

    # ── 决策 ──────────────────────────────────────
    long_hit  = sum([cond_a, cond_b, cond_c])
    short_hit = sum([cond_x, cond_y, cond_z])

    if long_hit >= 2:
        direction = "LONG"
        signals   = long_reasons
    elif cond_x and cond_y:        # X+Y 必须同时满足（Z 可选）
        direction = "SHORT"
        signals   = short_reasons
    else:
        # 预过滤日志：显示每个条件状态
        long_ok  = (f"A量{ratio:.1f}x{'✅' if cond_a else '❌'} "
                    f"B阳{'✅' if cond_b else '❌'} "
                    f"C资金{fr*100:.4f}%{'✅' if cond_c else '❌'}"
                    f"（{long_hit}/3）")
        short_ok = (f"X涨{change*100:.0f}%{'✅' if cond_x else '❌'} "
                    f"Y量{ratio:.2f}x{'✅' if cond_y else '❌'} "
                    f"Z资金{fr*100:.4f}%{'✅' if cond_z else '❌'}"
                    f"（{short_hit}/3）")
        log.info(f"[{symbol}] 预过滤跳过 | 多：{long_ok} | 空：{short_ok}")
        return

    # 冷却检查
    if _in_cooldown(symbol, direction, COOLDOWN_ALT_H):
        log.debug(f"[{symbol}] {direction} 冷却中，跳过")
        return

    # 每日上限
    if _day_count["alt"] >= MAX_ALT_DAY:
        log.debug(f"[山寨] 今日已达上限({MAX_ALT_DAY}个)")
        return

    # 计算结构点位（用100根1H K线确保摆动点足够）
    df_levels = get_df(symbol, "1h", 100)
    if df_levels is None:
        return
    levels = calc_levels(df_levels, direction)
    if levels is None:
        log.debug(f"[{symbol}] 结构点位计算失败（摆动点不足）")
        return

    # 五关过滤
    passed, reason, detail = is_high_confidence(symbol, direction, levels, "ALT")
    if not passed:
        log.info(f"[{symbol}] 山寨信号丢弃：{reason}")
        _stats["discards"] += 1
        return

    # 推送（两条消息）
    send_alt(symbol, direction, levels, detail, signals, change, rank_info, fr,
             vol_ratio=ratio)
    _tracker.save_signal(symbol, direction, levels,
                         reason=f"山寨{'做多爆量' if direction=='LONG' else '做空暴涨'}")
    _stats["signals"] += 1
    _mark_sent(symbol, direction)
    _day_count["alt"] += 1
    log.info(f"✅ 山寨推送：{symbol} {direction}  盈亏比1:{levels['rr']}  止损{levels['sl_pct']}%")


# ══════════════════════════════════════
# 主扫描入口（每5分钟调用一次）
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

    # 主流扫描
    for symbol in MAJOR_SYMBOLS:
        try:
            scan_major(symbol)
        except Exception as e:
            log.error(f"[{symbol}] 主流扫描异常: {e}")
        time.sleep(1)

    # 山寨榜单（实时抓取）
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
