"""
V10.8 三轨主权版 — 主调度器 (Main Orchestrator)
════════════════════════════════════════════════════════════════
三轨路由：MAJOR(BTC/ETH/SOL) · MACRO(黄金/美股) · ALTCOIN(妖币)
5分钟全市场扫描 · 30分钟宏观更新 · 48小时进化 · 4次/日审计
════════════════════════════════════════════════════════════════
"""
import os, sys, time, threading

# 将父目录加入 path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v10_8.common import (
    init_futures, init_spot, send_telegram, now_bjt, load_json, save_json,
    TG_CHAT_ID
)
from v10_8 import classifier, explosive_detector, analyzer, evolution, notifier

# ── 运行参数 ────────────────────────────────────────────────────
SCAN_INTERVAL_SEC    = 300     # 5分钟主扫描
MACRO_INTERVAL_SEC   = 1800    # 30分钟宏观刷新
POOL_REFRESH_HOUR    = 0       # 每日 00:00 刷新候选池
SCORE_PUSH_THRESHOLD = 60      # 信号 Score >= 60 立即推送
POSITIONS_FILE       = "v10_8_positions.json"

# ══════════════════════════════════════════════════════════════
# 状态
# ══════════════════════════════════════════════════════════════
_state = {
    "last_scan_ts":   0,
    "last_macro_ts":  0,
    "last_pool_day":  -1,
    "recent_signals": [],    # 本次运行收集的信号（最近50条）
    "macro_state":    None,
    "pool_count":     0,
    "ex_futures":     None,
    "ex_spot":        None,
}

def _init_exchanges():
    print("  [初始化] 创建期货/现货交易所连接...", flush=True)
    _state["ex_futures"] = init_futures()
    _state["ex_spot"]    = init_spot()

# ══════════════════════════════════════════════════════════════
# 候选池管理
# ══════════════════════════════════════════════════════════════
def _maybe_refresh_pool():
    now = now_bjt()
    day = now.timetuple().tm_yday
    if now.hour == POOL_REFRESH_HOUR and day != _state["last_pool_day"]:
        print(f"  [主调] 00:00 触发候选池每日刷新...", flush=True)
        pool = classifier.refresh_altcoin_pool(_state["ex_futures"])
        _state["pool_count"]   = len(pool)
        _state["last_pool_day"] = day

# ══════════════════════════════════════════════════════════════
# 宏观分析
# ══════════════════════════════════════════════════════════════
def _refresh_macro():
    now_ts = time.time()
    if now_ts - _state["last_macro_ts"] < MACRO_INTERVAL_SEC:
        return
    print(f"  [主调] 刷新宏观状态...", flush=True)
    macro = analyzer.get_macro_state(_state["ex_futures"], _state["ex_spot"])
    _state["macro_state"]   = macro
    _state["last_macro_ts"] = now_ts
    analyzer.print_macro_state(macro)

    # 检测溢价报警
    prem = macro.get("stock_premium", [])
    if prem:
        notifier.push_premium_alert(prem)

# ══════════════════════════════════════════════════════════════
# 主扫描
# ══════════════════════════════════════════════════════════════
def _run_scan():
    ex  = _state["ex_futures"]
    now = now_bjt()
    print(f"\n  ┌─ [{now.strftime('%H:%M')}] 三轨主扫描启动 ─────────────────────────", flush=True)

    # 构建扫描列表
    pool     = classifier.get_altcoin_pool(ex)
    _state["pool_count"] = len(pool)

    # MAJOR 轨
    major_pool = list(classifier.MAJOR_SYMBOLS)
    # MACRO 轨（黄金代币）
    macro_pool = list(classifier.MACRO_SYMBOLS)
    # ALTCOIN：Top 40 by volume，过滤掉 MAJOR/MACRO 标的（防缓存污染）
    _exclude = classifier.MAJOR_SYMBOLS | classifier.MACRO_SYMBOLS
    alt_pool   = [s for s in pool if s not in _exclude][:40]

    all_symbols   = major_pool + macro_pool + alt_pool
    track_map     = {}
    for s in major_pool: track_map[s] = "MAJOR"
    for s in macro_pool: track_map[s] = "MACRO"
    for s in alt_pool:   track_map[s] = classifier.classify(s)

    print(f"  │  MAJOR={len(major_pool)}  MACRO={len(macro_pool)}  ALTCOIN={len(alt_pool)}", flush=True)

    results = explosive_detector.scan_all(ex, all_symbols, track_map)

    hit = 0
    for sig in results:
        evolution.record_signal(sig)
        _state["recent_signals"].append(sig)
        if len(_state["recent_signals"]) > 50:
            _state["recent_signals"] = _state["recent_signals"][-50:]
        if sig["score"] >= SCORE_PUSH_THRESHOLD:
            notifier.push_signal(sig)
            hit += 1

    print(f"  │  扫描完成：{len(results)} 个信号  推送 {hit} 个（Score≥{SCORE_PUSH_THRESHOLD}）", flush=True)
    print(f"  └───────────────────────────────────────────────────────", flush=True)

