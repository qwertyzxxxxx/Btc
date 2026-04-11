"""
V10.8.2 — 进化引擎 (Evolution Engine) · 静默模式
每 48 小时分析过去 500 条信号记录
自动调整三轨权重 · 离群币自动跳过 · 中间诊断写 log 不推 TG
"""
import os, re, time, json, math
from .common import load_json, save_json, now_bjt, gemini_call, send_telegram

STATE_FILE   = "v10_8_evolution_state.json"
HISTORY_FILE = "v10_8_signal_history.json"
LOG_FILE     = "logs/evolution.log"
CYCLE_HRS    = 48
HISTORY_MAX  = 500
WIN_THRESHOLD = 0.05

# 离群值判断：若某币种在过去 N 条记录中 A+B 因子得分持续为 0 → 跳过
OUTLIER_MIN_RECORDS = 5    # 至少有5条记录才做判断
OUTLIER_ZERO_RATIO  = 1.0  # A+B 全为0的比例 ≥ 100% → 视为离群

# ── 默认三轨初始权重 ─────────────────────────────────────────
DEFAULT_WEIGHTS = {
    "MAJOR": {
        "vol_anomaly":  0.25,
        "bb_squeeze":   0.25,
        "funding_rate": 0.20,
        "announcement": 0.15,
        "liq_cluster":  0.15,
    },
    "MACRO": {
        "vol_anomaly":  0.20,
        "bb_squeeze":   0.20,
        "funding_rate": 0.30,
        "announcement": 0.10,
        "liq_cluster":  0.20,
    },
    "ALTCOIN": {
        "vol_anomaly":  0.25,
        "bb_squeeze":   0.20,
        "funding_rate": 0.20,
        "announcement": 0.20,
        "liq_cluster":  0.15,
    },
}

