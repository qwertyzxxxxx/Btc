"""
structure.py — K线结构计算
找摆动高低点，计算入场/止损/止盈
不用固定百分比，全部基于市场结构
"""
import ta
import numpy as np
import logging

log = logging.getLogger(__name__)


def get_ema(df, period: int):
    """计算EMA，返回Series"""
    return ta.trend.EMAIndicator(df["close"], window=period).ema_indicator()


def get_atr(df, period: int = 14) -> float:
    """计算ATR（平均真实范围），用于微调止损"""
    try:
        val = ta.volatility.AverageTrueRange(
            df["high"], df["low"], df["close"], window=period
        ).average_true_range().iloc[-1]
        return float(val) if val > 0 else float(df["close"].iloc[-1]) * 0.02
    except Exception:
        return float(df["close"].iloc[-1]) * 0.02


def _merge_nearby(points: list[dict], atr: float,
                  merge_ratio: float = 0.5) -> list[dict]:
    """
    合并价格过于接近的摆动点（距离 < ATR * merge_ratio 视为同一区域）。
    保留每个簇中时间最近的那个点（index最大）。

    points 已按 index 从大到小排序（最近优先）。
    """
    if not points or atr <= 0:
        return points

    threshold = atr * merge_ratio
    merged: list[dict] = []

    for p in points:
        # 检查是否已有相近的代表点
        too_close = False
        for m in merged:
            if abs(p["price"] - m["price"]) < threshold:
                too_close = True
                break
        if not too_close:
            merged.append(p)

    return merged


def find_swings(df, left: int = 2, right: int = 2) -> tuple[list, list]:
    """
    找摆动高低点（swing high/low）
    摆动高点：该K线high比左右各N根都高
    摆动低点：该K线low 比左右各N根都低

    返回 (highs, lows)，每个是 [{price, index}, ...]，从近到远。
    价格太相近的摆动点会被合并（防止 TP1/TP2/TP3 几乎相同）。
    """
    raw_highs: list[dict] = []
    raw_lows:  list[dict] = []
    n = len(df)

    for i in range(left, n - right):
        h = df["high"].iloc[i]
        l = df["low"].iloc[i]

        if (all(h > df["high"].iloc[i - j] for j in range(1, left + 1)) and
                all(h > df["high"].iloc[i + j] for j in range(1, right + 1))):
            raw_highs.append({"price": float(h), "index": i})

        if (all(l < df["low"].iloc[i - j] for j in range(1, left + 1)) and
                all(l < df["low"].iloc[i + j] for j in range(1, right + 1))):
            raw_lows.append({"price": float(l), "index": i})

    # 从近到远排序
    raw_highs = sorted(raw_highs, key=lambda x: x["index"], reverse=True)
    raw_lows  = sorted(raw_lows,  key=lambda x: x["index"], reverse=True)

    # 合并距离太近的点（用ATR作为合并门槛）
    try:
        atr = get_atr(df)
    except Exception:
        atr = 0.0

    highs = _merge_nearby(raw_highs, atr)[:5]  # 保留最多5个独立结构位备用
    lows  = _merge_nearby(raw_lows,  atr)[:5]

    return highs, lows


def calc_levels(df, direction: str) -> dict | None:
    """
    根据方向计算入场/止损/止盈点位（全部基于K线摆动结构）

    做多：
      挂单 = 最近摆动低点（在支撑位等回踩）
      止损 = 次近摆动低点 - ATR×0.3（破了结构就错了）
      TP1  = 最近摆动高点（价格最低，最容易先到）
      TP2  = 次近独立摆动高点；若不足则等距外推 TP1+(TP1-entry)
      TP3  = 第三个独立高点；若不足则等距外推 TP1+(TP1-entry)*2

    做空：
      挂单 = 最近摆动高点（在阻力位等反弹）
      止损 = 次近摆动高点 + ATR×0.3
      TP1  = 最近摆动低点（价格最高，最容易先到）
      TP2  = 次近独立摆动低点；若不足则等距外推
      TP3  = 第三个；若不足则等距外推
    """
    highs, lows = find_swings(df)

    if len(highs) < 2 or len(lows) < 2:
        log.debug("摆动点不足，无法计算结构点位")
        return None

    atr = get_atr(df)

    if direction == "LONG":
        entry = lows[0]["price"]
        sl    = lows[1]["price"] - atr * 0.3

        # TP候选：从价格低到高排列（TP1最近，TP3最远）
        h_prices = sorted(h["price"] for h in highs)

        tp1 = h_prices[0]
        step = tp1 - entry  # 每级等距步长（兜底用）

        if len(h_prices) >= 2 and abs(h_prices[1] - tp1) > atr * 0.5:
            tp2 = h_prices[1]
        else:
            tp2 = tp1 + step

        if len(h_prices) >= 3 and abs(h_prices[2] - tp2) > atr * 0.5:
            tp3 = h_prices[2]
        else:
            tp3 = tp1 + step * 2

    else:  # SHORT
        entry = highs[0]["price"]
        sl    = highs[1]["price"] + atr * 0.3

        # TP候选：从价格高到低排列（TP1最近，TP3最远）
        l_prices = sorted((l["price"] for l in lows), reverse=True)

        tp1 = l_prices[0]
        step = entry - tp1  # 每级等距步长（兜底用）

        if len(l_prices) >= 2 and abs(l_prices[1] - tp1) > atr * 0.5:
            tp2 = l_prices[1]
        else:
            tp2 = tp1 - step

        if len(l_prices) >= 3 and abs(l_prices[2] - tp2) > atr * 0.5:
            tp3 = l_prices[2]
        else:
            tp3 = tp1 - step * 2

    # 基础校验
    if entry <= 0 or sl <= 0 or tp1 <= 0:
        return None

    risk = abs(entry - sl)
    if risk <= 0:
        return None

    rr     = round(abs(tp1 - entry) / risk, 2)
    sl_pct = round(risk / entry * 100, 2)

    return {
        "entry":  entry,
        "sl":     sl,
        "tp1":    tp1,
        "tp2":    tp2,
        "tp3":    tp3,
        "rr":     rr,
        "sl_pct": sl_pct,
        "atr":    atr,
    }
