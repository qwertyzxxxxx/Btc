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

    return {
        "direction":        direction,
        "launch_time":      str(launch["ts"]),
        "launch_vol_ratio": round(launch_vol_ratio, 1),
        "before_vol_r1":    round(before_vol_ratios[-1], 1),
        "before_vol_r2":    round(before_vol_ratios[-2], 1),
        "before_vol_r3":    round(before_vol_ratios[-3], 1),
        "before_change_1":  round(before_changes[-1] * 100, 1),
        "before_change_2":  round(before_changes[-2] * 100, 1),
        "bb_width_pct":     round(bb_width * 100, 2),
        "rsi_before":       round(rsi, 1),
        "has_upper_shadow": has_upper_shadow,
        "has_lower_shadow": has_lower_shadow,
        "change_24h_pct":   round(change_24h * 100, 1),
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
            pump_features.append(f)

    dump_features = []
    for idx in dump_starts:
        f = get_features_before(df, idx, "DUMP")
        if f:
            f["symbol"] = symbol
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