# ══════════════════════════════════════════════════════════════
# 日志写入（静默模式：中间诊断只写文件，不推 Telegram）
# ══════════════════════════════════════════════════════════════
def _evo_log(msg: str):
    os.makedirs("logs", exist_ok=True)
    ts = now_bjt().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] [V10.8 主权版] {msg}"
    print(f"  {line}", flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

# ══════════════════════════════════════════════════════════════
# 状态 IO
# ══════════════════════════════════════════════════════════════
def _init_state() -> dict:
    return {
        "weights":        DEFAULT_WEIGHTS.copy(),
        "last_cycle_ts":  0,
        "cycle_count":    0,
        "outlier_skip":   [],   # 被剔除的离群币种列表
        "evolution_log":  [],
    }

def get_state() -> dict:
    s = load_json(STATE_FILE, {})
    if not s or "weights" not in s:
        s = _init_state()
        save_json(STATE_FILE, s)
    return s

def get_weights(track: str) -> dict:
    return get_state()["weights"].get(track, DEFAULT_WEIGHTS.get(track, {}))

# ══════════════════════════════════════════════════════════════
# 信号历史记录
# ══════════════════════════════════════════════════════════════
def record_signal(signal: dict):
    history = load_json(HISTORY_FILE, [])
    history.append({
        **signal,
        "recorded_at": now_bjt().strftime("%Y-%m-%d %H:%M"),
    })
    if len(history) > HISTORY_MAX:
        history = history[-HISTORY_MAX:]
    save_json(HISTORY_FILE, history)

def update_signal_outcome(symbol: str, entry_price: float, exit_price: float):
    history = load_json(HISTORY_FILE, [])
    for rec in reversed(history):
        if rec.get("symbol") == symbol and "actual_gain" not in rec:
            rec["actual_gain"] = round((exit_price - entry_price) / entry_price * 100, 2)
            rec["won"] = rec["actual_gain"] > WIN_THRESHOLD * 100
            break
    save_json(HISTORY_FILE, history)

# ══════════════════════════════════════════════════════════════
# 离群值检测（SIREN 类型：A/B 因子持续为0）
# ══════════════════════════════════════════════════════════════
def _detect_outliers(history: list[dict]) -> list[str]:
    """
    找出 A(vol_anomaly) + B(bb_squeeze) 因子持续为0的币种。
    这些币的打分永远来自 C/D/E，权重调整对它们无效 → 自动跳过。
    """
    from collections import defaultdict
    coin_records = defaultdict(list)
    for rec in history:
        sym  = rec.get("symbol", "")
        sigs = rec.get("signals", {})
        if not sym:
            continue
        vol_ok = bool(sigs.get("vol") and "正常" not in sigs["vol"] and "无" not in sigs["vol"])
        bb_ok  = bool(sigs.get("bb")  and "正常" not in sigs["bb"]  and "无" not in sigs["bb"])
        coin_records[sym].append(vol_ok or bb_ok)

    outliers = []
    for sym, ab_flags in coin_records.items():
        if len(ab_flags) < OUTLIER_MIN_RECORDS:
            continue
        zero_ratio = ab_flags.count(False) / len(ab_flags)
        if zero_ratio >= OUTLIER_ZERO_RATIO:
            outliers.append(sym)
    return outliers

# ══════════════════════════════════════════════════════════════
# 演化分析
# ══════════════════════════════════════════════════════════════
def _analyze_history(history: list[dict], skip_symbols: list[str]) -> dict:
    stats   = {"MAJOR": {}, "MACRO": {}, "ALTCOIN": {}}
    factors = ["vol_anomaly", "bb_squeeze", "funding_rate", "announcement", "liq_cluster"]
    for track in stats:
        for f in factors:
            stats[track][f] = {"win": 0, "total": 0}

    for rec in history:
        if rec.get("symbol") in skip_symbols:
            continue
        track  = rec.get("track", "ALTCOIN")
        sigs   = rec.get("signals", {})
        won    = rec.get("won", None)
        if won is None:
            continue
        for f in factors:
            if sigs.get(f) and "正常" not in sigs[f] and "无" not in sigs[f]:
                stats[track][f]["total"] += 1
                if won:
                    stats[track][f]["win"] += 1
    return stats

def _build_prompt(stats: dict, current_weights: dict, failures: list[dict]) -> str:
    failure_summary = "\n".join([
        f"  失败: {r.get('symbol')} {r.get('track')} 信号={json.dumps(r.get('signals',{}), ensure_ascii=False)}"
        for r in failures[:5]
    ])
    return f"""你是加密货币量化交易权重优化专家。

当前三轨因子权重：
{json.dumps(current_weights, ensure_ascii=False, indent=2)}

过去500条信号各因子胜率统计（win/total）：
{json.dumps(stats, ensure_ascii=False, indent=2)}

近期失败案例（前5个）：
{failure_summary}

请为 MAJOR / MACRO / ALTCOIN 三轨输出优化后的因子权重。
要求：
1. 每轨权重之和必须 = 1.0
2. 胜率低的因子权重应降低（最低 0.05）
3. 胜率高的因子权重应提高（最高 0.45）
4. 针对失败案例中频繁出现的错误信号，明确点名并降低对应权重

严格按照以下 JSON 格式输出（仅输出JSON，不要添加任何其他文字）：
{{"MAJOR":{{"vol_anomaly":0.00,"bb_squeeze":0.00,"funding_rate":0.00,"announcement":0.00,"liq_cluster":0.00}},"MACRO":{{"vol_anomaly":0.00,"bb_squeeze":0.00,"funding_rate":0.00,"announcement":0.00,"liq_cluster":0.00}},"ALTCOIN":{{"vol_anomaly":0.00,"bb_squeeze":0.00,"funding_rate":0.00,"announcement":0.00,"liq_cluster":0.00}},"diagnosis":"一句话核心诊断"}}"""

def _safe_normalize(weights: dict) -> dict:
    result = {}
    for track, factors in weights.items():
        total = sum(factors.values())
        if total > 0:
            result[track] = {k: round(v / total, 4) for k, v in factors.items()}
        else:
            result[track] = DEFAULT_WEIGHTS.get(track, factors)
    return result

def _should_run_cycle(state: dict) -> bool:
    last = state.get("last_cycle_ts", 0)
    return (time.time() - last) > CYCLE_HRS * 3600

# ══════════════════════════════════════════════════════════════
# 主演化入口（静默模式 + 里程碑通知）
# ══════════════════════════════════════════════════════════════
def run_evolution_cycle() -> dict:
    t_start  = time.time()
    state    = get_state()
    cycle_no = state["cycle_count"] + 1
    status   = "已超时退出"

    _evo_log(f"═══ 演化周期 #{cycle_no} 启动 ═══")

    # ── 里程碑 A：启动通知 ─────────────────────────────────────
    send_telegram(
        f"🧬 <b>[V10.8 主权版] 启动自进化学习</b>  第 {cycle_no} 轮\n"
        f"针对过去 72H 异常波动进行调校...\n"
        f"⏰ {now_bjt().strftime('%Y-%m-%d %H:%M')} BJT"
    )

    history   = load_json(HISTORY_FILE, [])
    recent    = history[-500:]
    evaluated = [r for r in recent if r.get("won") is not None]

    if len(evaluated) < 10:
        _evo_log(f"有效后验样本不足10条（当前{len(evaluated)}），跳过")
        return {"skipped": True, "reason": "样本不足", "status": "已超时退出"}

    win_rate = sum(1 for r in evaluated if r.get("won")) / len(evaluated)
    _evo_log(f"评估样本={len(evaluated)}  整体胜率={win_rate*100:.1f}%")

    # ── 离群值检测 ─────────────────────────────────────────────
    outliers = _detect_outliers(recent)
    prev_skip = state.get("outlier_skip", [])
    all_skip  = list(set(prev_skip + outliers))
    if outliers:
        _evo_log(f"离群币剔除（A/B持续=0）: {outliers} → 不再递归强攻")
    state["outlier_skip"] = all_skip

    # ── 分析 ────────────────────────────────────────────────────
    stats    = _analyze_history(recent, all_skip)
    failures = [r for r in evaluated if not r.get("won")]
    _evo_log(f"失败案例 {len(failures)} 个，调用 Gemini 诊断...")

    response  = gemini_call(_build_prompt(stats, state["weights"], failures), "v10_8_evolution")
    new_weights = None
    diagnosis   = "无诊断"

    try:
        m = re.search(r'\{[\s\S]*\}', response)
        if m:
            parsed    = json.loads(m.group())
            diagnosis = parsed.pop("diagnosis", "无诊断")
            new_weights = {k: v for k, v in parsed.items() if k in ("MAJOR","MACRO","ALTCOIN")}
    except Exception as e:
        _evo_log(f"Gemini JSON解析失败: {e}")

    if not new_weights:
        _evo_log("Gemini返回无效，保持原权重")
        status = "已超时退出"
        elapsed = round((time.time() - t_start) / 60, 1)
        send_telegram(
            f"🧬 <b>[V10.8 主权版] 进化异常退出</b>  第 {cycle_no} 轮\n"
            f"耗时 {elapsed} 分钟 | Gemini响应无效，保持原权重\n"
            f"推演状态：{status}"
        )
        return {"skipped": True, "reason": "Gemini响应无效", "status": status}

    new_weights = _safe_normalize(new_weights)
    status = "已结束"
    _evo_log(f"诊断: {diagnosis}")
    _evo_log(f"新权重(ALTCOIN): {new_weights.get('ALTCOIN', {})}")

    # ── 更新状态 ────────────────────────────────────────────────
    state["weights"]       = new_weights
    state["last_cycle_ts"] = time.time()
    state["cycle_count"]   = cycle_no
    log_entry = {
        "ts":          now_bjt().strftime("%Y-%m-%d %H:%M"),
        "cycle":       cycle_no,
        "win_rate":    round(win_rate * 100, 1),
        "samples":     len(evaluated),
        "outliers":    outliers,
        "diagnosis":   diagnosis,
        "weights":     new_weights,
        "status":      status,
    }
    state["evolution_log"].append(log_entry)
    if len(state["evolution_log"]) > 30:
        state["evolution_log"] = state["evolution_log"][-30:]
    save_json(STATE_FILE, state)

    elapsed = round((time.time() - t_start) / 60, 1)
    w = new_weights.get("ALTCOIN", {})
    weight_line = (
        f"量={w.get('vol_anomaly',0):.2f} "
        f"BB={w.get('bb_squeeze',0):.2f} "
        f"资金率={w.get('funding_rate',0):.2f} "
        f"公告={w.get('announcement',0):.2f} "
        f"爆仓={w.get('liq_cluster',0):.2f}"
    )
    skip_line = f"\n⚠️ 离群剔除：{', '.join(outliers)}" if outliers else ""

    # ── 里程碑 B：结束通知 ─────────────────────────────────────
    send_telegram(
        f"✅ <b>[V10.8 主权版] 进化完成</b>  第 {cycle_no} 轮\n"
        f"耗时 {elapsed} 分钟 | 样本={len(evaluated)} | 胜率={win_rate*100:.1f}%\n"
        f"核心诊断：{diagnosis}\n"
        f"当前最优权重(ALTCOIN)：{weight_line}"
        f"{skip_line}\n"
        f"推演状态：{status} [查看简报]"
    )
    _evo_log(f"═══ 演化周期 #{cycle_no} 完成  耗时={elapsed}min ═══")

    return {
        "skipped":   False,
        "cycle":     cycle_no,
        "win_rate":  win_rate,
        "diagnosis": diagnosis,
        "weights":   new_weights,
        "outliers":  outliers,
        "status":    status,
        "elapsed_min": elapsed,
    }

def maybe_evolve() -> dict | None:
    state = get_state()
    if _should_run_cycle(state):
        return run_evolution_cycle()
    return None

def get_latest_log() -> list[dict]:
    return get_state().get("evolution_log", [])[-5:]
