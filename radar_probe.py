"""
radar_probe.py
──────────────
猎人系统：实时行情探测报告（单次执行，运行后自动退出）

功能：
  1. 读取 Binance / Telegram 密钥
  2. 获取 BTC / ETH / SOL 实时现货价格
  3. 获取 Binance 永续合约全市场 24h 涨跌幅
     → 涨幅榜 Top 10 / 跌幅榜 Top 10
  4. 格式化并推送 Telegram 消息
"""

import os
import sys
import requests

# ── 密钥 ──────────────────────────────────────────────────────
BINANCE_KEY    = os.environ.get("BINANCE_KEY", "")
BINANCE_SECRET = os.environ.get("BINANCE_SECRET", "")
TG_TOKEN       = os.environ["TELEGRAM_BOT_TOKEN"]
TG_CHAT_ID     = os.environ["TELEGRAM_CHAT_ID"]

BINANCE_SPOT_URL    = "https://api.binance.com"
BINANCE_FUTURES_URL = "https://fapi.binance.com"
TG_API_URL          = f"https://api.telegram.org/bot{TG_TOKEN}"


# ══════════════════════════════════════════════════════════════
# 辅助：带地区限制检测的 GET
# ══════════════════════════════════════════════════════════════
def _safe_get(url: str, **kwargs) -> requests.Response:
    """
    发起 GET 请求，若返回 451（地区访问限制）则抛出友好提示。
    Binance 对部分 IP（如云服务器）返回 451，需在本地或有权限的网络运行。
    """
    resp = requests.get(url, **kwargs)
    if resp.status_code == 451:
        raise RuntimeError(
            f"HTTP 451：Binance 对当前 IP 限制访问（地区/合规限制）。\n"
            f"  请在本地终端或非受限 VPS 上运行此脚本。\n"
            f"  URL: {url}"
        )
    resp.raise_for_status()
    return resp


# ══════════════════════════════════════════════════════════════
# 1. 获取现货实时价格（BTC / ETH / SOL）
# ══════════════════════════════════════════════════════════════
def get_spot_prices(symbols: list[str]) -> dict[str, float]:
    prices = {}
    for sym in symbols:
        try:
            resp = _safe_get(
                f"{BINANCE_SPOT_URL}/api/v3/ticker/price",
                params={"symbol": sym},
                timeout=8,
            )
            prices[sym] = float(resp.json()["price"])
        except RuntimeError as e:
            print(f"\n[GEO-BLOCK] {e}")
            sys.exit(2)
        except Exception as e:
            print(f"[WARN] {sym} 价格获取失败: {e}")
            prices[sym] = 0.0
    return prices


# ══════════════════════════════════════════════════════════════
# 2. 获取永续合约全市场 24h 涨跌幅
# ══════════════════════════════════════════════════════════════
def get_futures_24h() -> list[dict]:
    """
    返回永续合约（USDT 本位）的涨跌幅列表，每项包含：
      symbol   : 交易对名称
      pct      : 24h 涨跌幅（%，已乘 100）
      price    : 当前价格
    """
    try:
        resp = _safe_get(
            f"{BINANCE_FUTURES_URL}/fapi/v1/ticker/24hr",
            timeout=12,
        )
    except RuntimeError as e:
        print(f"\n[GEO-BLOCK] {e}")
        sys.exit(2)
    raw = resp.json()

    result = []
    for item in raw:
        sym = item.get("symbol", "")
        # 只保留 USDT 永续合约，排除季度合约（含下划线日期的合约）
        if not sym.endswith("USDT"):
            continue
        # 排除季度交割合约（币安季度合约命名含 "_"，如 BTCUSDT_240329）
        if "_" in sym:
            continue
        try:
            pct   = float(item.get("priceChangePercent", 0))
            price = float(item.get("lastPrice", 0))
            result.append({
                "symbol": sym,
                "pct"   : pct,
                "price" : price,
            })
        except (ValueError, TypeError):
            continue

    return result


# ══════════════════════════════════════════════════════════════
# 3. 格式化消息
# ══════════════════════════════════════════════════════════════
def _price_str(price: float) -> str:
    """自适应小数位：高价用 2 位，低价用 4-6 位"""
    if price >= 100:
        return f"{price:,.2f}"
    if price >= 1:
        return f"{price:.4f}"
    return f"{price:.6f}"


