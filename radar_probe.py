"""
radar_probe.py
──────────────
猎人系统：实时行情探测报告（单次执行，运行后自动退出）

数据来源（全部无地区限制）：
  现货价格    → CoinGecko /simple/price
  24h 涨跌榜  → CoinGecko /coins/markets（覆盖 250+ 币种）
  推送        → Telegram Bot API

注意事项：
  TELEGRAM_CHAT_ID 必须是你本人的 Telegram 个人 Chat ID（正整数），
  不能是 Bot 的 ID。获取方式见脚本末尾的 get_my_chat_id() 函数。
"""

import os
import sys
import time
import requests
from datetime import datetime, timezone

# ── 密钥 ──────────────────────────────────────────────────────
TG_TOKEN   = os.environ["TELEGRAM_BOT_TOKEN"]
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

COINGECKO_URL = "https://api.coingecko.com/api/v3"
TG_API_URL    = f"https://api.telegram.org/bot{TG_TOKEN}"

# CoinGecko ID 映射（现货价格）
SPOT_IDS = {
    "BTCUSDT": "bitcoin",
    "ETHUSDT": "ethereum",
    "SOLUSDT": "solana",
}


# ══════════════════════════════════════════════════════════════
# 辅助：CoinGecko GET，含 429 自动退避重试
# ══════════════════════════════════════════════════════════════
def _cg_get(url: str, params: dict = None, max_tries: int = 4) -> dict | list:
    """遇到 429 自动等待重试，最多 max_tries 次。"""
    for attempt in range(max_tries):
        resp = requests.get(url, params=params, timeout=15)
        if resp.status_code == 429:
            wait = 15 * (attempt + 1)
            print(f"  [429] CoinGecko 限速，等待 {wait}s (第{attempt+1}/{max_tries}次)...")
            time.sleep(wait)
            continue
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError(f"CoinGecko 限速：{max_tries} 次重试均失败，请稍后再运行脚本。")


# ══════════════════════════════════════════════════════════════
# 1. 现货价格（CoinGecko /simple/price）
# ══════════════════════════════════════════════════════════════
def get_spot_prices() -> dict[str, float]:
    print("  → CoinGecko /simple/price")
    ids = ",".join(SPOT_IDS.values())
    try:
        data = _cg_get(f"{COINGECKO_URL}/simple/price", {"ids": ids, "vs_currencies": "usd"})
        return {
            sym: float(data.get(cg_id, {}).get("usd", 0))
            for sym, cg_id in SPOT_IDS.items()
        }
    except Exception as e:
        print(f"  [WARN] 现货价格获取失败: {e}")
        return {sym: 0.0 for sym in SPOT_IDS}


# ══════════════════════════════════════════════════════════════
# 2. 24h 涨跌榜（CoinGecko /coins/markets）
#    每次最多拉取 250 币种（2 页 × 125），取涨跌幅 Top/Bottom 10
# ══════════════════════════════════════════════════════════════
def get_market_movers() -> tuple[list[dict], list[dict]]:
    """
    返回 (gainers_top10, losers_top10)
    每项：{"symbol": str, "pct": float, "price": float, "name": str}
    """
    print("  → CoinGecko /coins/markets（2 页，共 250 币）")
    all_coins: list[dict] = []

    for page in range(1, 3):    # 第 1、2 页各 125 条
        params = {
            "vs_currency"          : "usd",
            "order"                : "market_cap_desc",
            "per_page"             : 125,
            "page"                 : page,
            "price_change_percentage": "24h",
            "sparkline"            : "false",
        }
        fetched = False
        for attempt in range(3):   # 最多重试 3 次
            try:
                data = _cg_get(f"{COINGECKO_URL}/coins/markets", params=params, max_tries=3)
                if isinstance(data, list):
                    all_coins.extend(data)
                    print(f"    第{page}页 获取 {len(data)} 条")
                fetched = True
                break
            except Exception as e:
                print(f"  [WARN] 第{page}页拉取失败: {e}")
                break
        if not fetched:
            print(f"  [SKIP] 第{page}页 3 次重试均失败，跳过")
        if page < 2:
            time.sleep(2)   # 页间间隔，避免触发限速

    # 转换结构
    movers = []
    for c in all_coins:
        pct = c.get("price_change_percentage_24h")
        if pct is None:
            continue
        movers.append({
            "symbol": (c.get("symbol") or "").upper() + "USDT",
            "name"  : c.get("name", ""),
            "pct"   : float(pct),
            "price" : float(c.get("current_price") or 0),
        })

    gainers = sorted(movers, key=lambda x: x["pct"], reverse=True)[:10]
    losers  = sorted(movers, key=lambda x: x["pct"])[:10]
    print(f"  共解析 {len(movers)} 个有效币种")
    return gainers, losers


# ══════════════════════════════════════════════════════════════
# 3. 格式化消息
# ══════════════════════════════════════════════════════════════
def _fmt(price: float) -> str:
    if price >= 1000:
        return f"{price:,.2f}"
    if price >= 1:
        return f"{price:.4f}"
    return f"{price:.6f}"


