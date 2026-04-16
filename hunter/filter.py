"""
filter.py — 五关过滤器
主流：全五关
山寨模式一：关卡1/3/4/5（跳过关卡2结构位）
山寨模式二：仅关卡5（盈亏比）——趋势/量能条件由触发逻辑自保证
"""
import logging
from data import get_df
from structure import get_ema, find_swings
from config import MAJOR_RR_MIN, ALT_RR_MIN

log = logging.getLogger(__name__)


def is_high_confidence(
    symbol: str,
    direction: str,
    levels: dict,
    symbol_type: str = "MAJOR",
    skip_gates: list | None = None,
) -> tuple[bool, str, dict]:
    """
    五关过滤检查

    symbol_type : "MAJOR" | "ALT_MODE1" | "ALT_MODE2"
    skip_gates  : 额外跳过的关卡列表，如 ["gate1", "gate3"]

    返回：(通过: bool, 原因: str, 详情: dict)
    """
    skip = set(skip_gates or [])

    # 山寨模式一：跳过关卡2（结构位无意义）
    # 山寨模式二：仅保留关卡5（盈亏比）
    if symbol_type == "ALT_MODE1":
        skip.update({"gate2"})
    elif symbol_type == "ALT_MODE2":
        skip.update({"gate1", "gate2", "gate3", "gate4"})

    detail: dict = {}

    # ── 关卡1：4H大趋势方向 ─────────────────────────────────
    if "gate1" not in skip:
        df_4h = get_df(symbol, "4h", 60)
        if df_4h is None or len(df_4h) < 55:
            return False, "关卡1：4H数据不足", detail

        ema20_4h = get_ema(df_4h, 20)
        ema50_4h = get_ema(df_4h, 50)
        e20_4h   = float(ema20_4h.iloc[-1])
        e50_4h   = float(ema50_4h.iloc[-1])
        gap_pct  = abs(e20_4h - e50_4h) / e50_4h

        detail["ema20_4h"] = e20_4h
        detail["ema50_4h"] = e50_4h
        detail["trend_4h"] = "UP" if e20_4h > e50_4h else "DOWN"

        if gap_pct < 0.001:
            return False, "关卡1：4H趋势不明（EMA粘合）", detail
        if direction == "LONG" and e20_4h < e50_4h:
            return False, "关卡1：4H趋势向下，不做多", detail
        if direction == "SHORT" and e20_4h > e50_4h:
            return False, "关卡1：4H趋势向上，不做空", detail
    else:
        # 跳过关卡1时仍然尝试获取4H数据（供关卡3使用）
        df_4h = get_df(symbol, "4h", 60)
        if df_4h is not None and len(df_4h) >= 55:
            e20_4h = float(get_ema(df_4h, 20).iloc[-1])
            e50_4h = float(get_ema(df_4h, 50).iloc[-1])
            detail["ema20_4h"] = e20_4h
            detail["ema50_4h"] = e50_4h
            detail["trend_4h"] = "UP" if e20_4h > e50_4h else "DOWN"
        else:
            e20_4h, e50_4h = 0.0, 0.0

    # ── 关卡2：结构支撑/阻力位精准度（0.3%以内）──────────────
    if "gate2" not in skip:
        df_1h = get_df(symbol, "1h", 100)
        if df_1h is None or len(df_1h) < 30:
            return False, "关卡2：1H数据不足", detail

        highs, lows = find_swings(df_1h)
        entry = levels["entry"]
        detail["swing_highs"] = [h["price"] for h in highs]
        detail["swing_lows"]  = [l["price"] for l in lows]

        if direction == "LONG":
            if not lows:
                return False, "关卡2：找不到结构支撑", detail
            nearest_low = lows[0]["price"]
            dist = abs(entry - nearest_low) / nearest_low
            detail["structure_dist_pct"] = round(dist * 100, 3)
            if dist > 0.003:
                return False, f"关卡2：未在结构支撑位（距离{dist*100:.2f}%>0.3%）", detail

        if direction == "SHORT":
            if not highs:
                return False, "关卡2：找不到结构阻力", detail
            nearest_high = highs[0]["price"]
            dist = abs(entry - nearest_high) / nearest_high
            detail["structure_dist_pct"] = round(dist * 100, 3)
            if dist > 0.003:
                return False, f"关卡2：未在结构阻力位（距离{dist*100:.2f}%>0.3%）", detail
    else:
        # 跳过关卡2时仍收集摆动点供消息展示
        df_g2 = get_df(symbol, "1h", 100)
        if df_g2 is not None and len(df_g2) >= 30:
            highs_g2, lows_g2 = find_swings(df_g2)
            detail["swing_highs"] = [h["price"] for h in highs_g2]
            detail["swing_lows"]  = [l["price"] for l in lows_g2]
            detail["structure_dist_pct"] = "跳过"
        else:
            detail["swing_highs"] = []
            detail["swing_lows"]  = []
            detail["structure_dist_pct"] = "跳过"

    # ── 关卡3：三周期趋势共振（4H + 1H + 15M）──────────────
    if "gate3" not in skip:
        df_1h_g3 = get_df(symbol, "1h", 100)
        df_15m   = get_df(symbol, "15m", 60)
        if df_1h_g3 is None or len(df_1h_g3) < 55:
            return False, "关卡3：1H数据不足", detail
        if df_15m is None or len(df_15m) < 55:
            return False, "关卡3：15M数据不足", detail

        ema20_1h = float(get_ema(df_1h_g3, 20).iloc[-1])
        ema50_1h = float(get_ema(df_1h_g3, 50).iloc[-1])
        ema20_15 = float(get_ema(df_15m,   20).iloc[-1])
        ema50_15 = float(get_ema(df_15m,   50).iloc[-1])

        _e20_4h = detail.get("ema20_4h", e20_4h)
        _e50_4h = detail.get("ema50_4h", e50_4h)

        trend_4h  = 1 if _e20_4h  > _e50_4h  else -1
        trend_1h  = 1 if ema20_1h > ema50_1h else -1
        trend_15m = 1 if ema20_15 > ema50_15 else -1

        detail["trend_1h"]  = "UP" if trend_1h  > 0 else "DOWN"
        detail["trend_15m"] = "UP" if trend_15m > 0 else "DOWN"
        detail["ema20_1h"]  = ema20_1h
        detail["ema50_1h"]  = ema50_1h

        if not (trend_4h == trend_1h == trend_15m):
            arrows = {1: "↑", -1: "↓"}
            return False, (
                f"关卡3：三周期不共振"
                f"（4H{arrows[trend_4h]}"
                f" 1H{arrows[trend_1h]}"
                f" 15M{arrows[trend_15m]}）"
            ), detail
    else:
        # 跳过关卡3时仍收集1H/15M数据供消息展示
        df_1h_g3 = get_df(symbol, "1h", 60)
        df_15m   = get_df(symbol, "15m", 60)
        if df_1h_g3 is not None and len(df_1h_g3) >= 55:
            ema20_1h = float(get_ema(df_1h_g3, 20).iloc[-1])
            ema50_1h = float(get_ema(df_1h_g3, 50).iloc[-1])
            detail["ema20_1h"] = ema20_1h
            detail["ema50_1h"] = ema50_1h
            detail["trend_1h"] = "UP" if ema20_1h > ema50_1h else "DOWN"
        if df_15m is not None and len(df_15m) >= 55:
            ema20_15 = float(get_ema(df_15m, 20).iloc[-1])
            ema50_15 = float(get_ema(df_15m, 50).iloc[-1])
            detail["trend_15m"] = "UP" if ema20_15 > ema50_15 else "DOWN"

    # ── 关卡4：量能放大（当前量 > 前5根均量×1.5）────────────
    if "gate4" not in skip:
        df_vol = get_df(symbol, "1h", 10) if "gate3" in skip else df_1h_g3
        if df_vol is None or len(df_vol) < 6:
            return False, "关卡4：K线数量不足", detail
        vol_now   = float(df_vol["volume"].iloc[-1])
        vol_avg   = float(df_vol["volume"].iloc[-6:-1].mean())
        vol_ratio = vol_now / vol_avg if vol_avg > 0 else 0
        detail["vol_ratio"] = round(vol_ratio, 2)
        if vol_ratio < 1.5:
            return False, f"关卡4：量能不足（{vol_ratio:.2f}x < 1.5x）", detail

    # ── 关卡5：盈亏比和止损幅度 ─────────────────────────────
    rr     = levels["rr"]
    sl_pct = levels["sl_pct"]

    if symbol_type == "MAJOR":
        rr_min = MAJOR_RR_MIN
        sl_max = 3.0
    else:
        rr_min = ALT_RR_MIN
        sl_max = 5.0

    if rr < rr_min:
        return False, f"关卡5：盈亏比{rr} < {rr_min}，不值得做", detail

    if sl_pct > sl_max:
        return False, f"关卡5：止损{sl_pct}% > {sl_max}%，风险太大", detail

    # 全部通过
    return True, "通过", detail