def build_message(
    spot_prices : dict[str, float],
    gainers     : list[dict],
    losers      : list[dict],
) -> str:
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    # ── 主流价 ──────────────────────────────────────────────
    spot_lines = (
        f"  BTC  <code>{_price_str(spot_prices.get('BTCUSDT', 0))}</code> USDT\n"
        f"  ETH  <code>{_price_str(spot_prices.get('ETHUSDT', 0))}</code> USDT\n"
        f"  SOL  <code>{_price_str(spot_prices.get('SOLUSDT', 0))}</code> USDT"
    )

    # ── 涨幅榜 ──────────────────────────────────────────────
    gainer_lines = ""
    for i, item in enumerate(gainers, 1):
        coin = item["symbol"].replace("USDT", "")
        gainer_lines += (
            f"  {i:>2}. {coin:<10}"
            f"<code>+{item['pct']:.2f}%</code>  "
            f"<code>{_price_str(item['price'])}</code>\n"
        )

    # ── 跌幅榜 ──────────────────────────────────────────────
    loser_lines = ""
    for i, item in enumerate(losers, 1):
        coin = item["symbol"].replace("USDT", "")
        loser_lines += (
            f"  {i:>2}. {coin:<10}"
            f"<code>{item['pct']:.2f}%</code>  "
            f"<code>{_price_str(item['price'])}</code>\n"
        )

    return (
        "🚀 <b>猎人系统：实时行情探测报告</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📌 <b>主流现货价格</b>\n"
        f"{spot_lines}\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🟢 <b>永续合约涨幅榜 Top 10（24h）</b>\n"
        f"{gainer_lines}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔴 <b>永续合约跌幅榜 Top 10（24h）</b>\n"
        f"{loser_lines}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏱  {now}"
    )


# ══════════════════════════════════════════════════════════════
# 4. 发送 Telegram 消息
# ══════════════════════════════════════════════════════════════
def send_telegram(text: str) -> bool:
    resp = requests.post(
        f"{TG_API_URL}/sendMessage",
        json={
            "chat_id"   : TG_CHAT_ID,
            "text"      : text,
            "parse_mode": "HTML",
        },
        timeout=15,
    )
    if resp.ok:
        print("[OK] Telegram 消息已发送")
        return True
    print(f"[ERR] Telegram 发送失败: {resp.status_code}  {resp.text}")
    return False


# ══════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════
def main():
    print("═" * 50)
    print("  猎人系统 · 行情探测报告（单次执行）")
    print("═" * 50)

    # 1. 现货价格
    print("[1/4] 获取主流现货价格...")
    spot = get_spot_prices(["BTCUSDT", "ETHUSDT", "SOLUSDT"])
    print(f"  BTC={spot['BTCUSDT']:.2f}  ETH={spot['ETHUSDT']:.2f}  SOL={spot['SOLUSDT']:.4f}")

    # 2. 永续合约涨跌幅
    print("[2/4] 获取永续合约 24h 涨跌幅...")
    futures = get_futures_24h()
    print(f"  共获取 {len(futures)} 个永续合约数据")

    # 3. 排序 & 截取 Top 10
    print("[3/4] 排序并筛选榜单...")
    sorted_desc = sorted(futures, key=lambda x: x["pct"], reverse=True)
    gainers     = sorted_desc[:10]
    losers      = sorted(futures, key=lambda x: x["pct"])[:10]

    print("  涨幅榜 Top 3:", [(g["symbol"], f"{g['pct']:.2f}%") for g in gainers[:3]])
    print("  跌幅榜 Top 3:", [(l["symbol"], f"{l['pct']:.2f}%") for l in losers[:3]])

    # 4. 发送 Telegram
    print("[4/4] 格式化并推送 Telegram...")
    msg = build_message(spot, gainers, losers)
    ok  = send_telegram(msg)

    print("═" * 50)
    print("  完成。" if ok else "  消息发送失败，请检查 Bot Token 和 Chat ID。")
    print("═" * 50)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
