"""
V10.9.0 历史样本冷启动脚本（Warm-up Script）
════════════════════════════════════════════════════════════════
功能：抓取过去7天（168根1H K线）历史数据，模拟信号特征入库。
     为进化引擎提供足够的初始训练样本（≥50笔）。

目标标的：
  a. BTCUSDT     — 主流标杆（MAJOR）
  b. XAUUSDT     — 宏观黄金标杆（MACRO）
  c. 过去7天涨幅第一山寨币（极端正样本，ALTCOIN）
  d. 过去7天跌幅第一山寨币（极端负样本，ALTCOIN）

实现：直接调用 Binance 公开 REST API（无ccxt市场加载，无git冲突）。
信号特征：status='historical_training'（不计入实盘胜率）。

运行：python3.11 warmup_historical.py
════════════════════════════════════════════════════════════════
"""
import os, sys, math, json, time, logging, requests
from datetime import datetime, timezone, timedelta

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("warmup")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from signal_bot.output.database import db

BINANCE_BASE  = "https://fapi.binance.com"     # 合约端点（无需认证）
BINANCE_SPOT  = "https://api.binance.com"      # 现货端点（备用）
HOURS         = 168                             # 7天 = 168根1H K线


# ── 代理 ─────────────────────────────────────────────────────
def _proxies() -> dict:
    raw = os.environ.get("PROXY_URL", "").strip()
    if not raw:
        return {}
    if not raw.startswith("http"):
        parts = raw.split(":")
        if len(parts) == 4:
            h, p, u, pw = parts
            raw = f"http://{u}:{pw}@{h}:{p}"
    return {"http": raw, "https": raw}

_PX = _proxies()


# ── Binance 公开 klines ───────────────────────────────────────
def _fetch_klines(symbol: str, interval: str = "1h", limit: int = 200) -> list:
    """返回 [[ts, open, high, low, close, volume], ...]"""
    for base in [BINANCE_BASE, BINANCE_SPOT]:
        endpoint = "/fapi/v1/klines" if "fapi" in base else "/api/v3/klines"
        try:
            r = requests.get(
                f"{base}{endpoint}",
                params={"symbol": symbol, "interval": interval, "limit": limit},
                proxies=_PX,
                timeout=20,
            )
            r.raise_for_status()
            raw = r.json()
            return [[int(row[0]), float(row[1]), float(row[2]),
                     float(row[3]), float(row[4]), float(row[5])]
                    for row in raw]
        except Exception as e:
            logger.debug(f"[Warmup] {base} {symbol} klines失败: {str(e)[:60]}")
    return []


