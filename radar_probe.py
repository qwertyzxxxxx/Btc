"""
radar_probe.py  ——  猎人系统·住宅代理版
════════════════════════════════════════════
架构要求：
  - 全程通过住宅代理接入币安原生端点（fapi.binance.com）
  - 严禁降级使用任何第三方 API（CoinGecko 等）
  - 代理失效 → 立即报错退出，不做任何 fallback

运行前提：
  Replit Secrets 中必须设置：
    PROXY_URL         http://user:pass@ip:port
    TELEGRAM_BOT_TOKEN
    TELEGRAM_CHAT_ID
"""

import os
import sys
import time
import requests
import ccxt
from datetime import datetime, timezone, timedelta

# ── 必要密钥（缺失则立即中止）────────────────────────────────
def _require(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if not val:
        print(f"[FATAL] 缺少必要环境变量：{key}")
        print(f"  → 请在 Replit Secrets 中添加 {key} 后重试。")
        sys.exit(1)
    return val

PROXY_URL  = _require("PROXY_URL")
TG_TOKEN   = _require("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID = _require("TELEGRAM_CHAT_ID")

TG_API_URL = f"https://api.telegram.org/bot{TG_TOKEN}"

# 监控标的（现货+合约双向覆盖）
WATCH_SYMBOLS = ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"]


# ══════════════════════════════════════════════════════════════
# 步骤 A：验证代理 IP（httpbin.org/ip）
# ══════════════════════════════════════════════════════════════
def verify_proxy() -> str:
    """
    通过 httpbin.org/ip 验证代理是否生效，返回出口 IP。
    代理失效 → 抛出 SystemExit。
    """
    print("  → 验证代理出口 IP...")
    proxies = {"http": PROXY_URL, "https": PROXY_URL}
    try:
        resp = requests.get(
            "http://httpbin.org/ip",
            proxies=proxies,
            timeout=15,
        )
        resp.raise_for_status()
        ip = resp.json().get("origin", "未知")
        print(f"  [OK] 代理出口 IP：{ip}")
        return ip
    except Exception as e:
        print(f"\n[FATAL] 代理验证失败：{e}")
        print("  → 请检查 PROXY_URL 格式：http://user:pass@ip:port")
        print("  → 严禁降级，脚本终止。")
        sys.exit(1)


# ══════════════════════════════════════════════════════════════
# 初始化 ccxt 币安合约实例
# ══════════════════════════════════════════════════════════════
def make_exchange() -> ccxt.binance:
    """
    创建走住宅代理的 ccxt Binance 合约实例。
    """
    proxies = {"http": PROXY_URL, "https": PROXY_URL}
    exchange = ccxt.binance({
        "apiKey"   : os.environ.get("BINANCE_KEY", ""),
        "secret"   : os.environ.get("BINANCE_SECRET", ""),
        "proxies"  : proxies,
        "options"  : {
            "defaultType"     : "future",   # 永续合约
            "adjustForTimeDifference": True,
        },
        "timeout"  : 20000,
        "enableRateLimit": True,
    })
    return exchange


# ══════════════════════════════════════════════════════════════
# 步骤 B：实时价格 + 持仓量（BTC / ETH / SOL）
# ══════════════════════════════════════════════════════════════
def get_key_tickers(exchange: ccxt.binance) -> list[dict]:
    """
    获取 BTC/ETH/SOL 永续合约：
      - 最新价格
      - 24h 涨跌幅
      - 24h 成交量（USDT 计价）
      - 持仓量（Open Interest）
    """
    results = []
    for sym in WATCH_SYMBOLS:
        try:
            ticker = exchange.fetch_ticker(sym)
            # 持仓量单独接口
            oi_data = exchange.fetch_open_interest(sym)
            oi_val  = oi_data.get("openInterestAmount") or oi_data.get("openInterest") or 0

            results.append({
                "symbol"    : sym.split("/")[0],
                "price"     : ticker.get("last") or 0,
                "pct"       : ticker.get("percentage") or 0,
                "volume_usd": (ticker.get("quoteVolume") or 0),
                "oi"        : float(oi_val),
            })
            print(f"  {sym.split('/')[0]}: ${ticker.get('last'):,.2f}  "
                  f"({ticker.get('percentage', 0):+.2f}%)")
        except Exception as e:
            print(f"  [WARN] {sym} 获取失败: {e}")
            results.append({
                "symbol": sym.split("/")[0],
                "price": 0, "pct": 0, "volume_usd": 0, "oi": 0,
            })
    return results


# ══════════════════════════════════════════════════════════════
# 步骤 C：全市场合约 24h 涨跌幅榜 Top 10
# ══════════════════════════════════════════════════════════════
def get_futures_rankings(exchange: ccxt.binance) -> tuple[list[dict], list[dict]]:
    """
    拉取所有 USDT 永续合约 24h 涨跌幅，
    返回 (gainers_top10, losers_top10)。
    """
    print("  → 拉取全市场合约 tickers...")
    try:
        tickers = exchange.fetch_tickers()
    except Exception as e:
        print(f"  [FATAL] 合约榜单获取失败: {e}")
        sys.exit(1)

    movers = []
    for sym, t in tickers.items():
        # 只保留 USDT 永续合约
        if not sym.endswith("/USDT:USDT"):
            continue
        pct = t.get("percentage")
        if pct is None:
            continue
        movers.append({
            "symbol": sym.split("/")[0],
            "pct"   : float(pct),
            "price" : float(t.get("last") or 0),
        })

    gainers = sorted(movers, key=lambda x: x["pct"], reverse=True)[:10]
    losers  = sorted(movers, key=lambda x: x["pct"])[:10]
    print(f"  共解析 {len(movers)} 个 USDT 永续合约")
    return gainers, losers


# ══════════════════════════════════════════════════════════════
# 格式化工具
# ══════════════════════════════════════════════════════════════
def _fmt(price: float) -> str:
    if price >= 1000:
        return f"{price:,.2f}"
    if price >= 1:
        return f"{price:.4f}"
    return f"{price:.6f}"

def _vol(v: float) -> str:
    if v >= 1e9:
        return f"{v/1e9:.2f}B"
    if v >= 1e6:
        return f"{v/1e6:.1f}M"
    return f"{v:,.0f}"


# ══════════════════════════════════════════════════════════════
# 构建 Telegram 报告
# ══════════════════════════════════════════════════════════════
def build_message(
    proxy_ip: str,
    key_tickers: list[dict],
    gainers: list[dict],
    losers: list[dict],
) -> str:
    utc_now = datetime.now(timezone.utc)
    cst_now = utc_now + timedelta(hours=8)

    time_str = (
        f"🕐 {cst_now.strftime('%Y-%m-%d %H:%M:%S')} 北京时间  "
        f"({utc_now.strftime('%H:%M:%S')} UTC)"
    )

    # 核心标的区块
    key_block = ""
    for t in key_tickers:
        sign = "+" if t["pct"] >= 0 else ""
        key_block += (
            f"  {t['symbol']:<5} "
            f"<code>{_fmt(t['price'])}</code>  "
            f"<code>{sign}{t['pct']:.2f}%</code>\n"
            f"       成交额 <code>{_vol(t['volume_usd'])}</code>  "
            f"OI <code>{_vol(t['oi'])}</code>\n"
        )

    def rank_block(items: list[dict]) -> str:
        if not items:
            return "  暂无数据\n"
        out = ""
        for i, it in enumerate(items, 1):
            sign = "+" if it["pct"] >= 0 else ""
            out += (
                f"  {i:>2}. {it['symbol']:<10}"
                f"<code>{sign}{it['pct']:.2f}%</code>  "
                f"<code>{_fmt(it['price'])}</code>\n"
            )
        return out

    return (
        "🚀 <b>猎人系统：住宅代理链路已打通</b>\n"
        f"{time_str}\n"
        f"🌐 出口 IP：<code>{proxy_ip}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📌 <b>核心标的（币安永续合约）</b>\n"
        f"{key_block}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🟢 <b>合约 24h 涨幅榜 Top 10</b>\n"
        f"{rank_block(gainers)}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔴 <b>合约 24h 跌幅榜 Top 10</b>\n"
        f"{rank_block(losers)}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔗 <i>数据源：Binance fapi.binance.com（住宅代理直连）</i>"
    )


# ══════════════════════════════════════════════════════════════
# 发送 Telegram
# ══════════════════════════════════════════════════════════════
def send_telegram(text: str) -> None:
    resp = requests.post(
        f"{TG_API_URL}/sendMessage",
        json={"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "HTML"},
        timeout=15,
    )
    if resp.ok:
        print("[OK] Telegram 消息已发送")
    else:
        print(f"[ERR] Telegram 失败 {resp.status_code}: {resp.text[:200]}")


# ══════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════
def main():
    print("═" * 54)
    print("  猎人系统 · 住宅代理版（单次执行）")
    print("═" * 54)

    # A. 验证代理
    print("\n[A] 验证住宅代理...")
    proxy_ip = verify_proxy()

    # B. 初始化 ccxt
    print("\n[B] 初始化 ccxt → Binance 合约...")
    exchange = make_exchange()

    # 加载市场（必须先调用）
    print("  → 加载市场列表...")
    try:
        exchange.load_markets()
        print(f"  [OK] 市场加载完成，共 {len(exchange.markets)} 个交易对")
    except Exception as e:
        print(f"\n[FATAL] 市场加载失败（代理或网络问题）: {e}")
        sys.exit(1)

    # 核心标的价格 + OI
    print("\n  核心标的实时数据：")
    key_tickers = get_key_tickers(exchange)

    # C. 全市场涨跌榜
    print("\n[C] 获取合约 24h 涨跌幅榜...")
    gainers, losers = get_futures_rankings(exchange)
    if gainers:
        print("  涨幅 Top 3:", [(g["symbol"], f"{g['pct']:.2f}%") for g in gainers[:3]])
    if losers:
        print("  跌幅 Top 3:", [(l["symbol"], f"{l['pct']:.2f}%") for l in losers[:3]])

    # 构建并推送
    print("\n[D] 推送 Telegram 报告...")
    msg = build_message(proxy_ip, key_tickers, gainers, losers)
    send_telegram(msg)

    print("\n" + "═" * 54)
    print("  ✅ 完成")
    print("═" * 54)


if __name__ == "__main__":
    main()
