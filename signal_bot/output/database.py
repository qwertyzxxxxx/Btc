"""
V10.8.8 — 输出层：SQLite 信号数据库
文件：signals.db（启动时自动建表）
存储所有信号记录（推送+非推送），供进化引擎离线学习。
"""
import os, sqlite3, json, logging
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "signals.db")


class SignalDatabase:
    """SQLite信号存储（单例模式）"""

    def __init__(self, db_path: str = DB_PATH):
        self._path = db_path
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        """自动建表（含全部字段）"""
        ddl = """
        CREATE TABLE IF NOT EXISTS signals (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol          TEXT    NOT NULL,
            track           TEXT    NOT NULL,
            direction       TEXT    NOT NULL DEFAULT 'NEUTRAL',
            score           INTEGER NOT NULL,
            pushed          INTEGER NOT NULL DEFAULT 0,
            raw_scores      TEXT    DEFAULT '{}',
            onchain_data    TEXT    DEFAULT '{}',
            sentiment_data  TEXT    DEFAULT '{}',
            squeeze_alert   INTEGER DEFAULT 0,
            dump_defense    INTEGER DEFAULT 0,
            squeeze_bonus   INTEGER DEFAULT 0,
            entry           REAL    DEFAULT 0,
            stop_loss       REAL    DEFAULT 0,
            tp1             REAL    DEFAULT 0,
            tp2             REAL    DEFAULT 0,
            tp3             REAL    DEFAULT 0,
            leverage        INTEGER DEFAULT 1,
            atr_pct         REAL    DEFAULT 0.02,
            timeframe_agree INTEGER DEFAULT 0,
            status          TEXT    NOT NULL DEFAULT 'pending',
            timestamp       TEXT    NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_signals_track   ON signals(track);
        CREATE INDEX IF NOT EXISTS idx_signals_status  ON signals(status);
        CREATE INDEX IF NOT EXISTS idx_signals_ts      ON signals(timestamp);
        """
        try:
            with self._get_conn() as conn:
                conn.executescript(ddl)
            logger.info(f"[DB] signals.db 就绪：{self._path}")
        except Exception as e:
            logger.error(f"[DB] 建表失败: {e}")

    def insert_signal(self, data: dict) -> Optional[int]:
        """插入新信号记录，返回 rowid"""
        sql = """
        INSERT INTO signals
            (symbol, track, direction, score, pushed,
             raw_scores, onchain_data, sentiment_data,
             squeeze_alert, dump_defense, squeeze_bonus,
             entry, stop_loss, tp1, tp2, tp3, leverage,
             atr_pct, timeframe_agree, status, timestamp)
        VALUES
            (:symbol, :track, :direction, :score, :pushed,
             :raw_scores, :onchain_data, :sentiment_data,
             :squeeze_alert, :dump_defense, :squeeze_bonus,
             :entry, :stop_loss, :tp1, :tp2, :tp3, :leverage,
             :atr_pct, :timeframe_agree, :status, :timestamp)
        """
        defaults = {
            "direction":    "NEUTRAL",
            "pushed":       0,
            "raw_scores":   "{}",
            "onchain_data": "{}",
            "sentiment_data":"{}",
            "squeeze_alert": 0,
            "dump_defense":  0,
            "squeeze_bonus": 0,
            "entry":        0.0,
            "stop_loss":    0.0,
            "tp1":          0.0,
            "tp2":          0.0,
            "tp3":          0.0,
            "leverage":     1,
            "atr_pct":      0.02,
            "timeframe_agree": 0,
            "status":       "pending",
            "timestamp":    datetime.utcnow().isoformat(),
        }
        row = {**defaults, **data}
        try:
            with self._get_conn() as conn:
                cursor = conn.execute(sql, row)
                return cursor.lastrowid
        except Exception as e:
            logger.error(f"[DB] insert_signal 失败: {e}")
            return None

    def get_signals_with_results(self, track: str = None,
                                 min_samples: int = 0) -> list:
        """获取已有结果（win/loss/expired）的信号，供进化引擎训练"""
        sql  = "SELECT * FROM signals WHERE status IN ('win','loss','expired')"
        args = []
        if track:
            sql  += " AND track = ?"
            args.append(track)
        sql += " ORDER BY timestamp DESC LIMIT 2000"
        try:
            with self._get_conn() as conn:
                rows = conn.execute(sql, args).fetchall()
                return [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[DB] get_signals_with_results 失败: {e}")
            return []

    def get_pending_signals(self, older_than_hours: int = 1) -> list:
        """获取需要结果检查的pending信号"""
        from datetime import timedelta
        cutoff = (datetime.utcnow() - timedelta(hours=older_than_hours)).isoformat()
        sql = """
        SELECT * FROM signals
        WHERE status = 'pending' AND timestamp < ?
        ORDER BY timestamp ASC
        LIMIT 200
        """
        try:
            with self._get_conn() as conn:
                rows = conn.execute(sql, (cutoff,)).fetchall()
                return [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[DB] get_pending_signals 失败: {e}")
            return []

    def update_signal_status(self, signal_id: int, status: str):
        """更新信号结果（win/loss/expired）"""
        try:
            with self._get_conn() as conn:
                conn.execute(
                    "UPDATE signals SET status=? WHERE id=?",
                    (status, signal_id)
                )
        except Exception as e:
            logger.error(f"[DB] update_signal_status 失败: {e}")

    def get_signal_status(self, signal_id: int) -> str:
        """查询单条信号状态"""
        try:
            with self._get_conn() as conn:
                row = conn.execute(
                    "SELECT status FROM signals WHERE id=?", (signal_id,)
                ).fetchone()
                return row["status"] if row else "unknown"
        except Exception as e:
            logger.error(f"[DB] get_signal_status 失败: {e}")
            return "unknown"

    def get_win_rate_by_track(self) -> dict:
        """统计各轨道胜率（用于日报）"""
        sql = """
        SELECT track,
               COUNT(*) as total,
               SUM(CASE WHEN status='win' THEN 1 ELSE 0 END) as wins
        FROM signals
        WHERE status IN ('win','loss') AND timestamp > datetime('now','-7 days')
        GROUP BY track
        """
        result = {}
        try:
            with self._get_conn() as conn:
                for row in conn.execute(sql).fetchall():
                    total = row["total"] or 0
                    wins  = row["wins"]  or 0
                    result[row["track"]] = {
                        "win_rate": round(wins / total * 100, 1) if total > 0 else 0.0,
                        "count":    total,
                    }
        except Exception as e:
            logger.error(f"[DB] get_win_rate_by_track 失败: {e}")
        return result

    def get_recent_signals(self, limit: int = 50) -> list:
        """获取最近N条信号（审计报告用）"""
        try:
            with self._get_conn() as conn:
                rows = conn.execute(
                    "SELECT * FROM signals ORDER BY timestamp DESC LIMIT ?", (limit,)
                ).fetchall()
                return [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[DB] get_recent_signals 失败: {e}")
            return []

    def get_total_signal_count(self) -> int:
        """返回 signals 表总行数（进化引擎全局样本守门用）"""
        try:
            with self._get_conn() as conn:
                row = conn.execute("SELECT COUNT(*) as cnt FROM signals").fetchone()
                return int(row["cnt"]) if row else 0
        except Exception as e:
            logger.error(f"[DB] get_total_signal_count 失败: {e}")
            return 0

    def migrate_historical_to_expired(self) -> int:
        """
        V10.9.6 一次性迁移：
        将所有 status='historical_training' 的记录改为 'expired'，
        使进化引擎的 get_signals_with_results() 能够读取到这批历史样本。

        安全：仅更新 historical_training 状态，不影响 pending/win/loss/expired。
        返回：受影响行数。
        """
        try:
            with self._get_conn() as conn:
                cursor = conn.execute(
                    "UPDATE signals SET status='expired' WHERE status='historical_training'"
                )
                affected = cursor.rowcount
                if affected > 0:
                    logger.info(
                        f"[DB] 迁移完成：{affected} 条 historical_training → expired，"
                        f"进化引擎训练数据已解锁"
                    )
                return affected
        except Exception as e:
            logger.error(f"[DB] migrate_historical_to_expired 失败: {e}")
            return 0

    def get_sample_counts_by_track(self) -> dict:
        """返回各轨道可用于训练的样本数（status IN win/loss/expired）"""
        try:
            with self._get_conn() as conn:
                rows = conn.execute(
                    "SELECT track, COUNT(*) as n FROM signals "
                    "WHERE status IN ('win','loss','expired') GROUP BY track"
                ).fetchall()
                return {r["track"]: r["n"] for r in rows}
        except Exception as e:
            logger.error(f"[DB] get_sample_counts_by_track 失败: {e}")
            return {}


# 单例实例（全系统共享）
db = SignalDatabase()
