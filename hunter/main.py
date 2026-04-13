"""
main.py — 启动入口
设置日志 → 发开机消息 → 进入5分钟扫描循环
防重复：通过 .hunter.lock 文件避免同时跑多个实例
"""
import sys
import os
import time
import logging
from pathlib import Path

# 让Python能找到同目录的模块
sys.path.insert(0, str(Path(__file__).parent))

# ── 防止多实例同时运行 ──────────────────────────────────
# 用绝对路径 /tmp/，避免相对路径在不同工作目录下重复创建
LOCK_FILE = Path("/tmp/signal_hunter.lock")

def _acquire_lock() -> bool:
    """尝试获取运行锁，返回 True 表示成功"""
    if LOCK_FILE.exists():
        try:
            old_pid = int(LOCK_FILE.read_text().strip())
            os.kill(old_pid, 0)   # 发 0 信号：只检查进程是否存在
            return False           # 进程还活着，拒绝重复启动
        except (ProcessLookupError, ValueError):
            pass  # 旧进程已死，可以覆盖锁
    LOCK_FILE.write_text(str(os.getpid()))
    return True

def _release_lock():
    try:
        LOCK_FILE.unlink(missing_ok=True)
    except Exception:
        pass

def _handle_signal(sig, frame):
    """SIGTERM / SIGINT：释放锁后干净退出"""
    log.info(f"[锁] 收到信号 {sig}，释放锁并退出")
    _release_lock()
    sys.exit(0)

from hunter  import scan_all
from notifier import send
from config   import TG_MAJOR, SCAN_INTERVAL_SEC

# ══════════════════════════════════════
# 日志配置：同时输出到 bot.log 和终端
# ══════════════════════════════════════
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.FileHandler(
            Path(__file__).parent.parent / "bot.log",  # 存到项目根目录
            encoding="utf-8"
        ),
        logging.StreamHandler(sys.stdout),
    ]
)

log = logging.getLogger(__name__)


def main():
    import signal as _signal

    # ── 防重复启动 ──────────────────────────────
    if not _acquire_lock():
        existing = LOCK_FILE.read_text().strip()
        log.warning(f"[锁] 已有实例运行中（PID={existing}），本进程退出，不发Telegram通知")
        sys.exit(0)

    # 注册退出时释放锁（正常退出 + 信号退出 + 崩溃退出）
    import atexit
    atexit.register(_release_lock)
    _signal.signal(_signal.SIGTERM, _handle_signal)
    _signal.signal(_signal.SIGINT,  _handle_signal)

    log.info("=" * 55)
    log.info("信号猎手启动")
    log.info(f"扫描间隔：{SCAN_INTERVAL_SEC}秒")
    log.info("=" * 55)

    # 发开机通知到Telegram
    send(
        TG_MAJOR,
        "✅ <b>信号猎手启动</b>\n"
        "━━━━━━━━━━━━━━━━━━━\n"
        "主流：BTC / ETH / SOL\n"
        "山寨：实时涨跌榜各Top15\n"
        "周期：4H+1H+15M三周期共振\n"
        "过滤：五关85%胜率标准\n"
        "推送：大白话版 + 后端技术版\n"
        "━━━━━━━━━━━━━━━━━━━\n"
        "🎯 宁可不做，不做错单"
    )

    # 主循环
    while True:
        try:
            scan_all()
        except Exception as e:
            log.error(f"主循环异常（跳过本轮继续）: {e}")

        log.info(f"等待 {SCAN_INTERVAL_SEC}秒 后下次扫描...")
        time.sleep(SCAN_INTERVAL_SEC)


if __name__ == "__main__":
    main()
