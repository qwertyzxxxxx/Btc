# hunter/research.py
# 分析山寨暴涨暴跌启动前特征（90天，成交量Top50）
# 条件：当天24H涨跌幅 > 50%

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

import ccxt
import pandas as pd
import numpy as np
import ta
import time
from config import PROXY

_exch_cfg = {
    "enableRateLimit": True,
    "timeout": 20000,
    "options": {"defaultType": "future"},
}
if PROXY:
    _exch_cfg["proxies"] = PROXY

exchange = ccxt.binanceusdm(_exch_cfg)


def get_df(symbol, tf="1h", limit=2160):
    try:
        data = exchange.fetch_ohlcv(
            symbol[:-4] + "/USDT", tf, limit=limit
        )
        df = pd.DataFrame(
            data, columns=["ts","open","high","low","close","volume"]
        )
        df["ts"] = pd.to_datetime(df["ts"], unit="ms")
        return df
    except Exception as e:
        print(f"  [{symbol}] 失败: {e}")
        return None


def find_big_move_days(df, threshold=0.50):
    """
    找出所有24H涨跌幅超过50%的K线区间
    返回：
      pump_starts  = 暴涨开始的K线索引
      dump_starts  = 暴跌开始的K线索引
    """
    pump_starts = []
    dump_starts = []

    for i in range(24, len(df)):
        # 计算过去24根K线的累计涨跌幅
        price_now  = df["close"].iloc[i]
        price_24h  = df["close"].iloc[i - 24]
        change_24h = (price_now - price_24h) / price_24h

        # 暴涨：24H涨幅 > 50%
        if change_24h > threshold:
            # 找到这24H内涨幅最大的那根K线作为启动点
            sub = df.iloc[i-24:i+1]
            start_idx = sub["close"].idxmin()  # 最低点=启动前
            if start_idx not in pump_starts:
                pump_starts.append(start_idx)

        # 暴跌：24H跌幅 > 50%
        if change_24h < -threshold:
            sub = df.iloc[i-24:i+1]
            start_idx = sub["close"].idxmax()  # 最高点=启动前
            if start_idx not in dump_starts:
                dump_starts.append(start_idx)

    return pump_starts, dump_starts


def get_features_before(df, idx, direction):
    """
    提取启动点前3根K线的特征
    direction: PUMP 或 DUMP
    """
    if idx < 20 or idx >= len(df):
        return None

    launch = df.iloc[idx]
    before = df.iloc[idx-3:idx]

    avg_vol = df["volume"].iloc[idx-20:idx].mean()
    if avg_vol <= 0:
        return None

    launch_vol_ratio   = launch["volume"] / avg_vol
    before_vol_ratios  = (before["volume"] / avg_vol).tolist()
    before_changes     = (
        (before["close"] - before["open"]) / before["open"]
    ).tolist()

    # 布林带宽度
    try:
        bb = ta.volatility.BollingerBands(
            df["close"].iloc[idx-20:idx], window=20
        )
        bb_width = (
            bb.bollinger_hband().iloc[-1] -
            bb.bollinger_lband().iloc[-1]
        ) / bb.bollinger_mavg().iloc[-1]
    except:
        bb_width = 0

    # RSI
    try:
        rsi = ta.momentum.RSIIndicator(
            df["close"].iloc[idx-14:idx], window=14
        ).rsi().iloc[-1]
    except:
        rsi = 50

    # 上影线检测（启动前1根）
    prev  = df.iloc[idx-1]
    body  = abs(prev["close"] - prev["open"])
    upper = prev["high"] - max(prev["close"], prev["open"])
    lower = min(prev["close"], prev["open"]) - prev["low"]
    has_upper_shadow = upper > body * 1.0
    has_lower_shadow = lower > body * 1.0

    # 启动前24H累计涨幅
    price_24h_ago = df["close"].iloc[max(0, idx-24)]
    change_24h = (
        launch["close"] - price_24h_ago
    ) / price_24h_ago if price_24h_ago > 0 else 0

    # 资金费率暂用0（历史费率需要单独API）

    # ── 新增一：时间特征 ──────────────────────────────────
    launch_hour    = launch["ts"].hour
    launch_weekday = launch["ts"].weekday()   # 0=周一 6=周日

    # ── 新增三：启动前横盘时间 ────────────────────────────
    consolidation_bars = 0
    for j in range(idx - 1, max(0, idx - 48), -1):
        price_drift = abs(df["close"].iloc[j] - launch["close"]) / launch["close"]
        if price_drift < 0.05:
            consolidation_bars += 1
        else:
            break

    return {
        "direction":          direction,
        "launch_time":        str(launch["ts"]),
        "launch_hour":        launch_hour,
        "launch_weekday":     launch_weekday,
        "launch_vol_ratio":   round(launch_vol_ratio, 1),
        "before_vol_r1":      round(before_vol_ratios[-1], 1),
        "before_vol_r2":      round(before_vol_ratios[-2], 1),
        "before_vol_r3":      round(before_vol_ratios[-3], 1),
        "before_change_1":    round(before_changes[-1] * 100, 1),
        "before_change_2":    round(before_changes[-2] * 100, 1),
        "bb_width_pct":       round(bb_width * 100, 2),
        "rsi_before":         round(rsi, 1),
        "has_upper_shadow":   has_upper_shadow,
        "has_lower_shadow":   has_lower_shadow,
        "change_24h_pct":     round(change_24h * 100, 1),
        "consolidation_bars": consolidation_bars,
    }


