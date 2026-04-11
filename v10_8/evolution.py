"""
V10.8 — 进化引擎 (Evolution Engine)
每 48 小时分析过去 500 条信号记录
自动调整三轨权重 · 错误信号强制自检 · 因子权重降级
"""
import time, json
from datetime import datetime, timezone, timedelta
from .common import load_json, save_json, now_bjt, gemini_call

STATE_FILE   = "v10_8_evolution_state.json"
HISTORY_FILE = "v10_8_signal_history.json"
CYCLE_HRS    = 48          # 演化周期（小时）
HISTORY_MAX  = 500         # 最大记录条数
WIN_THRESHOLD = 0.05       # 虚拟收益 > 5% 视为胜利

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
# 状态 IO
# ══════════════════════════════════════════════════════════════
def _init_state() -> dict:
    return {
        "weights":       DEFAULT_WEIGHTS.copy(),
        "last_cycle_ts": 0,
        "cycle_count":   0,
        "evolution_log": [],   # [{ts, win_rate, delta_weights, diagnosis}]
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
    """记录信号（含后验收益）到历史文件"""
    history = load_json(HISTORY_FILE, [])
    history.append({
        **signal,
        "recorded_at": now_bjt().strftime("%Y-%m-%d %H:%M"),
    })
    # 保留最新 HISTORY_MAX 条
    if len(history) > HISTORY_MAX:
        history = history[-HISTORY_MAX:]
    save_json(HISTORY_FILE, history)

def update_signal_outcome(symbol: str, entry_price: float, exit_price: float):
    """事后更新信号的实际收益"""
    history = load_json(HISTORY_FILE, [])
    for rec in reversed(history):
        if rec.get("symbol") == symbol and "actual_gain" not in rec:
            rec["actual_gain"] = round((exit_price - entry_price) / entry_price * 100, 2)
            rec["won"] = rec["actual_gain"] > WIN_THRESHOLD * 100
            break
    save_json(HISTORY_FILE, history)

# ══════════════════════════════════════════════════════════════
# 演化分析
# ══════════════════════════════════════════════════════════════
def _analyze_history(history: list[dict]) -> dict:
    """统计各轨道各因子的胜率"""
    stats = {"MAJOR": {}, "MACRO": {}, "ALTCOIN": {}}
    factors = ["vol_anomaly", "bb_squeeze", "funding_rate", "announcement", "liq_cluster"]

    for track in stats:
        for f in factors:
            stats[track][f] = {"win": 0, "total": 0}

    for rec in history:
        track  = rec.get("track", "ALTCOIN")
        sigs   = rec.get("signals", {})
        won    = rec.get("won", None)
        if won is None:
            continue  # 无后验数据，跳过
        for f in factors:
            if sigs.get(f) and "正常" not in sigs[f] and "无" not in sigs[f]:
                stats[track][f]["total"] += 1
                if won:
                    stats[track][f]["win"] += 1
    return stats

def _build_evolution_prompt(stats: dict, current_weights: dict, recent: list[dict]) -> str:
    failures = [r for r in recent if r.get("won") is False]
    failure_summary = "\n".join([
        f"  失败: {r.get('symbol')} {r.get('track')} 信号={json.dumps(r.get('signals',{}), ensure_ascii=False)}"
        for r in failures[:5]
    ])
    stats_summary = json.dumps(stats, ensure_ascii=False, indent=2)
    weights_summary = json.dumps(current_weights, ensure_ascii=False, indent=2)
    return f"""你是一个加密货币量化交易权重优化专家。

当前三轨因子权重：
{weights_summary}

过去500条信号的各因子胜率统计（win/total）：
{stats_summary}

近期失败案例（前5个）：
{failure_summary}

请基于以上数据，为 MAJOR / MACRO / ALTCOIN 三轨各输出优化后的因子权重。
要求：
1. 每轨权重之和必须 = 1.0
2. 胜率低的因子权重应降低（最低 0.05）
3. 胜率高的因子权重应提高（最高 0.45）
4. 针对失败案例中频繁出现的错误信号，明确点名并降低对应权重

严格按照以下 JSON 格式输出（仅输出JSON，不要添加任何其他文字）：
{{
  "MAJOR":   {{"vol_anomaly": 0.xx, "bb_squeeze": 0.xx, "funding_rate": 0.xx, "announcement": 0.xx, "liq_cluster": 0.xx}},
  "MACRO":   {{"vol_anomaly": 0.xx, "bb_squeeze": 0.xx, "funding_rate": 0.xx, "announcement": 0.xx, "liq_cluster": 0.xx}},
  "ALTCOIN": {{"vol_anomaly": 0.xx, "bb_squeeze": 0.xx, "funding_rate": 0.xx, "announcement": 0.xx, "liq_cluster": 0.xx}},
  "diagnosis": "一句话核心诊断"
}}"""

def _safe_normalize(weights: dict) -> dict:
    """确保每轨权重之和 = 1.0"""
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
# 主演化入口
# ══════════════════════════════════════════════════════════════
def run_evolution_cycle() -> dict:
    """
    执行一次演化周期：
    1. 读取最近500条记录
    2. 统计各因子胜率
    3. 调用 Gemini 输出新权重
    4. 归一化并保存
    5. 返回演化结果摘要
    """
    state   = get_state()
    history = load_json(HISTORY_FILE, [])
    recent  = history[-500:]

    evaluated = [r for r in recent if r.get("won") is not None]
    if len(evaluated) < 10:
        print(f"  [进化] 有效后验样本不足10条（当前{len(evaluated)}），跳过", flush=True)
        return {"skipped": True, "reason": "样本不足"}

    win_rate = sum(1 for r in evaluated if r.get("won")) / len(evaluated)
    print(f"  [进化] 启动演化周期 #{state['cycle_count']+1}", flush=True)
    print(f"  [进化] 评估样本={len(evaluated)}  胜率={win_rate*100:.1f}%", flush=True)

    stats = _analyze_history(recent)
    prompt = _build_evolution_prompt(stats, state["weights"], evaluated)
    response = gemini_call(prompt, "v10_8_evolution")

    # 解析 JSON
    new_weights = None
    diagnosis   = "无诊断"
    try:
        import re
        m = re.search(r'\{[\s\S]*\}', response)
        if m:
            parsed = json.loads(m.group())
            diagnosis = parsed.pop("diagnosis", "无诊断")
            new_weights = {
                k: v for k, v in parsed.items()
                if k in ("MAJOR", "MACRO", "ALTCOIN")
            }
    except Exception as e:
        print(f"  [进化] JSON解析失败: {e}", flush=True)

    if not new_weights:
        print(f"  [进化] Gemini返回无效，保持原权重", flush=True)
        return {"skipped": True, "reason": "Gemini响应无效"}

    new_weights = _safe_normalize(new_weights)

    # 更新状态
    state["weights"]       = new_weights
    state["last_cycle_ts"] = time.time()
    state["cycle_count"]  += 1
    log_entry = {
        "ts":        now_bjt().strftime("%Y-%m-%d %H:%M"),
        "cycle":     state["cycle_count"],
        "win_rate":  round(win_rate * 100, 1),
        "samples":   len(evaluated),
        "diagnosis": diagnosis,
        "weights":   new_weights,
    }
    state["evolution_log"].append(log_entry)
    if len(state["evolution_log"]) > 30:
        state["evolution_log"] = state["evolution_log"][-30:]
    save_json(STATE_FILE, state)

    print(f"  [进化] 演化完成！诊断: {diagnosis}", flush=True)
    print(f"  [进化] 新权重(ALTCOIN): {new_weights.get('ALTCOIN', {})}", flush=True)
    return {
        "skipped":   False,
        "cycle":     state["cycle_count"],
        "win_rate":  win_rate,
        "diagnosis": diagnosis,
        "weights":   new_weights,
    }

def maybe_evolve() -> dict | None:
    """如果到了演化周期就运行，否则返回 None"""
    state = get_state()
    if _should_run_cycle(state):
        return run_evolution_cycle()
    return None

def get_latest_log() -> list[dict]:
    return get_state().get("evolution_log", [])[-5:]
