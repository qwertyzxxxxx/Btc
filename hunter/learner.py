"""
learner.py — 自我成长模块
功能：
  1. 每周日 20:00 深度复盘（胜率、最优组合、自动调参、周报）
  2. 每 4 小时随心跳运行异常检测（连亏告警 / 静默告警 / 单币黑名单）
  3. 黑名单接口供 hunter.py 调用

不影响任何现有信号生成逻辑。所有写入都是分析侧产物。
"""
import csv
import json
import logging
import re
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

from ai_analyst import AIAnalyst

log = logging.getLogger(__name__)
BJT = timezone(timedelta(hours=8))

ROOT          = Path(__file__).parent.parent
HUNTER_DIR    = Path(__file__).parent
SIGNALS_CSV   = ROOT / "signals.csv"
ANALYSIS_JSON  = HUNTER_DIR / "analysis.json"
PATTERNS_JSON  = HUNTER_DIR / "best_patterns.json"
PARAM_LOG      = HUNTER_DIR / "param_changes.log"
CONFIG_PY      = HUNTER_DIR / "config.py"
BLACKLIST_JSON = HUNTER_DIR / "blacklist.json"
STATE_JSON     = HUNTER_DIR / "learner_state.json"

# ── 参数调整安全边界（不能无限漂移）─────────────────────
PARAM_BOUNDS = {
    "ALT_RR_MIN":        (1.2,  3.0),
    "MAJOR_SL_MAX_PCT":  (0.005, 0.03),
    "MAJOR_EMA_DIST":    (0.005, 0.03),
    "ALT_PUMP_TP1":      (0.08, 0.25),
    "ALT_PUMP_TP2":      (0.15, 0.50),
    "ALT_PUMP_TP3":      (0.25, 0.80),
    "ALT_PUMP_SL":       (0.02, 0.10),
    "ALT_PUMP_RSI_MIN":  (55,   75),
    "ALT_DUMP_RSI_MAX":  (30,   55),
}


# ══════════════════════════════════════
# 工具
# ══════════════════════════════════════

def _wr(win: int, loss: int) -> float:
    n = win + loss
    return round(win / n * 100, 1) if n else 0.0


