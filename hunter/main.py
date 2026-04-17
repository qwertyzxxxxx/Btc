"""
main.py — 启动入口
设置日志 → 发开机消息 → 进入扫描循环
心跳：每4小时整点（北京时间 00/04/08/12/16/20 时）发状态到TG
日报：每天北京时间 20:00 发每日复盘到TG
"""
import sys
import os
import time
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta, date

# 让Python能找到同目录的模块
sys.path.insert(0, str(Path(__file__).parent))

# ── 防止多实例同时运行 ──────────────────────────────────
LOCK_FILE = Path("/tmp/signal_hunter.lock")

def _acquire_lock() -> bool:
    if LOCK_FILE.exists():
        try:
            old_pid = int(LOCK_FILE.read_text().strip())
            os.kill(old_pid, 0)
            return False
        except (ProcessLookupError, ValueError):
            pass
    LOCK_FILE.write_text(str(os.getpid()))
    return True

def _release_lock():
    try:
        LOCK_FILE.unlink(missing_ok=True)
    except Exception:
        pass

def _handle_signal(sig, frame):
    log.info(f"[锁] 收到信号 {sig}，释放锁并退出")
    _release_lock()
    sys.exit(0)


from hunter  import scan_all, get_and_reset_stats
from notifier import send
from config   import TG_MAJOR, SCAN_INTERVAL_SEC
import tracker
from learner  import Learner

_learner = Learner()
_last_weekly_date: date | None = None

# ══════════════════════════════════════
# 日志配置
# ══════════════════════════════════════
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.FileHandler(
            Path(__file__).parent.parent / "bot.log",
            encoding="utf-8"
        ),
        logging.StreamHandler(sys.stdout),
    ]
)
log = logging.getLogger(__name__)

# ══════════════════════════════════════
# 北京时间工具
# ══════════════════════════════════════
BJT = timezone(timedelta(hours=8))

def _bjt_now() -> datetime:
    return datetime.now(BJT)

# ── 心跳：每4小时一个槽 (slot 0=00:00, 1=04:00, ... 5=20:00) ──
def _hb_slot(now: datetime) -> int:
    return now.hour // 4

def _next_hb_str(now: datetime) -> str:
    """计算下一个4小时整点的北京时间字符串"""
    next_hour = (_hb_slot(now) + 1) * 4
    if next_hour >= 24:
        next_dt = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0)
    else:
        next_dt = now.replace(hour=next_hour, minute=0, second=0, microsecond=0)
    return next_dt.strftime("%m-%d %H:%M")

# ══════════════════════════════════════
# 运行状态（模块级）
# ══════════════════════════════════════
_start_time:      datetime | None = None
_scan_count:      int             = 0
_last_hb_slot:    int             = -1
_last_daily_date: date | None     = None
_last_scan_time:  datetime | None = None


# ══════════════════════════════════════
# 心跳推送
# ══════════════════════════════════════

