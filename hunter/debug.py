import sys
sys.path.insert(0, 'hunter')

from data import get_df, get_funding, get_24h_change, get_alt_symbols
from structure import get_ema, get_atr, find_swings, calc_levels
from filter import is_high_confidence

# 测试主流
print("=== 主流币状态 ===")
symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
for symbol in symbols:
    df = get_df(symbol, "1h", 100)
    if df is None:
        print(f"{symbol}: 数据获取失败")
        continue

    ema20 = get_ema(df, 20).iloc[-1]
    ema50 = get_ema(df, 50).iloc[-1]
    price = df["close"].iloc[-1]
    dist  = abs(price - ema20) / ema20
    trend = "上升" if ema20 > ema50 else "下降"

    print(f"{symbol}: 价格{price:.4f} EMA20{ema20:.4f} "
          f"距离{dist*100:.2f}% 趋势{trend} "
          f"{'✅回踩中' if dist < 0.02 else '❌未回踩'}")

print()
print("=== 山寨榜状态 ===")
alts = get_alt_symbols(15)
print(f"获取到{len(alts)}个山寨币")
print()

for sym, chg, rank in alts[:10]:
    df = get_df(sym, "1h", 25)
    if df is None:
        print(f"{sym}: 数据失败")
        continue

    vol_now = df["volume"].iloc[-1]
    vol_avg = df["volume"].iloc[-21:-1].mean()
    ratio   = vol_now / vol_avg if vol_avg > 0 else 0
    fr      = get_funding(sym)
    change  = get_24h_change(sym)

    long_ok = (ratio >= 3.0 and df["close"].iloc[-1] > df["open"].iloc[-1])
    fr_ok   = fr < -0.0005

    print(f"{sym}: 量比{ratio:.1f}x "
          f"资金费{fr*100:.4f}% "
          f"24H{change*100:+.1f}% "
          f"做多条件{'✅' if long_ok else '❌'}量 "
          f"{'✅' if fr_ok else '❌'}费率")