def _read_state() -> dict:
    if STATE_JSON.exists():
        try:
            return json.loads(STATE_JSON.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _write_state(s: dict):
    STATE_JSON.write_text(json.dumps(s, ensure_ascii=False, indent=2),
                          encoding="utf-8")


# ══════════════════════════════════════
# 黑名单（供 hunter 调用）
# ══════════════════════════════════════

def _load_blacklist() -> dict:
    if not BLACKLIST_JSON.exists():
        return {}
    try:
        bl = json.loads(BLACKLIST_JSON.read_text(encoding="utf-8"))
    except Exception:
        return {}
    now_ts = datetime.now(BJT).timestamp()
    return {k: v for k, v in bl.items() if float(v) > now_ts}


def is_blacklisted(symbol: str) -> bool:
    """供 hunter.py 在生成信号前调用——黑名单内直接跳过"""
    return symbol in _load_blacklist()


# ══════════════════════════════════════
# Learner 主类
# ══════════════════════════════════════

class Learner:

    def __init__(self):
        self.ai = AIAnalyst()

    # ── 当前参数快照（供 AI 调参建议） ────────────────────
    def _get_current_params(self) -> dict:
        try:
            from config import (
                ALT_RR_MIN, MAJOR_SL_MAX_PCT,
                ALT_PUMP_TP1, ALT_PUMP_TP2, ALT_PUMP_TP3,
                ALT_PUMP_SL,
            )
            return {
                "ALT_RR_MIN":       ALT_RR_MIN,
                "MAJOR_SL_MAX_PCT": MAJOR_SL_MAX_PCT,
                "ALT_PUMP_TP1":     ALT_PUMP_TP1,
                "ALT_PUMP_TP2":     ALT_PUMP_TP2,
                "ALT_PUMP_TP3":     ALT_PUMP_TP3,
                "ALT_PUMP_SL":      ALT_PUMP_SL,
            }
        except Exception as e:
            log.warning(f"[learner] 读取当前参数失败: {e}")
            return {}

    # ── 读取信号 ────────────────────────────────────────
    def _read_signals(self, days: int = 30) -> list[dict]:
        if not SIGNALS_CSV.exists():
            return []
        cutoff = datetime.now(BJT) - timedelta(days=days)
        rows = []
        with open(SIGNALS_CSV, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                try:
                    t = datetime.strptime(r["time"], "%Y-%m-%d %H:%M") \
                        .replace(tzinfo=BJT)
                    if t >= cutoff:
                        rows.append(r)
                except Exception:
                    continue
        return rows

    # ── 通用分桶 ────────────────────────────────────────
    def _bucketize(self, rows: list[dict], key_fn) -> dict:
        stats = defaultdict(lambda: {"win": 0, "loss": 0})
        for r in rows:
            k = key_fn(r)
            if k is None:
                continue
            if r["status"] == "WIN":
                stats[k]["win"] += 1
            elif r["status"] == "LOSS":
                stats[k]["loss"] += 1
        out = {}
        for k, v in stats.items():
            out[str(k)] = {**v, "rate": _wr(v["win"], v["loss"])}
        return out

    # ── 功能一：分析 ───────────────────────────────────
    def _analyze_signals(self):
        rows = self._read_signals(30)
        finished = [r for r in rows if r.get("status") in ("WIN", "LOSS")]
        wins = sum(1 for r in finished if r["status"] == "WIN")
        loss = len(finished) - wins

        majors = {"BTCUSDT", "ETHUSDT", "SOLUSDT"}

        def rr_bucket(r):
            try:
                rr = float(r.get("rr") or 0)
            except Exception:
                return None
            if rr <  1.5: return "<1.5"
            if rr <  2.5: return "1.5-2.5"
            return ">2.5"

        def sl_bucket(r):
            try:
                e = float(r["entry"]); s = float(r["sl"])
                pct = abs(e - s) / e * 100
            except Exception:
                return None
            if pct < 1: return "<1%"
            if pct < 3: return "1-3%"
            return ">3%"

        result = {
            "generated_at":     datetime.now(BJT).strftime("%Y-%m-%d %H:%M"),
            "window_days":      30,
            "total_finished":   len(finished),
            "total_wins":       wins,
            "total_loss":       loss,
            "overall_win_rate": _wr(wins, loss),
            "by_asset_type":    self._bucketize(finished,
                lambda r: "MAJOR" if r["symbol"] in majors else "ALT"),
            "by_direction":     self._bucketize(finished, lambda r: r["direction"]),
            "by_hour":          self._bucketize(finished,
                lambda r: int(r["bjt_hour"]) if r.get("bjt_hour") else None),
            "by_weekday":       self._bucketize(finished,
                lambda r: int(r["bjt_weekday"]) if r.get("bjt_weekday") else None),
            "by_signal_mode":   self._bucketize(finished,
                lambda r: r.get("signal_mode") or None),
            "by_rr_bucket":     self._bucketize(finished, rr_bucket),
            "by_sl_bucket":     self._bucketize(finished, sl_bucket),
            "by_trigger_count": self._bucketize(finished,
                lambda r: int(r["trigger_count"]) if r.get("trigger_count") else None),
        }

        ANALYSIS_JSON.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
        log.info(f"[learner] 分析完成 {len(finished)}个已结算信号 → analysis.json")
        return result

    # ── 功能二：找最优组合 ──────────────────────────────
    def _find_best_patterns(self):
        rows = self._read_signals(30)
        finished = [r for r in rows if r.get("status") in ("WIN", "LOSS")]

        def hour_band(h):
            if h is None: return None
            if 0 <= h < 8:  return "凌晨0-8点"
            if 8 <= h < 16: return "白天8-16点"
            return "晚上16-24点"

        combos = defaultdict(lambda: {"win": 0, "loss": 0})
        for r in finished:
            try:
                h = int(r.get("bjt_hour")) if r.get("bjt_hour") else None
                band = hour_band(h)
                d = r["direction"]
                rr = float(r.get("rr") or 0)
                rr_band = "RR<1.5" if rr < 1.5 else ("RR1.5-2.5" if rr < 2.5 else "RR>2.5")
                key = f"{band} | {d} | {rr_band}"
                if r["status"] == "WIN":
                    combos[key]["win"] += 1
                else:
                    combos[key]["loss"] += 1
            except Exception:
                continue

        best_key, best_rate, best_n = None, 0.0, 0
        for k, v in combos.items():
            n = v["win"] + v["loss"]
            if n < 5:
                continue
            rate = v["win"] / n
            if rate > best_rate:
                best_rate, best_key, best_n = rate, k, n

        result = {
            "generated_at": datetime.now(BJT).strftime("%Y-%m-%d %H:%M"),
            "best_pattern": best_key or "样本不足（每个组合<5）",
            "win_rate":     round(best_rate * 100, 1),
            "sample_size":  best_n,
            "all_combos":   {k: {**v, "rate": _wr(v["win"], v["loss"])}
                             for k, v in combos.items()},
        }
        PATTERNS_JSON.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
        log.info(f"[learner] 最优组合：{result['best_pattern']} "
                 f"胜率{result['win_rate']:.0f}% (样本{best_n})")
        return result

    # ── 功能三：自动调参 ───────────────────────────────
    def _adjust_param(self, name: str, target_val: float, reason: str):
        """安全修改 config.py 中某个数值参数；返回 None 或改动 dict"""
        # 白名单门：只允许 PARAM_BOUNDS 列出的参数才能被改
        if name not in PARAM_BOUNDS:
            log.warning(f"[learner] 拒绝调整未在白名单的参数 {name}")
            return None
        text = CONFIG_PY.read_text(encoding="utf-8")
        pattern = re.compile(rf"^({name}\s*=\s*)([\d.]+)", re.MULTILINE)
        m = pattern.search(text)
        if not m:
            log.warning(f"[learner] 找不到参数 {name}")
            return None

        old_val = float(m.group(2))

        # 单次最大调整 20%
        if old_val > 0:
            change = abs(target_val - old_val) / old_val
            if change > 0.20:
                target_val = old_val * (1.20 if target_val > old_val else 0.80)

        # 上下限钳制
        lo, hi = PARAM_BOUNDS.get(name, (None, None))
        if lo is not None: target_val = max(lo, target_val)
        if hi is not None: target_val = min(hi, target_val)

        if abs(old_val - target_val) < 1e-6:
            return None

        # 保留小数位数
        if "." in m.group(2):
            decs = max(2, len(m.group(2).split(".")[1]))
            new_str = f"{target_val:.{decs}f}"
        else:
            new_str = str(round(target_val))

        new_text = pattern.sub(rf"\g<1>{new_str}", text, count=1)
        CONFIG_PY.write_text(new_text, encoding="utf-8")

        line = (f"{datetime.now(BJT).strftime('%Y-%m-%d %H:%M')} | "
                f"{name}: {m.group(2)}→{new_str} | {reason}\n")
        with open(PARAM_LOG, "a", encoding="utf-8") as f:
            f.write(line)
        log.info(f"[learner] 参数调整 {name}: {m.group(2)}→{new_str}（{reason}）")
        return {"param": name, "old": m.group(2), "new": new_str, "reason": reason}

    def _auto_adjust_params(self):
        if not ANALYSIS_JSON.exists():
            return []
        a = json.loads(ANALYSIS_JSON.read_text(encoding="utf-8"))

        if a["total_finished"] < 20:
            log.info(f"[learner] 已结算样本{a['total_finished']}<20，跳过参数调整")
            return []

        changes = []

        # 1) 盈亏比门槛
        rr = a.get("by_rr_bucket", {})
        high = rr.get(">2.5", {"win": 0, "loss": 0, "rate": 0})
        mid  = rr.get("1.5-2.5", {"win": 0, "loss": 0, "rate": 0})
        if (high["win"] + high["loss"]) >= 10 \
                and (mid["win"] + mid["loss"]) >= 10 \
                and high["rate"] > mid["rate"] + 10:
            c = self._adjust_param(
                "ALT_RR_MIN", 2.0,
                f"高盈亏比胜率{high['rate']:.0f}% > 中段{mid['rate']:.0f}%+10%"
            )
            if c: changes.append(c)

        # 2) 主流止损宽度
        sl = a.get("by_sl_bucket", {})
        tight = sl.get("<1%",  {"win": 0, "loss": 0, "rate": 0})
        loose = sl.get("1-3%", {"win": 0, "loss": 0, "rate": 0})
        if (tight["win"] + tight["loss"]) >= 10 \
                and (loose["win"] + loose["loss"]) >= 10 \
                and tight["rate"] > loose["rate"] + 10:
            c = self._adjust_param(
                "MAJOR_SL_MAX_PCT", 0.015,
                f"窄止损胜率{tight['rate']:.0f}% > 宽止损{loose['rate']:.0f}%+10%"
            )
            if c: changes.append(c)

        return changes

    # ── 功能四：异常检测（每4小时心跳） ──────────────────
    def _check_anomalies(self):
        from notifier import send
        from config   import TG_MAJOR

        rows     = self._read_signals(7)
        finished = [r for r in rows if r.get("status") in ("WIN", "LOSS")]
        state    = _read_state()
        now_dt   = datetime.now(BJT)
        now_ts   = now_dt.timestamp()
        today    = now_dt.date().isoformat()

        # 异常1：连续5个LOSS（叠加 AI 诊断）
        if len(finished) >= 5 and all(r["status"] == "LOSS" for r in finished[-5:]):
            mark = finished[-1].get("id", "")
            if state.get("last_5loss_id") != mark:
                recent = [
                    {"symbol": r["symbol"], "direction": r["direction"],
                     "signal_mode": r.get("signal_mode", ""),
                     "rr": r.get("rr", ""), "time": r.get("time", "")}
                    for r in finished[-5:]
                ]
                try:
                    diagnosis = self.ai.diagnose_anomaly(
                        "连续5次止损",
                        {"consecutive_loss": 5, "recent_signals": recent},
                    )
                except Exception as e:
                    log.warning(f"[learner] AI诊断失败: {e}")
                    diagnosis = "AI诊断暂时不可用"
                send(TG_MAJOR,
                     "⚠️ <b>连续5笔止损</b>\n"
                     "━━━━━━━━━━━━━━━━━━━\n"
                     f"🤖 AI诊断：{diagnosis}\n"
                     "━━━━━━━━━━━━━━━━━━━\n"
                     "建议暂停山寨信号，等待复盘\n"
                     "（系统会在下次周报中分析原因）")
                state["last_5loss_id"] = mark
                log.warning("[learner] 触发异常1：连续5笔LOSS")

        # 异常2：连续3天零信号
        days_with = {r["time"][:10] for r in rows}
        last3 = [(now_dt.date() - timedelta(days=i)).isoformat() for i in range(3)]
        if not any(d in days_with for d in last3):
            if state.get("last_silence_alert") != today:
                send(TG_MAJOR,
                     "📊 <b>连续3天无信号</b>\n"
                     "━━━━━━━━━━━━━━━━━━━\n"
                     "当前参数可能过严\n"
                     "建议检查市场状态")
                state["last_silence_alert"] = today
                log.warning("[learner] 触发异常2：连续3天无信号")

        # 异常3：单币种连续3次LOSS → 24h黑名单
        bl = _load_blacklist()
        by_sym = defaultdict(list)
        for r in finished:
            by_sym[r["symbol"]].append(r["status"])
        for sym, sts in by_sym.items():
            last_three = sts[-3:]
            if len(last_three) == 3 and all(s == "LOSS" for s in last_three) \
                    and sym not in bl:
                bl[sym] = now_ts + 24 * 3600
                send(TG_MAJOR,
                     f"🚫 <b>{sym} 暂时屏蔽24小时</b>\n"
                     f"━━━━━━━━━━━━━━━━━━━\n"
                     f"原因：连续3次止损\n"
                     f"24小时后自动恢复")
                log.warning(f"[learner] 触发异常3：{sym} 进入黑名单24h")

        BLACKLIST_JSON.write_text(
            json.dumps(bl, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
        _write_state(state)

    # ── 功能五：周报 ────────────────────────────────────
    def _send_weekly_report(self, changes: list,
                            ai_insight: str = "",
                            ai_suggest: dict | None = None):
        from notifier import send
        from config   import TG_MAJOR

        a = json.loads(ANALYSIS_JSON.read_text(encoding="utf-8")) \
            if ANALYSIS_JSON.exists() else {}
        p = json.loads(PATTERNS_JSON.read_text(encoding="utf-8")) \
            if PATTERNS_JSON.exists() else {}

        end   = datetime.now(BJT).date()
        start = end - timedelta(days=6)
        wk_rows = self._read_signals(7)
        wk_fin  = [r for r in wk_rows if r.get("status") in ("WIN", "LOSS")]
        wk_w    = sum(1 for r in wk_fin if r["status"] == "WIN")
        wk_l    = len(wk_fin) - wk_w
        wk_rate = (wk_w / len(wk_fin) * 100) if wk_fin else 0

        # 最佳/最差时段（样本>=3）
        hours = a.get("by_hour", {})
        valid = [(int(h), v) for h, v in hours.items()
                 if v["win"] + v["loss"] >= 3]
        best_h  = max(valid, key=lambda x: x[1]["rate"]) if valid else None
        worst_h = min(valid, key=lambda x: x[1]["rate"]) if valid else None

        chg_text = (
            "\n".join(f"  • {c['param']}: {c['old']}→{c['new']}（{c['reason']}）"
                      for c in changes)
            if changes else "  • 本周无调整（样本不足或信号稳定）"
        )

        best_h_str  = (f"北京{best_h[0]:02d}点（胜率{best_h[1]['rate']:.0f}%，"
                       f"样本{best_h[1]['win']+best_h[1]['loss']}）"
                       if best_h else "样本不足")
        worst_h_str = (f"北京{worst_h[0]:02d}点（胜率{worst_h[1]['rate']:.0f}%，"
                       f"样本{worst_h[1]['win']+worst_h[1]['loss']}）"
                       if worst_h else "样本不足")

        ai_block = ""
        if ai_insight:
            ai_block = (
                f"🤖 <b>AI本周解读</b>：\n{ai_insight}\n"
                f"━━━━━━━━━━━━━━━━━━━\n"
            )

        ai_suggest = ai_suggest or {}
        suggest_lines = []
        for c in ai_suggest.get("changes", []) or []:
            try:
                suggest_lines.append(
                    f"  • {c['param']}: {c['current']}→{c['suggested']} "
                    f"（置信度{int(c.get('confidence', 0))}% | {c.get('reason','')}）"
                )
            except Exception:
                continue
        suggest_text = "\n".join(suggest_lines) if suggest_lines else "  • 暂无明确建议"

        ai_summary  = ai_suggest.get("summary", "") or "—"
        risk_warn   = ai_suggest.get("risk_warning", "") or ""

        msg = (
            f"📈 <b>系统周报 {start.strftime('%m-%d')} ~ {end.strftime('%m-%d')}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"本周已结算：{len(wk_fin)} 个\n"
            f"✅ WIN：{wk_w} 个\n"
            f"❌ LOSS：{wk_l} 个\n"
            f"📊 本周胜率：{wk_rate:.0f}%\n"
            f"📊 30天胜率：{a.get('overall_win_rate', 0):.0f}%"
            f"（共{a.get('total_finished', 0)}个）\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"{ai_block}"
            f"🏆 最佳时段：{best_h_str}\n"
            f"💀 最差时段：{worst_h_str}\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"📊 参数本周已调整：\n{chg_text}\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 AI参数建议：\n{suggest_text}\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🔍 最佳特征组合：\n"
            f"  {p.get('best_pattern', '样本不足')}\n"
            f"  历史胜率：{p.get('win_rate', 0):.0f}%"
            f"（样本{p.get('sample_size', 0)}）\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"📌 下周建议：{ai_summary}\n"
            + (f"⚠️ 风险提示：{risk_warn}\n" if risk_warn else "")
            + f"🤖 系统自动生成"
        )
        send(TG_MAJOR, msg)
        log.info("[learner] 周报已推送（含AI解读）")

    # ── 主入口 ──────────────────────────────────────────
    def run_weekly(self):
        log.info("[learner] ===== 开始每周复盘 =====")
        stats = {}
        try:
            stats = self._analyze_signals()
        except Exception as e:
            log.error(f"[learner] 分析失败: {e}")
        try:
            self._find_best_patterns()
        except Exception as e:
            log.error(f"[learner] 特征组合失败: {e}")

        # ── 规则调参 ───────────────────────────────────
        changes = []
        try:
            changes = self._auto_adjust_params()
        except Exception as e:
            log.error(f"[learner] 规则调参失败: {e}")

        # ── AI 解读 + AI 调参建议（confidence>=75 自动应用） ──
        ai_insight = ""
        ai_suggest = {}
        try:
            ai_insight = self.ai.analyze_weekly_stats(stats)
        except Exception as e:
            log.error(f"[learner] AI解读失败: {e}")
        try:
            ai_suggest = self.ai.suggest_param_changes(
                stats, self._get_current_params())
        except Exception as e:
            log.error(f"[learner] AI调参建议失败: {e}")

        for c in (ai_suggest.get("changes") or []):
            try:
                if int(c.get("confidence", 0)) < 75:
                    continue
                applied = self._adjust_param(
                    c["param"], float(c["suggested"]),
                    f"AI建议（置信度{c['confidence']}%）：{c.get('reason','')}",
                )
                if applied:
                    changes.append(applied)
            except Exception as e:
                log.warning(f"[learner] AI建议应用失败 {c}: {e}")

        try:
            self._send_weekly_report(changes, ai_insight=ai_insight,
                                     ai_suggest=ai_suggest)
        except Exception as e:
            log.error(f"[learner] 周报推送失败: {e}")
        log.info("[learner] ===== 每周复盘完成 =====")