# ══════════════════════════════════════════════════════════════
# 进化检查
# ══════════════════════════════════════════════════════════════
def _maybe_evolve():
    result = evolution.maybe_evolve()
    if result and not result.get("skipped"):
        cycle    = result.get("cycle", "?")
        win_rate = result.get("win_rate", 0)
        diag     = result.get("diagnosis", "")
        send_telegram(
            f"🧬 <b>[V10.8 进化完成] 第 {cycle} 轮</b>\n"
            f"  胜率={win_rate*100:.1f}%\n"
            f"  诊断: {diag}"
        )

# ══════════════════════════════════════════════════════════════
# 审计报告定时检查
# ══════════════════════════════════════════════════════════════
def _maybe_audit():
    positions = load_json(POSITIONS_FILE, [])
    notifier.maybe_push_audit(
        _state["recent_signals"],
        positions,
        _state["macro_state"],
        _state["pool_count"],
    )

# ══════════════════════════════════════════════════════════════
# 启动横幅
# ══════════════════════════════════════════════════════════════
def _print_banner():
    ts = now_bjt().strftime("%Y-%m-%d %H:%M")
    print(f"""
╔═══════════════════════════════════════════════════════════════╗
║  Sovereign Hunter V10.8 — 三轨主权版 (Three-Track Sovereign) ║
║  {ts} 北京时间                                         ║
║  🔵 MAJOR(BTC/ETH/SOL) · 🟡 MACRO(黄金/美股) · 🔴 ALTCOIN  ║
║  5min扫描 · 30min宏观 · 48H进化 · 00/06/12/18定时报告       ║
╚═══════════════════════════════════════════════════════════════╝
""", flush=True)

def _send_startup():
    send_telegram(
        f"🚀 <b>V10.8 三轨主权版 已上线</b>\n"
        f"⏰ {now_bjt().strftime('%Y-%m-%d %H:%M')} 北京时间\n"
        f"🔵 MAJOR 轨：BTC / ETH / SOL\n"
        f"🟡 MACRO 轨：黄金代币 / 美股代币溢价\n"
        f"🔴 ALTCOIN 轨：全市场妖币猎杀（Vol>50M）\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"五大信号：量比异常 · BB缩口 · 资金费率极端 · 公告 · 爆仓集群\n"
        f"进化引擎：每48H自动调权 | 审计：06/12/18/00 BJT"
    )

# ══════════════════════════════════════════════════════════════
# 主循环
# ══════════════════════════════════════════════════════════════
def main():
    _print_banner()
    _init_exchanges()

    # 初始化候选池
    print("  [主调] 初始化 ALTCOIN 候选池...", flush=True)
    pool = classifier.get_altcoin_pool(_state["ex_futures"])
    _state["pool_count"] = len(pool)
    classifier.print_pool_summary()

    # 初始化宏观状态
    print("  [主调] 初始化宏观状态...", flush=True)
    try:
        macro = analyzer.get_macro_state(_state["ex_futures"], _state["ex_spot"])
        _state["macro_state"]   = macro
        _state["last_macro_ts"] = time.time()
        analyzer.print_macro_state(macro)
    except Exception as e:
        print(f"  [主调] 宏观初始化失败（非致命）: {e}", flush=True)

    _send_startup()

    print(f"\n  [主调] 进入主循环（每{SCAN_INTERVAL_SEC//60}分钟扫描）...", flush=True)

    while True:
        loop_start = time.time()
        try:
            _maybe_refresh_pool()
            _refresh_macro()
            _run_scan()
            _maybe_evolve()
            _maybe_audit()
        except Exception as e:
            print(f"  [主调] 主循环异常（继续）: {e}", flush=True)

        elapsed = time.time() - loop_start
        sleep_t = max(0, SCAN_INTERVAL_SEC - elapsed)
        print(f"  [主调] 耗时={elapsed:.0f}s  休眠={sleep_t:.0f}s\n", flush=True)
        time.sleep(sleep_t)

if __name__ == "__main__":
    main()
