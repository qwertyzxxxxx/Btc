"""
bot_server.py — Telegram 订阅机器人（long-poll）
用户发 /start 选择类型后，信号直接 DM 给用户，不再用频道。

公开接口：
  - start_polling()           主进程调用一次，启动后台线程
  - get_subscribers(sub_type) 给 notifier 广播用
  - save_subscriber / remove_subscriber 内部使用

订阅类型常量：sub_major / sub_alt / sub_all
"""
import os
import json
import time
import sqlite3
import logging
import threading
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path

log = logging.getLogger(__name__)
BJT = timezone(timedelta(hours=8))

TG_TOKEN    = os.getenv("TELEGRAM_BOT_TOKEN", "")
HUNTER_DIR  = Path(__file__).parent
DB_PATH     = HUNTER_DIR / "subscribers.db"
OFFSET_FILE = HUNTER_DIR / "tg_offset.txt"
API         = f"https://api.telegram.org/bot{TG_TOKEN}"

SUB_LABEL = {
    "sub_major": "🔵 主流币（BTC/ETH/SOL）",
    "sub_alt":   "🔴 山寨币（涨跌榜Top30）",
    "sub_all":   "⭐ 全部信号",
}

# ══════════════════════════════════════
# SQLite
# ══════════════════════════════════════

def _conn():
    c = sqlite3.connect(DB_PATH, timeout=5)
    c.execute("""CREATE TABLE IF NOT EXISTS subscribers (
        user_id    INTEGER PRIMARY KEY,
        username   TEXT,
        first_name TEXT,
        sub_type   TEXT,
        chat_id    INTEGER,
        joined_at  TEXT
    )""")
    return c


def save_subscriber(user_id: int, username: str, first_name: str,
                    sub_type: str, chat_id: int):
    with _conn() as c:
        c.execute(
            """INSERT OR REPLACE INTO subscribers
               (user_id, username, first_name, sub_type, chat_id, joined_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (user_id, username or "", first_name or "", sub_type, chat_id,
             datetime.now(BJT).strftime("%Y-%m-%d %H:%M")),
        )


def remove_subscriber(user_id: int):
    with _conn() as c:
        c.execute("DELETE FROM subscribers WHERE user_id=?", (user_id,))


def get_subscribers(sub_type: str) -> list[int]:
    """供 notifier.broadcast 使用；任何异常都返回空列表，绝不阻断推送"""
    try:
        with _conn() as c:
            rows = c.execute(
                "SELECT chat_id FROM subscribers WHERE sub_type=?",
                (sub_type,),
            ).fetchall()
            return [int(r[0]) for r in rows if r[0] is not None]
    except Exception as e:
        log.warning(f"[bot] 查询订阅者失败: {e}")
        return []


# ══════════════════════════════════════
# Telegram 收发（独立于 notifier，避免循环依赖）
# ══════════════════════════════════════

def _send_message(chat_id, text: str, reply_markup: dict | None = None):
    if not TG_TOKEN:
        return
    body = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        body["reply_markup"] = json.dumps(reply_markup)
    try:
        requests.post(f"{API}/sendMessage", json=body, timeout=10)
    except Exception as e:
        log.warning(f"[bot] 回复失败: {e}")


def _answer_callback(cb_id: str):
    if not TG_TOKEN:
        return
    try:
        requests.post(f"{API}/answerCallbackQuery",
                      json={"callback_query_id": cb_id}, timeout=5)
    except Exception:
        pass


# ══════════════════════════════════════
# 命令处理
# ══════════════════════════════════════

START_KB = {
    "inline_keyboard": [
        [{"text": SUB_LABEL["sub_major"], "callback_data": "sub_major"}],
        [{"text": SUB_LABEL["sub_alt"],   "callback_data": "sub_alt"}],
        [{"text": SUB_LABEL["sub_all"],   "callback_data": "sub_all"}],
    ]
}

WELCOME = (
    "👋 欢迎使用<b>信号猎手</b>\n"
    "━━━━━━━━━━━━━━━\n"
    "请选择想订阅的信号类型："
)

HELP_TEXT = (
    "📖 <b>使用说明</b>\n"
    "━━━━━━━━━━━━━━━\n"
    "/start  选择订阅类型\n"
    "/stop   取消订阅\n"
    "/help   显示本帮助\n"
    "━━━━━━━━━━━━━━━\n"
    "📬 信号会直接发送到这里\n"
    "无需加入任何频道"
)


def _handle_text(chat_id, user: dict, text: str):
    uid = user.get("id")
    if not uid:
        return
    if text == "/start":
        _send_message(chat_id, WELCOME, START_KB)
    elif text == "/stop":
        remove_subscriber(uid)
        _send_message(chat_id,
                      "👋 已取消订阅\n随时发 /start 重新订阅")
    elif text == "/help":
        _send_message(chat_id, HELP_TEXT)


def _handle_callback(cb: dict):
    cb_id   = cb.get("id", "")
    data    = cb.get("data", "")
    user    = cb.get("from", {})
    msg     = cb.get("message", {})
    chat_id = msg.get("chat", {}).get("id")

    if data not in SUB_LABEL or not chat_id:
        _answer_callback(cb_id)
        return

    save_subscriber(
        user.get("id", 0),
        user.get("username", ""),
        user.get("first_name", ""),
        data,
        int(chat_id),
    )
    label = SUB_LABEL[data]
    _send_message(chat_id,
        f"✅ <b>订阅成功！</b>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"你选择了：<b>{label}</b>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"📬 信号会直接发送到这里\n"
        f"无需加入任何频道\n"
        f"━━━━━━━━━━━━━━━\n"
        f"发 /stop 随时取消订阅\n"
        f"发 /help 查看使用说明")
    _answer_callback(cb_id)


# ══════════════════════════════════════
# Long-poll 循环
# ══════════════════════════════════════

def _read_offset() -> int:
    try:
        return int(OFFSET_FILE.read_text().strip())
    except Exception:
        return 0


def _write_offset(o: int):
    try:
        OFFSET_FILE.write_text(str(o))
    except Exception:
        pass


def _poll_loop():
    log.info("[bot] long-poll 已启动")
    offset = _read_offset()
    while True:
        if not TG_TOKEN:
            time.sleep(60)
            continue
        try:
            r = requests.get(
                f"{API}/getUpdates",
                params={"offset": offset, "timeout": 50},
                timeout=60,
            )
            data = r.json()
            for upd in data.get("result", []) or []:
                offset = int(upd["update_id"]) + 1
                try:
                    if "message" in upd:
                        m = upd["message"]
                        chat_id = m.get("chat", {}).get("id")
                        text = (m.get("text") or "").strip()
                        if chat_id and text:
                            _handle_text(chat_id, m.get("from", {}), text)
                    elif "callback_query" in upd:
                        _handle_callback(upd["callback_query"])
                except Exception as e:
                    log.error(f"[bot] 处理 update 失败: {e}")
            _write_offset(offset)
        except requests.exceptions.ReadTimeout:
            # 长轮询正常超时
            continue
        except Exception as e:
            log.warning(f"[bot] poll 异常: {e}")
            time.sleep(5)


_started = False


def start_polling():
    """主进程入口处调用；幂等。"""
    global _started
    if _started:
        return
    if not TG_TOKEN:
        log.warning("[bot] 缺少 TELEGRAM_BOT_TOKEN，订阅机器人不启动")
        return
    _started = True
    threading.Thread(target=_poll_loop, daemon=True, name="tg-bot").start()
    log.info("[bot] 订阅服务已启动（DB=%s）", DB_PATH)
