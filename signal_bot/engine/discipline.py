"""
V10.8.8 — 核心引擎：交易纪律守护（影子模式）
追踪影子持仓，计算PnL，执行止损守卫。
当日影子亏损 >= 250U 自动休眠直到次日 00:00。
"""
import time, logging
from datetime import datetime

logger = logging.getLogger(__name__)

# 单笔影子仓位规模（USDT）
SHADOW_POSITION_SIZE = 100
MAX_DAILY_LOSS       = 250    # 日亏损熔断


class TradingDiscipline:

    def __init__(self):
        self._shadow_positions: list = []
        self._daily_loss: float      = 0.0
        self._sleep_until: float     = 0.0
        self._last_reset_day: int    = -1

    def is_sleeping(self) -> bool:
        """返回True=当日亏损触发休眠，不接受新信号"""
        if time.time() < self._sleep_until:
            return True
        self._maybe_reset_daily()
        return False

    def _maybe_reset_daily(self):
        """每日00:00重置日亏损计数"""
        today = datetime.utcnow().timetuple().tm_yday
        if today != self._last_reset_day:
            self._daily_loss    = 0.0
            self._last_reset_day = today

    def record_signal(self, signal: dict):
        """记录影子持仓"""
        if self.is_sleeping():
            return
        self._shadow_positions.append({
            "symbol":    signal["symbol"],
            "direction": signal["direction"],
            "entry":     signal.get("entry", 0),
            "tp1":       signal.get("tp1", 0),
            "stop_loss": signal.get("stop_loss", 0),
            "ts":        time.time(),
        })

    def check_positions(self, binance_feed) -> list:
        """检查当前影子持仓，返回已结束的仓位列表"""
        closed = []
        open_pos = []
        for pos in self._shadow_positions:
            try:
                price = binance_feed.get_current_price(pos["symbol"])
                ep    = pos["entry"] or 1
                if pos["direction"] == "LONG":
                    pnl = (price - ep) / ep
                    if price >= pos["tp1"] > 0:
                        pnl_u = SHADOW_POSITION_SIZE * pnl
                        pos["result"] = "win"
                        pos["pnl_u"]  = round(pnl_u, 2)
                        closed.append(pos)
                        continue
                    elif price <= pos["stop_loss"] > 0:
                        pnl_u = SHADOW_POSITION_SIZE * ((pos["stop_loss"] - ep) / ep)
                        pos["result"] = "loss"
                        pos["pnl_u"]  = round(pnl_u, 2)
                        self._daily_loss += abs(pnl_u)
                        closed.append(pos)
                        continue
                else:
                    pnl = (ep - price) / ep
                    if price <= pos["tp1"] > 0:
                        pnl_u = SHADOW_POSITION_SIZE * pnl
                        pos["result"] = "win"
                        pos["pnl_u"]  = round(pnl_u, 2)
                        closed.append(pos)
                        continue
                    elif price >= pos["stop_loss"] > 0:
                        pnl_u = SHADOW_POSITION_SIZE * ((ep - pos["stop_loss"]) / ep)
                        pos["result"] = "loss"
                        pos["pnl_u"]  = round(pnl_u, 2)
                        self._daily_loss += abs(pnl_u)
                        closed.append(pos)
                        continue
                # 未触发，保留
                open_pos.append(pos)
            except Exception as e:
                logger.debug(f"[纪律] {pos.get('symbol')} 检查失败: {e}")
                open_pos.append(pos)

        self._shadow_positions = open_pos

        # 检查日亏损熔断
        if self._daily_loss >= MAX_DAILY_LOSS:
            from datetime import datetime, timedelta, timezone
            bjt    = datetime.now(timezone.utc) + timedelta(hours=8)
            reset  = bjt.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            self._sleep_until = reset.timestamp()
            logger.warning(f"[纪律] 日亏损{self._daily_loss:.1f}U>={MAX_DAILY_LOSS}U，休眠至次日00:00")

        return closed

    def get_daily_summary(self) -> dict:
        return {
            "daily_loss":     round(self._daily_loss, 2),
            "open_positions": len(self._shadow_positions),
            "is_sleeping":    self.is_sleeping(),
        }
