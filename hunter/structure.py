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


def find_swings(df, left: int = 2, right: int = 2) -> tuple[list, list]:
    """
    找摆动高低点（swing high/low）
    摆动高点：该K线high比左右各N根都高
    摆动低点：该K线low 比左右各N根都低

    返回 (highs, lows)，每个是 [{price, index}, ...]，从近到远
    """
    highs: list[dict] = []
    lows:  list[dict] = []
    n = len(df)

    for i in range(left, n - right):
        h = df["high"].iloc[i]
        l = df["low"].iloc[i]

        # 摆动高点
        if (all(h > df["high"].iloc[i - j] for j in range(1, left + 1)) and
                all(h > df["high"].iloc[i + j] for j in range(1, right + 1))):
            highs.append({"price": float(h), "index": i})

        # 摆动低点
        if (all(l < df["low"].iloc[i - j] for j in range(1, left + 1)) and
                all(l < df["low"].iloc[i + j] for j in range(1, right + 1))):
            lows.append({"price": float(l), "index": i})

    # 从近到远排序，只取最近3个
    highs = sorted(highs, key=lambda x: x["index"], reverse=True)[:3]
    lows  = sorted(lows,  key=lambda x: x["index"], reverse=True)[:3]

    return highs, lows


def calc_levels(df, direction: str) -> dict | None:
    """
    根据方向计算入场/止损/止盈点位（全部基于K线摆动结构）

    做多：
      挂单 = 最近摆动低点（在支撑位等回踩）
      止损 = 次近摆动低点 - ATR×0.3（破了结构就错了）
      TP1  = 最近摆动高点
      TP2  = 次近摆动高点
      TP3  = TP2 + (TP2 - TP1)（等距外推）

    做空：
      挂单 = 最近摆动高点（在阻力位等反弹）
      止损 = 次近摆动高点 + ATR×0.3
      TP1  = 最近摆动低点
      TP2  = 次近摆动低点
      TP3  = TP2 - (TP1 - TP2)
    """
    highs, lows = find_swings(df)

    # 至少需要2个高点和2个低点
    if len(highs) < 2 or len(lows) < 2:
        log.debug("摆动点不足，无法计算结构点位")
        return None

    atr = get_atr(df)

    if direction == "LONG":
        # 入场/止损：用时间最近的摆动低点（支撑位）
        entry = lows[0]["price"]
        sl    = lows[1]["price"] - atr * 0.3

        # TP：从低到高排列（TP1最容易先到，TP3最远）
        h_prices = sorted(h["price"] for h in highs)   # 价格升序
        tp1 = h_prices[0]
        tp2 = h_prices[1] if len(h_prices) >= 2 else tp1 + (tp1 - entry)
        tp3 = h_prices[2] if len(h_prices) >= 3 else tp2 + (tp2 - tp1)

    else:  # SHORT
        # 入场/止损：用时间最近的摆动高点（阻力位）
        entry = highs[0]["price"]
        sl    = highs[1]["price"] + atr * 0.3

        # TP：从高到低排列（TP1最近最容易到，TP3最低）
        l_prices = sorted((l["price"] for l in lows), reverse=True)  # 价格降序
        tp1 = l_prices[0]
        tp2 = l_prices[1] if len(l_prices) >= 2 else tp1 - (entry - tp1)
        tp3 = l_prices[2] if len(l_prices) >= 3 else tp2 - (tp1 - tp2)

    # 基础校验
    if entry <= 0 or sl <= 0 or tp1 <= 0:
        return None

    risk = abs(entry - sl)
    if risk <= 0:
        return None

    rr     = round(abs(tp1 - entry) / risk, 2)
    sl_pct = round(risk / entry * 100, 2)

    return {
        "entry":   entry,
        "sl":      sl,
        "tp1":     tp1,
        "tp2":     tp2,
        "tp3":     tp3,
        "rr":      rr,
        "sl_pct":  sl_pct,
        "atr":     atr,
    }
