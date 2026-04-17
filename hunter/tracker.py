"""
tracker.py — 信号记录 + 胜率统计 + 每日复盘
独立文件，不影响现有信号逻辑
"""
import csv
import uuid
import logging
from datetime import datetime, timezone, timedelta, date
from pathlib import Path

log = logging.getLogger(__name__)

BJT = timezone(timedelta(hours=8))

def _bjt_now() -> datetime:
    return datetime.now(BJT)

CSV_PATH = Path(__file__).parent.parent / "signals.csv"

FIELDS = [
    "id", "time", "symbol", "direction",
    "entry", "sl", "tp1", "tp2", "tp3",
    "rr", "reason", "status",
    # ── 新增字段（learner 用） ──────────────
    "bjt_hour", "bjt_weekday", "trigger_count", "signal_mode",
    "actual_exit_price", "actual_exit_reason",
]

STATUS_ICON = {"WIN": "✅", "LOSS": "❌", "PENDING": "⏳", "EXPIRED": "⌛"}


# ══════════════════════════════════════
# CSV 读写
# ══════════════════════════════════════

def _ensure_csv():
    """CSV 不存在时自动创建；存在但缺新列时自动迁移"""
    if not CSV_PATH.exists():
        with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=FIELDS).writeheader()
        log.info("[tracker] signals.csv 已创建")
        return

    # ── 旧 CSV 自动迁移：补齐新字段 ─────────────────────
    with open(CSV_PATH, "r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        old_fields = reader.fieldnames or []
        if set(FIELDS) == set(old_fields):
            return
        rows = list(reader)
    for r in rows:
        for k in FIELDS:
            r.setdefault(k, "")
    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    log.info(f"[tracker] signals.csv 已迁移：补齐 {len(FIELDS)-len(old_fields)} 个字段")


def _read_all() -> list[dict]:
    _ensure_csv()
    with open(CSV_PATH, "r", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _write_all(rows: list[dict]):
    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


# ══════════════════════════════════════
# 写入信号
# ══════════════════════════════════════

def get_stats_by_type(signal_mode: str, days: int = 30) -> dict:
    """
    供 AI judge_signal 使用：返回某个 signal_mode 在 N 天内的胜率/样本数
    """
    _ensure_csv()
    cutoff = _bjt_now() - timedelta(days=days)
    win = loss = pending = 0
    if not CSV_PATH.exists():
        return {"signal_mode": signal_mode, "window_days": days,
                "wins": 0, "losses": 0, "pending": 0,
                "sample_size": 0, "win_rate": 0.0}
    with open(CSV_PATH, "r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("signal_mode") != signal_mode:
                continue
            try:
                t = datetime.strptime(r["time"], "%Y-%m-%d %H:%M") \
                    .replace(tzinfo=BJT)
                if t < cutoff:
                    continue
            except Exception:
                continue
            s = r.get("status")
            if s == "WIN":
                win += 1
            elif s == "LOSS":
                loss += 1
            else:
                pending += 1
    total = win + loss
    return {
        "signal_mode": signal_mode,
        "window_days": days,
        "wins": win,
        "losses": loss,
        "pending": pending,
        "sample_size": total,
        "win_rate": round(win / total * 100, 1) if total else 0.0,
    }


def save_signal(symbol: str, direction: str, levels: dict, reason: str = "",
                signal_mode: str = "", trigger_count: int = 0):
    """
    推送信号后立即调用，追加一行到 signals.csv
    """
    _ensure_csv()
    now = _bjt_now()
    row = {
        "id":              str(uuid.uuid4())[:8],
        "time":            now.strftime("%Y-%m-%d %H:%M"),
        "symbol":          symbol,
        "direction":       direction,
        "entry":           f"{float(levels['entry']):.4f}",
        "sl":              f"{float(levels['sl']):.4f}",
        "tp1":             f"{float(levels['tp1']):.4f}",
        "tp2":             f"{float(levels['tp2']):.4f}",
        "tp3":             f"{float(levels['tp3']):.4f}",
        "rr":              f"{float(levels['rr']):.2f}",
        "reason":          reason,
        "status":          "PENDING",
        "bjt_hour":        str(now.hour),
        "bjt_weekday":     str(now.weekday()),
        "trigger_count":   str(int(trigger_count)),
        "signal_mode":     signal_mode,
        "actual_exit_price":  "",
        "actual_exit_reason": "",
    }
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=FIELDS).writerow(row)
    log.info(f"[tracker] {symbol} {direction} 已记录 → signals.csv")


# ══════════════════════════════════════
# 状态检查（每日20:00调用）
# ══════════════════════════════════════

def check_and_update():
    """
    扫描所有 PENDING 信号，更新状态：
    WIN / LOSS / EXPIRED（超过48小时）
    """
    # 延迟导入，避免循环依赖
    from data import get_df

    rows   = _read_all()
    now    = _bjt_now()
    changed = 0

    for row in rows:
        if row["status"] != "PENDING":
            continue

        symbol    = row["symbol"]
        direction = row["direction"]
        sl        = float(row["sl"])
        tp1       = float(row["tp1"])

        # 解析信号时间
        try:
            sig_time = datetime.strptime(row["time"], "%Y-%m-%d %H:%M").replace(tzinfo=BJT)
        except ValueError:
            continue

        # 超过48小时 → EXPIRED
        if (now - sig_time).total_seconds() > 48 * 3600:
            row["status"] = "EXPIRED"
            row["actual_exit_reason"] = "EXPIRED"
            changed += 1
            log.info(f"[tracker] {symbol} {direction} 超过48h → EXPIRED")
            continue

        # 获取当前价格
        try:
            df = get_df(symbol, "1h", 2)
            if df is None or df.empty:
                continue
            price = float(df.iloc[-1]["close"])
        except Exception as e:
            log.warning(f"[tracker] {symbol} 获取价格失败: {e}")
            continue

        # WIN / LOSS 判断
        if direction == "LONG":
            if price >= tp1:
                row["status"] = "WIN"
                row["actual_exit_price"]  = f"{price:.4f}"
                row["actual_exit_reason"] = "TP1"
                changed += 1
                log.info(f"[tracker] {symbol} LONG 触达TP1 {tp1:.4f}（当前{price:.4f}）→ WIN")
            elif price <= sl:
                row["status"] = "LOSS"
                row["actual_exit_price"]  = f"{price:.4f}"
                row["actual_exit_reason"] = "SL"
                changed += 1
                log.info(f"[tracker] {symbol} LONG 触达SL {sl:.4f}（当前{price:.4f}）→ LOSS")
        else:  # SHORT
            if price <= tp1:
                row["status"] = "WIN"
                row["actual_exit_price"]  = f"{price:.4f}"
                row["actual_exit_reason"] = "TP1"
                changed += 1
                log.info(f"[tracker] {symbol} SHORT 触达TP1 {tp1:.4f}（当前{price:.4f}）→ WIN")
            elif price >= sl:
                row["status"] = "LOSS"
                row["actual_exit_price"]  = f"{price:.4f}"
                row["actual_exit_reason"] = "SL"
                changed += 1
                log.info(f"[tracker] {symbol} SHORT 触达SL {sl:.4f}（当前{price:.4f}）→ LOSS")

    if changed:
        _write_all(rows)
        log.info(f"[tracker] 状态更新完成，变化 {changed} 条")
    else:
        log.info("[tracker] 无状态变化")


# ══════════════════════════════════════
# 胜率统计
# ══════════════════════════════════════

def get_stats(today: date | None = None) -> dict:
    """
    返回今日 + 累计统计字典
    """
    rows      = _read_all()
    today_str = (today or _bjt_now().date()).strftime("%Y-%m-%d")

    today_win = today_loss = today_pending = 0
    all_win   = all_loss   = 0

    for row in rows:
        day    = row["time"][:10]
        status = row["status"]

        if day == today_str:
            if status == "WIN":     today_win     += 1
            elif status == "LOSS":  today_loss    += 1
            elif status == "PENDING": today_pending += 1

        if status == "WIN":   all_win  += 1
        if status == "LOSS":  all_loss += 1

    today_total = today_win + today_loss + today_pending
    today_rate  = today_win / (today_win + today_loss) * 100 if (today_win + today_loss) > 0 else 0
    all_rate    = all_win  / (all_win  + all_loss)  * 100  if (all_win  + all_loss)  > 0 else 0

    return {
        "today_total":   today_total,
        "today_win":     today_win,
        "today_loss":    today_loss,
        "today_pending": today_pending,
        "today_rate":    today_rate,
        "all_win":       all_win,
        "all_loss":      all_loss,
        "all_rate":      all_rate,
        "all_total":     all_win + all_loss,
        "recent":        rows[-5:],   # 最近5条记录
    }


# ══════════════════════════════════════
# 每日复盘推送
# ══════════════════════════════════════

def send_daily_report():
    """
    北京时间20:00由main.py调用
    先更新状态，再统计，再推送
    """
    from notifier import send
    from config   import TG_MAJOR

    check_and_update()
    stats = get_stats()

    recent_lines = ""
    for row in stats["recent"]:
        coin    = row["symbol"].replace("USDT", "")
        dir_cn  = "做多" if row["direction"] == "LONG" else "做空"
        icon    = STATUS_ICON.get(row["status"], "?")
        recent_lines += f"{coin} {dir_cn} → {icon} {row['status']}\n"

    if not recent_lines:
        recent_lines = "（今日暂无信号）\n"

    now_str = _bjt_now().strftime("%m-%d %H:%M")

    msg = (
        f"📊 <b>每日信号复盘</b>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"今日推送：{stats['today_total']} 个信号\n"
        f"✅ 胜：{stats['today_win']} 个\n"
        f"❌ 负：{stats['today_loss']} 个\n"
        f"⏳ 待定：{stats['today_pending']} 个\n"
        f"━━━━━━━━━━━━━━━\n"
        f"今日胜率：{stats['today_rate']:.0f}%\n"
        f"累计胜率：{stats['all_rate']:.0f}%（共{stats['all_total']}个信号）\n"
        f"累计 WIN：{stats['all_win']} 个 / LOSS：{stats['all_loss']} 个\n"
        f"━━━━━━━━━━━━━━━\n"
        f"最近信号：\n"
        f"{recent_lines}"
        f"━━━━━━━━━━━━━━━\n"
        f"🕐 {now_str}"
    )
    send(TG_MAJOR, msg)
    log.info("[tracker] 每日复盘已推送")