def build_message(
    spot   : dict[str, float],
    gainers: list[dict],
    losers : list[dict],
) -> str:
    from datetime import timedelta
    utc_now = datetime.now(timezone.utc)
    cst_now = utc_now + timedelta(hours=8)   # 北京时间 = UTC+8
    time_str = (
        f"🕐 {cst_now.strftime('%Y-%m-%d %H:%M:%S')} 北京时间\n"
        f"   ({utc_now.strftime('%H:%M:%S')} UTC)"
    )

    spot_block = (
        f"  BTC  <code>{_fmt(spot.get('BTCUSDT', 0))}</code> USD\n"
        f"  ETH  <code>{_fmt(spot.get('ETHUSDT', 0))}</code> USD\n"
        f"  SOL  <code>{_fmt(spot.get('SOLUSDT', 0))}</code> USD\n"
        f"  <i>实时报价 · 数据源：CoinGecko</i>"
    )

    def rank_block(items: list[dict]) -> str:
        if not items:
            return "  暂无数据\n"
        lines = ""
        for i, it in enumerate(items, 1):
            sym  = it["symbol"].replace("USDT", "")
            sign = "+" if it["pct"] >= 0 else ""
            lines += (
                f"  {i:>2}. {sym:<10}"
                f"<code>{sign}{it['pct']:.2f}%</code>  "
                f"<code>{_fmt(it['price'])}</code>\n"
            )
        return lines

    return (
        f"{time_str}\n"
        "🚀 <b>猎人系统：实时行情探测报告</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📌 <b>主流现货价格</b>\n"
        f"{spot_block}\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🟢 <b>24h 涨幅榜 Top 10</b>\n"
        f"{rank_block(gainers)}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔴 <b>24h 跌幅榜 Top 10</b>\n"
        f"{rank_block(losers)}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━"
    )


# ══════════════════════════════════════════════════════════════
# 4. Telegram 发送
# ══════════════════════════════════════════════════════════════
def send_telegram(text: str) -> bool:
    try:
        resp = requests.post(
            f"{TG_API_URL}/sendMessage",
            json={"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=15,
        )
        data = resp.json()
        if resp.ok:
            print("[OK] Telegram 消息已发送")
            return True

        err = data.get("description", "未知错误")
        print(f"[ERR] Telegram 失败: {err}")

        # 针对常见错误给出明确提示
        if "bots can't send messages to bots" in err:
            print()
            print("  ┌─ 配置问题：TELEGRAM_CHAT_ID 不正确 ────────────────────")
            print("  │  你的 Chat ID 当前指向一个 Bot，而不是你的个人账户。")
            print("  │  请按以下步骤获取你的个人 Chat ID：")
            print("  │")
            print("  │  1. 在 Telegram 中向你的 Bot 发送任意一条消息（如 /start）")
            print("  │  2. 在浏览器打开：")
            print(f"  │     https://api.telegram.org/bot{TG_TOKEN}/getUpdates")
            print("  │  3. 在返回的 JSON 中找到：")
            print('  │     result[0]["message"]["from"]["id"]')
            print("  │  4. 将该数字更新到 Replit Secrets → TELEGRAM_CHAT_ID")
            print("  └───────────────────────────────────────────────────────")
        elif "chat not found" in err:
            print("  提示：Bot 尚未与你的账户建立会话，请先在 Telegram 向 Bot 发送 /start。")
        elif "Unauthorized" in err:
            print("  提示：TELEGRAM_BOT_TOKEN 无效，请检查是否复制完整。")

        return False
    except Exception as e:
        print(f"[ERR] Telegram 网络异常: {e}")
        return False


# ══════════════════════════════════════════════════════════════
# 辅助：打印最近对话的 Chat ID（调试用）
# ══════════════════════════════════════════════════════════════
def print_chat_ids():
    """
    调用 getUpdates 列出最近与 Bot 对话的 Chat ID。
    使用方式：在 main() 最开始调用 print_chat_ids() 查看正确的 ID。
    """
    try:
        resp = requests.get(f"{TG_API_URL}/getUpdates", timeout=10)
        updates = resp.json().get("result", [])
        if not updates:
            print("[getUpdates] 暂无消息记录。请先在 Telegram 向 Bot 发送 /start，再运行此脚本。")
            return
        print("[getUpdates] 检测到以下 Chat ID：")
        seen = set()
        for upd in updates:
            msg  = upd.get("message") or upd.get("channel_post") or {}
            chat = msg.get("chat", {})
            cid  = chat.get("id")
            name = chat.get("first_name") or chat.get("title") or "未知"
            if cid and cid not in seen:
                print(f"  Chat ID = {cid}  名称 = {name}")
                seen.add(cid)
    except Exception as e:
        print(f"[getUpdates] 查询失败: {e}")


# ══════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════
def main():
    print("═" * 54)
    print("  猎人系统 · 行情探测报告（单次执行）")
    print("═" * 54)

    # 若 Chat ID 存疑，先打印可用 ID（调试时取消注释）
    # print_chat_ids()

    # 1. 现货价格
    print("\n[1/4] 获取主流现货价格...")
    spot = get_spot_prices()
    for sym, px in spot.items():
        print(f"  {sym}: {_fmt(px)}")

    # 2. 24h 涨跌榜
    print("\n[2/4] 获取 24h 涨跌榜数据...")
    gainers, losers = get_market_movers()
    if gainers:
        print("  涨幅 Top 3:", [(g["symbol"], f"{g['pct']:.2f}%") for g in gainers[:3]])
    if losers:
        print("  跌幅 Top 3:", [(l["symbol"], f"{l['pct']:.2f}%") for l in losers[:3]])

    # 3. 格式化
    print("\n[3/4] 格式化消息...")
    msg = build_message(spot, gainers, losers)

    # 4. 推送 Telegram
    print("\n[4/4] 推送 Telegram...")
    ok = send_telegram(msg)

    print("\n" + "═" * 54)
    print("  ✅ 全部完成！" if ok else "  ❌ 请根据上方提示修复配置后重试。")
    print("═" * 54)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
