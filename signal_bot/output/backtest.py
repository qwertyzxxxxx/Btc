"""
V10.8.8 — 输出层：简单回测模块
基于 signals.db 中的历史记录评估策略表现。
"""
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


class Backtester:

    def run(self, track: str = None, days: int = 7) -> dict:
        """运行回测，返回统计指标"""
        from signal_bot.output.database import db
        cutoff  = (datetime.utcnow() - timedelta(days=days)).isoformat()
        sql     = f"SELECT * FROM signals WHERE timestamp > ? AND status != 'pending'"
        args    = [cutoff]
        if track:
            sql  += " AND track = ?"
            args.append(track)

        try:
            import sqlite3
            with sqlite3.connect(db._path, timeout=10) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(sql, args).fetchall()
                signals = [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[Backtest] 读取失败: {e}")
            return {}

        total   = len(signals)
        wins    = sum(1 for s in signals if s.get("status") == "win")
        losses  = sum(1 for s in signals if s.get("status") == "loss")
        expired = sum(1 for s in signals if s.get("status") == "expired")

        return {
            "total":    total,
            "wins":     wins,
            "losses":   losses,
            "expired":  expired,
            "win_rate": round(wins / (wins + losses) * 100, 1) if (wins + losses) > 0 else 0.0,
            "days":     days,
            "track":    track or "ALL",
        }

    def report(self, track: str = None, days: int = 7) -> str:
        """生成可读的回测报告文本"""
        r = self.run(track, days)
        if not r:
            return "回测数据不足"
        return (
            f"📊 回测报告（{r['days']}天 | {r['track']}）\n"
            f"总信号：{r['total']}  胜：{r['wins']}  负：{r['losses']}  过期：{r['expired']}\n"
            f"胜率：{r['win_rate']}%"
        )