def analyze_symbol(symbol):
    df = get_df(symbol, "1h", 2160)
    if df is None or len(df) < 50:
        return [], []

    pump_starts, dump_starts = find_big_move_days(df, threshold=0.50)

    pump_features = []
    for idx in pump_starts:
        f = get_features_before(df, idx, "PUMP")
        if f:
            f["symbol"] = symbol
            # ── 新增二：暴涨后持续性 ──────────────────────────
            entry_price = df["close"].iloc[idx]
            future = df.iloc[idx+1:idx+25]
            if len(future) > 0:
                after_1h  = (df["close"].iloc[min(idx+1,  len(df)-1)] - entry_price) / entry_price
                after_4h  = (df["close"].iloc[min(idx+4,  len(df)-1)] - entry_price) / entry_price
                after_8h  = (df["close"].iloc[min(idx+8,  len(df)-1)] - entry_price) / entry_price
                after_24h = (df["close"].iloc[min(idx+24, len(df)-1)] - entry_price) / entry_price
                max_price = future["high"].max()
                max_gain  = (max_price - entry_price) / entry_price
                max_iloc  = future["high"].values.argmax()
                abs_max_idx = idx + 1 + max_iloc
                tail = df.iloc[abs_max_idx:abs_max_idx+12]
                drawdown = (max_price - tail["low"].min()) / max_price if len(tail) > 0 else 0.0
            else:
                after_1h = after_4h = after_8h = after_24h = max_gain = drawdown = 0.0
            f["after_1h_pct"]  = round(after_1h  * 100, 1)
            f["after_4h_pct"]  = round(after_4h  * 100, 1)
            f["after_8h_pct"]  = round(after_8h  * 100, 1)
            f["after_24h_pct"] = round(after_24h * 100, 1)
            f["max_gain_pct"]  = round(max_gain  * 100, 1)
            f["drawdown_pct"]  = round(drawdown  * 100, 1)
            pump_features.append(f)

    dump_features = []
    for idx in dump_starts:
        f = get_features_before(df, idx, "DUMP")
        if f:
            f["symbol"] = symbol
            # ── 新增二：暴跌后持续性 ──────────────────────────
            entry_price = df["close"].iloc[idx]
            future = df.iloc[idx+1:idx+25]
            if len(future) > 0:
                after_1h  = (df["close"].iloc[min(idx+1,  len(df)-1)] - entry_price) / entry_price
                after_4h  = (df["close"].iloc[min(idx+4,  len(df)-1)] - entry_price) / entry_price
                after_8h  = (df["close"].iloc[min(idx+8,  len(df)-1)] - entry_price) / entry_price
                after_24h = (df["close"].iloc[min(idx+24, len(df)-1)] - entry_price) / entry_price
                min_price = future["low"].min()
                max_gain  = (entry_price - min_price) / entry_price   # 做空角度最大跌幅
                min_iloc  = future["low"].values.argmin()
                abs_min_idx = idx + 1 + min_iloc
                tail = df.iloc[abs_min_idx:abs_min_idx+12]
                drawdown = (tail["high"].max() - min_price) / min_price if len(tail) > 0 else 0.0
            else:
                after_1h = after_4h = after_8h = after_24h = max_gain = drawdown = 0.0
            f["after_1h_pct"]  = round(after_1h  * 100, 1)
            f["after_4h_pct"]  = round(after_4h  * 100, 1)
            f["after_8h_pct"]  = round(after_8h  * 100, 1)
            f["after_24h_pct"] = round(after_24h * 100, 1)
            f["max_gain_pct"]  = round(max_gain  * 100, 1)
            f["drawdown_pct"]  = round(drawdown  * 100, 1)
            dump_features.append(f)

    return pump_features, dump_features