# ── Binance 合约 ticker（获取涨跌幅）────────────────────────
def _fetch_24h_tickers() -> list:
    """返回合约 24H ticker 列表"""
    try:
        r = requests.get(
            f"{BINANCE_BASE}/fapi/v1/ticker/24hr",
            proxies=_PX, timeout=20,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        logger.warning(f"[Warmup] 获取tickers失败: {e}")
        return []


# ── 信号特征计算 ──────────────────────────────────────────────
def _compute_features(bars: list, idx: int) -> dict | None:
    if idx < 20:
        return None
    window = bars[idx-20:idx]
    cur    = bars[idx]
    o, h, l, c, v = cur[1], cur[2], cur[3], cur[4], cur[5]
    avg_vol = sum(b[5] for b in window) / 20 if window else 1

    ratio = v / avg_vol if avg_vol > 0 else 0
    vol_score = 25 if ratio >= 5.0 else (12 if ratio >= 3.0 else 0)

    closes = [b[4] for b in window]
    sma20  = sum(closes) / 20
    std20  = math.sqrt(sum((x - sma20) ** 2 for x in closes) / 20)
    bb_up  = sma20 + 2 * std20
    bb_dn  = sma20 - 2 * std20
    bb_w   = (bb_up - bb_dn) / sma20 if sma20 > 0 else 1.0
    squeeze = bb_w < 0.025

    if squeeze and c > bb_up * 1.002:
        bb_score = 20
    elif squeeze and c < bb_dn * 0.998:
        bb_score = 20
    elif squeeze:
        bb_score = 10
    else:
        bb_score = 0

    score     = vol_score + bb_score
    direction = "LONG" if c >= o else "SHORT"

    return {
        "score":     score,
        "direction": direction,
        "raw_scores": json.dumps({
            "volume": vol_score, "bb": bb_score,
            "funding": 0, "announce": 0, "liquidation": 0,
        }),
    }


# ── 单标的入库 ────────────────────────────────────────────────
def _ingest_symbol(symbol: str, track: str) -> int:
    logger.info(f"[Warmup] 抓取 {symbol} {HOURS}根1H K线...")
    bars = _fetch_klines(symbol, limit=HOURS + 30)
    if not bars:
        logger.warning(f"[Warmup] {symbol} 无数据，跳过")
        return 0

    inserted = 0
    for i in range(20, len(bars)):
        feat = _compute_features(bars, i)
        if feat is None or feat["score"] == 0:
            continue

        ts_dt = datetime.fromtimestamp(bars[i][0] / 1000, tz=timezone.utc)
        try:
            db.insert_signal({
                "symbol":        symbol,
                "track":         track,
                "direction":     feat["direction"],
                "score":         feat["score"],
                "pushed":        0,
                "raw_scores":    feat["raw_scores"],
                "onchain_data":  json.dumps({}),
                "squeeze_alert": 0,
                "dump_defense":  0,
                "status":        "historical_training",
                "timestamp":     ts_dt.strftime("%Y-%m-%d %H:%M:%S"),
            })
            inserted += 1
        except Exception as e:
            logger.debug(f"[Warmup] 入库失败 {symbol}@{ts_dt}: {e}")

    logger.info(f"[Warmup] {symbol} 入库 {inserted} 条历史特征")
    return inserted


# ── 找极端山寨标杆 ────────────────────────────────────────────
def _find_extreme_altcoins() -> tuple:
    tickers = _fetch_24h_tickers()
    if not tickers:
        return None, None

    SKIP = {"BTC", "ETH", "BNB", "SOL", "XAU", "XAG", "PAX"}
    candidates = []
    for t in tickers:
        sym = t.get("symbol", "")
        if not sym.endswith("USDT"):
            continue
        base = sym.replace("USDT", "")
        if base in SKIP or len(base) > 8:
            continue
        try:
            vol    = float(t.get("quoteVolume") or 0)
            pct    = float(t.get("priceChangePercent") or 0)
            if vol >= 50_000_000:
                candidates.append((sym, pct))
        except Exception:
            continue

    if not candidates:
        return None, None

    candidates.sort(key=lambda x: x[1])
    loser  = candidates[0][0]
    gainer = candidates[-1][0]
    logger.info(f"[Warmup] 极端标杆 → 涨幅第一={gainer}({candidates[-1][1]:.1f}%)  "
                f"跌幅第一={loser}({candidates[0][1]:.1f}%)")
    return gainer, loser


# ── 主入口 ────────────────────────────────────────────────────
def main():
    logger.info("=" * 60)
    logger.info("  V10.9.0 历史样本冷启动（Warm-up Script）")
    logger.info("  目标：168H历史特征入库 → 进化引擎训练集")
    logger.info("=" * 60)

    before = db.get_total_signal_count()
    logger.info(f"[Warmup] 入库前样本总量：{before}")

    total = 0
    total += _ingest_symbol("BTCUSDT",  "MAJOR");  time.sleep(0.5)
    total += _ingest_symbol("XAUUSDT",  "MACRO");  time.sleep(0.5)

    gainer, loser = _find_extreme_altcoins()
    if gainer:
        time.sleep(0.5)
        total += _ingest_symbol(gainer, "ALTCOIN")
    if loser and loser != gainer:
        time.sleep(0.5)
        total += _ingest_symbol(loser, "ALTCOIN")

    after = db.get_total_signal_count()
    logger.info("=" * 60)
    logger.info(f"  冷启动完成！新增记录：{total} 条")
    logger.info(f"  入库前={before}  →  入库后={after}")
    if after >= 50:
        logger.info("  ✅ 样本已满足进化引擎最低门槛（≥50笔）")
    else:
        logger.warning(f"  ⚠️  当前{after}笔，建议再次运行或等待实盘积累")
    logger.info("  status='historical_training'（不计入实盘胜率）")
    logger.info("=" * 60)


if __name__ == "__main__":
    main()