def _maybe_heartbeat():
    global _scan_count, _last_hb_slot, _last_scan_time

    now  = _bjt_now()
    slot = _hb_slot(now)

    # 同一个4小时槽不重复发
    if slot == _last_hb_slot:
        return

    _last_hb_slot = slot

    # 获取hunter统计并重置
    stats = get_and_reset_stats()

    # 计算运行时长
    elapsed = now - _start_time if _start_time else timedelta()
    hours   = int(elapsed.total_seconds() // 3600)
    mins    = int((elapsed.total_seconds() % 3600) // 60)

    start_str     = _start_time.strftime("%m-%d %H:%M") if _start_time else "-"
    last_scan_str = _last_scan_time.strftime("%m-%d %H:%M") if _last_scan_time else "-"
    now_str       = now.strftime("%m-%d %H:%M")

    msg = (
        f"🟢 <b>机器人运行中</b>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"运行时长：{hours}小时{mins}分钟\n"
        f"本次启动：{start_str}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"过去4小时：\n"
        f"扫描次数：{_scan_count} 次\n"
        f"推送信号：{stats['signals']} 个\n"
        f"丢弃信号：{stats['discards']} 个（未达标准）\n"
        f"━━━━━━━━━━━━━━━\n"
        f"监控币种：BTC/ETH/SOL + 山寨榜30个\n"
        f"最后扫描：{last_scan_str}\n"
        f"🕐 {now_str}"
    )
    send(TG_MAJOR, msg)
    _scan_count = 0   # 重置扫描计数（只统计下一个4小时窗口）
    log.info(f"[心跳] 状态消息已发送（槽{slot}）")


# ══════════════════════════════════════
# 每日复盘推送
# ══════════════════════════════════════

def _maybe_daily():
    global _last_daily_date

    now   = _bjt_now()
    today = now.date()

    # 仅在20:00槽（slot=5）且今天未发过时触发
    if _hb_slot(now) != 5:
        return
    if _last_daily_date == today:
        return

    _last_daily_date = today
    tracker.send_daily_report()
    log.info("[日报] 每日复盘已触发")


# ══════════════════════════════════════
# 每周日 20:00 学习复盘 + 异常检测每4小时
# ══════════════════════════════════════

def _maybe_weekly():
    """每周日 20:00 槽运行一次（同一天不重复）"""
    global _last_weekly_date
    now = _bjt_now()
    if now.weekday() != 6:           # 6=周日
        return
    if _hb_slot(now) != 5:           # 20:00 槽
        return
    if _last_weekly_date == now.date():
        return
    _last_weekly_date = now.date()
    try:
        _learner.run_weekly()
    except Exception as e:
        log.error(f"[learner] 周复盘异常: {e}")


def _run_anomaly_check():
    """每次心跳一起跑（每4小时一次）"""
    try:
        _learner._check_anomalies()
    except Exception as e:
        log.error(f"[learner] 异常检测失败: {e}")


# ══════════════════════════════════════
# 主入口
# ══════════════════════════════════════

def main():
    global _start_time, _scan_count, _last_hb_slot, _last_scan_time
    import signal as _signal
    import atexit

    if not _acquire_lock():
        existing = LOCK_FILE.read_text().strip()
        log.warning(f"[锁] 已有实例运行中（PID={existing}），本进程退出，不发Telegram通知")
        sys.exit(0)

    atexit.register(_release_lock)
    _signal.signal(_signal.SIGTERM, _handle_signal)
    _signal.signal(_signal.SIGINT,  _handle_signal)

    _start_time   = _bjt_now()
    _last_hb_slot = -1   # 让下一个4小时整点正常触发心跳

    log.info("=" * 55)
    log.info("信号猎手启动")
    log.info(f"扫描间隔：{SCAN_INTERVAL_SEC}秒")
    log.info("=" * 55)

    # 启动订阅机器人（long-poll，daemon 线程）
    try:
        from bot_server import start_polling
        start_polling()
    except Exception as e:
        log.error(f"[bot] 订阅服务启动失败（不影响信号扫描）: {e}")

    now_str      = _start_time.strftime("%m-%d %H:%M")
    next_hb_str  = _next_hb_str(_start_time)

    send(
        TG_MAJOR,
        f"✅ <b>信号猎手上线</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"启动时间：{now_str}\n"
        f"下次心跳：{next_hb_str}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"监控中：BTC / ETH / SOL + 山寨榜30个"
    )

    # 主循环
    while True:
        try:
            scan_all()
            _scan_count  += 1
            _last_scan_time = _bjt_now()
        except Exception as e:
            log.error(f"主循环异常（跳过本轮继续）: {e}")

        # 检查心跳 / 日报 / 周报 / 异常
        try:
            _maybe_heartbeat()
            _maybe_daily()
            _maybe_weekly()
        except Exception as e:
            log.error(f"心跳/日报异常: {e}")

        # 异常检测随心跳节奏（每轮都跑，learner 内部会去重）
        _run_anomaly_check()

        log.info(f"等待 {SCAN_INTERVAL_SEC}秒 后下次扫描...")
        time.sleep(SCAN_INTERVAL_SEC)


if __name__ == "__main__":
    while True:
        try:
            main()
        except SystemExit:
            # 正常退出（锁冲突 / SIGTERM / SIGINT）
            break
        except Exception as e:
            log.error(f"[守护] 主进程崩溃: {e}")
            log.error("[守护] 5秒后自动重启...")
            try:
                send(
                    TG_MAJOR,
                    f"⚠️ <b>机器人异常重启</b>\n"
                    f"━━━━━━━━━━━━━━━\n"
                    f"原因：{str(e)[:120]}\n"
                    f"5秒后自动恢复..."
                )
            except Exception:
                pass
            _release_lock()
            time.sleep(5)