def print_stats(df, label):
    total = len(df)
    if total == 0:
        print(f"  无数据")
        return

    print(f"\n找到 {total} 次{label}事件")
    print("-" * 40)

    print(f"\n【启动K线量比】")
    print(f"  中位数：{df['launch_vol_ratio'].median():.1f}x")
    print(f"  平均值：{df['launch_vol_ratio'].mean():.1f}x")
    print(f"  25%分位：{df['launch_vol_ratio'].quantile(0.25):.1f}x")
    print(f"  75%分位：{df['launch_vol_ratio'].quantile(0.75):.1f}x")
    print(f"  90%分位：{df['launch_vol_ratio'].quantile(0.90):.1f}x")

    print(f"\n【启动前量比（前3根）】")
    print(f"  前1根中位数：{df['before_vol_r1'].median():.1f}x")
    print(f"  前2根中位数：{df['before_vol_r2'].median():.1f}x")
    print(f"  前3根中位数：{df['before_vol_r3'].median():.1f}x")

    print(f"\n【启动前1根K线方向】")
    pos = (df['before_change_1'] > 0).sum()
    neg = (df['before_change_1'] <= 0).sum()
    print(f"  收阳：{pos}次（{pos/total*100:.0f}%）")
    print(f"  收阴：{neg}次（{neg/total*100:.0f}%）")

    print(f"\n【布林带宽度】")
    print(f"  中位数：{df['bb_width_pct'].median():.2f}%")
    narrow = (df['bb_width_pct'] < 3.0).sum()
    print(f"  带宽<3%（收窄蓄力）：{narrow}次（{narrow/total*100:.0f}%）")

    print(f"\n【RSI】")
    print(f"  中位数：{df['rsi_before'].median():.1f}")
    oversold   = (df['rsi_before'] < 40).sum()
    neutral    = ((df['rsi_before'] >= 40) & (df['rsi_before'] <= 60)).sum()
    overbought = (df['rsi_before'] > 60).sum()
    print(f"  超卖(<40)：{oversold}次（{oversold/total*100:.0f}%）")
    print(f"  中性(40-60)：{neutral}次（{neutral/total*100:.0f}%）")
    print(f"  超买(>60)：{overbought}次（{overbought/total*100:.0f}%）")

    print(f"\n【影线特征】")
    us = df['has_upper_shadow'].sum()
    ls = df['has_lower_shadow'].sum()
    print(f"  有上影线：{us}次（{us/total*100:.0f}%）")
    print(f"  有下影线：{ls}次（{ls/total*100:.0f}%）")

    print(f"\n【启动前24H已涨跌幅】")
    early = (df['change_24h_pct'].abs() < 20).sum()
    mid   = ((df['change_24h_pct'].abs() >= 20) &
             (df['change_24h_pct'].abs() < 50)).sum()
    late  = (df['change_24h_pct'].abs() >= 50).sum()
    print(f"  早期(<20%)：{early}次（{early/total*100:.0f}%）")
    print(f"  中期(20-50%)：{mid}次（{mid/total*100:.0f}%）")
    print(f"  晚期(>50%)：{late}次（{late/total*100:.0f}%）")

    print(f"\n【量比门槛覆盖率】")
    for t in [2, 3, 5, 8, 10, 15]:
        c = (df['launch_vol_ratio'] >= t).sum()
        print(f"  >={t}x：{c}次（{c/total*100:.0f}%）")

    print(f"\n【典型事件（前15个）】")
    cols = ["symbol","launch_time","launch_vol_ratio",
            "before_vol_r1","bb_width_pct",
            "rsi_before","change_24h_pct"]
    print(df[cols].head(15).to_string(index=False))

    # ── 新增一：时间特征 ──────────────────────────────────
    print(f"\n【时间特征】")
    launch_times = pd.to_datetime(df['launch_time'])
    hour_counts    = launch_times.dt.hour.value_counts().sort_index()
    weekday_counts = launch_times.dt.weekday.value_counts().sort_index()
    top_hours = hour_counts.nlargest(5).sort_index()
    print(f"  最活跃小时（UTC）：")
    for h, c in top_hours.items():
        bjt = (h + 8) % 24
        print(f"    UTC {h:02d}:00（北京{bjt:02d}:00）：{c}次")
    days = ["周一","周二","周三","周四","周五","周六","周日"]
    print(f"  星期分布：")
    for d, c in weekday_counts.items():
        print(f"    {days[d]}：{c}次")

    # ── 新增二：暴涨/跌后持续性 ───────────────────────────
    if "after_1h_pct" in df.columns:
        print(f"\n【启动后持续性（最重要）】")
        print(f"  启动后1H  中位涨幅：{df['after_1h_pct'].median():.1f}%")
        print(f"  启动后4H  中位涨幅：{df['after_4h_pct'].median():.1f}%")
        print(f"  启动后8H  中位涨幅：{df['after_8h_pct'].median():.1f}%")
        print(f"  启动后24H 中位涨幅：{df['after_24h_pct'].median():.1f}%")
        print(f"  24H内最大涨幅 中位数：{df['max_gain_pct'].median():.1f}%")
        print(f"  从最高点回撤 中位数：{df['drawdown_pct'].median():.1f}%")

        tp1_pct = df['after_4h_pct'].quantile(0.50)
        tp2_pct = df['after_8h_pct'].quantile(0.50)
        tp3_pct = df['max_gain_pct'].quantile(0.50)
        print(f"\n  【建议止盈位（基于历史中位数）】")
        print(f"  TP1建议：+{tp1_pct:.0f}%（50%概率在4H内到达）")
        print(f"  TP2建议：+{tp2_pct:.0f}%（50%概率在8H内到达）")
        print(f"  TP3建议：+{tp3_pct:.0f}%（历史最大涨幅中位数）")

        # 额外：各分位数分布
        print(f"\n  启动后4H涨幅分布：")
        for q in [25, 50, 75, 90]:
            v = df['after_4h_pct'].quantile(q/100)
            print(f"    {q}%分位：{v:+.1f}%")
        print(f"  启动后24H涨幅分布：")
        for q in [25, 50, 75, 90]:
            v = df['after_24h_pct'].quantile(q/100)
            print(f"    {q}%分位：{v:+.1f}%")

    # ── 新增三：启动前横盘时间 ────────────────────────────
    if "consolidation_bars" in df.columns:
        print(f"\n【启动前横盘时间（±5%区间内连续K线数）】")
        print(f"  中位数：{df['consolidation_bars'].median():.0f}根K线（小时）")
        long_c  = (df['consolidation_bars'] > 12).sum()
        short_c = (df['consolidation_bars'] < 3).sum()
        print(f"  横盘>12小时（蓄力爆发）：{long_c}次（{long_c/total*100:.0f}%）")
        print(f"  横盘<3小时（突然启动）：{short_c}次（{short_c/total*100:.0f}%）")
        print(f"  分布：")
        for label, lo, hi in [("<3h",0,3),("3-6h",3,6),("6-12h",6,12),("12-24h",12,24),(">24h",24,999)]:
            n = ((df['consolidation_bars'] >= lo) & (df['consolidation_bars'] < hi)).sum()
            print(f"    {label}：{n}次（{n/total*100:.0f}%）")


def run_analysis():
    print("=" * 60)
    print("山寨暴涨暴跌启动前特征分析")
    print("条件：24H涨跌幅 > 50%，过去90天，成交量Top50")
    print("=" * 60)

    # 获取成交量Top50
    print("\n获取市场数据...")
    tickers = exchange.fetch_tickers()
    # 期货ticker格式：BTC/USDT:USDT，过滤USDT线性合约
    usdt = {
        k: v for k, v in tickers.items()
        if k.endswith(":USDT") and "/USDT" in k
        and v.get("quoteVolume", 0) > 10_000_000
    }
    top = sorted(
        usdt.items(),
        key=lambda x: x[1]["quoteVolume"],
        reverse=True
    )[:50]
    # BTC/USDT:USDT → BTCUSDT
    symbols = [k.split("/")[0] + "USDT" for k, v in top]
    print(f"分析 {len(symbols)} 个币种...\n")

    all_pump = []
    all_dump = []

    for i, symbol in enumerate(symbols):
        print(f"[{i+1}/{len(symbols)}] {symbol}", end="  ")
        pump, dump = analyze_symbol(symbol)
        print(f"暴涨{len(pump)}次  暴跌{len(dump)}次")
        all_pump.extend(pump)
        all_dump.extend(dump)
        time.sleep(0.3)

    df_pump = pd.DataFrame(all_pump)
    df_dump = pd.DataFrame(all_dump)

    print("\n" + "=" * 60)
    print("暴涨分析（24H涨幅>50%）")
    print("=" * 60)
    print_stats(df_pump, "暴涨")

    print("\n" + "=" * 60)
    print("暴跌分析（24H跌幅>50%）")
    print("=" * 60)
    print_stats(df_dump, "暴跌")

    # 保存
    if not df_pump.empty:
        df_pump.to_csv("pump_analysis.csv", index=False)
        print(f"\n暴涨数据 → pump_analysis.csv")
    if not df_dump.empty:
        df_dump.to_csv("dump_analysis.csv", index=False)
        print(f"暴跌数据 → dump_analysis.csv")

    print("\n分析完成")


if __name__ == "__main__":
    run_analysis()
