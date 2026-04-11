"""
V10.8.8 Sovereign Evolution — 主调度器
════════════════════════════════════════════════════════════════
三轨路由：MAJOR(BTC/ETH/SOL) · MACRO(黄金) · ALTCOIN(Top15妖币)
七层漏斗：Pool → Score → CoinGlass → Gate → CQ → L5.5链上 → Threshold → Whitelist
进化引擎：每48H随机森林自动调优所有参数
扫描频率：每5分钟 | CQ缓存：1小时 | 审计：00/06/12/18 BJT
════════════════════════════════════════════════════════════════
"""
import os, sys, time, logging, logging.handlers

# ── 日志滚动配置（防止磁盘撑爆）────────────────────────────
os.makedirs("logs", exist_ok=True)
_log_handler = logging.handlers.RotatingFileHandler(
    "logs/sovereign_v10_8_8.log",
    maxBytes=10_000_000,   # 单文件最大10MB
    backupCount=3,         # 保留3个备份
    encoding="utf-8",
)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        _log_handler,
    ],
)
logger = logging.getLogger("sovereign_v10_8_8")

# 将项目根目录加入 Python 路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from signal_bot.config import SCAN_INTERVAL_SECONDS, CQ_CACHE_SECONDS

# ── 全局 feeds（单例，复用连接）─────────────────────────────
from signal_bot.feeds.binance_feed      import BinanceFeed
from signal_bot.feeds.coinglass_feed    import CoinglassFeed
from signal_bot.feeds.cryptoquant_feed  import CryptoQuantFeed
from signal_bot.feeds.cryptopanic_feed  import CryptoPanicFeed
from signal_bot.feeds.lunarcrush_feed   import LunarCrushFeed

# ── 漏斗 + 引擎 ───────────────────────────────────────────
from signal_bot.funnel.layer1_pool      import CandidatePool
from signal_bot.engine.signal_fusion    import SignalFusion
from signal_bot.engine.evolution        import EvolutionEngine
from signal_bot.engine.discipline       import TradingDiscipline
from signal_bot.output.notifier         import push_signal, maybe_push_audit, push_startup, bjt_str


def main():
    """V10.8.8 主入口"""

    # ── 启动横幅 ─────────────────────────────────────────────
    logger.info("=" * 65)
    logger.info("  V10.8.8 Sovereign Evolution — 三轨主权版 启动中")
    logger.info(f"  {bjt_str()} 北京时间")
    logger.info("  🔵 MAJOR · 🟡 MACRO · 🔴 ALTCOIN (Top15)")
    logger.info("  L5.5链上审计 · RandomForest 48H进化 · Gamma锁死")
    logger.info("=" * 65)

    # ── 初始化所有数据 feeds ─────────────────────────────────
    binance_feed     = BinanceFeed()
    coinglass_feed   = CoinglassFeed()
    cryptoquant_feed = CryptoQuantFeed()
    cryptopanic_feed = CryptoPanicFeed()
    lunarcrush_feed  = LunarCrushFeed()

    feeds = {
        "binance":     binance_feed,
        "coinglass":   coinglass_feed,
        "cryptoquant": cryptoquant_feed,
        "cryptopanic": cryptopanic_feed,
        "lunarcrush":  lunarcrush_feed,
    }

    # ── 初始化漏斗引擎 ────────────────────────────────────────
    pool       = CandidatePool()
    fusion     = SignalFusion()
    evolution  = EvolutionEngine()
    discipline = TradingDiscipline()

    # ── 初始化候选池（强制首次刷新）────────────────────────
    logger.info("[主调] 初始化ALTCOIN候选池（首次加载）...")
    try:
        pool.maybe_refresh(binance_feed, force=True)
    except Exception as e:
        logger.error(f"[主调] 候选池初始化失败（继续）: {e}")

    # ── 初始化CryptoQuant宏观门控（首次刷新）────────────────
    logger.info("[主调] 初始化CryptoQuant宏观状态...")
    try:
        fusion.refresh_cq_gate(cryptoquant_feed)
    except Exception as e:
        logger.error(f"[主调] CQ门控初始化失败（继续）: {e}")

    # ── 发送启动通知 ──────────────────────────────────────────
    try:
        push_startup()
    except Exception as e:
        logger.warning(f"[主调] 启动通知发送失败: {e}")

    # ── 宏观状态（30分钟刷新） ────────────────────────────────
    _macro_state: dict = {}
    _last_macro_ts: float = 0.0
    _MACRO_INTERVAL = 1800   # 30分钟

    # ── 主循环 ────────────────────────────────────────────────
    logger.info(f"[主调] 进入主循环（每{SCAN_INTERVAL_SECONDS//60}分钟扫描）...")

    while True:
        loop_start = time.time()

        try:
            # ① 每日00:00刷新候选池
            try:
                pool.maybe_refresh(binance_feed)
            except Exception as e:
                logger.warning(f"[主调] 候选池刷新失败（跳过）: {e}")

            # ② 每小时刷新CryptoQuant（自动由CQ_CACHE_SECONDS控制）
            try:
                fusion.refresh_cq_gate(cryptoquant_feed)
            except Exception as e:
                logger.warning(f"[主调] CQ刷新失败（跳过）: {e}")

            # ③ 每30分钟刷新宏观状态
            now_ts = time.time()
            if now_ts - _last_macro_ts >= _MACRO_INTERVAL:
                try:
                    _macro_state  = _get_macro_state(binance_feed, cryptoquant_feed)
                    _last_macro_ts = now_ts
                except Exception as e:
                    logger.warning(f"[主调] 宏观刷新失败（跳过）: {e}")

            # ④ 主扫描（三轨七层漏斗）
            all_symbols, track_map = pool.get_scan_list()
            logger.info(
                f"[扫描] 开始 | "
                f"MAJOR={track_map and sum(1 for v in track_map.values() if v=='MAJOR')} "
                f"MACRO={track_map and sum(1 for v in track_map.values() if v=='MACRO')} "
                f"ALTCOIN={track_map and sum(1 for v in track_map.values() if v=='ALTCOIN')}"
            )
            hit = 0
            for sym in all_symbols:
                track = (track_map or {}).get(sym, "ALTCOIN")
                try:
                    sig = fusion.process(sym, track, feeds)
                    if sig:
                        # 纪律守护：休眠期不接受新信号
                        if not discipline.is_sleeping():
                            push_signal(sig)
                            discipline.record_signal(sig)
                            hit += 1
                        else:
                            logger.info(f"[纪律] {sym} 信号已生成但当日亏损守卫激活，跳过推送")
                except Exception as e:
                    logger.warning(f"[扫描] {sym} 处理失败（跳过）: {e}")
                time.sleep(0.3)  # 限速

            logger.info(f"[扫描] 完成 | 总计{len(all_symbols)}个标的 推送{hit}个信号")

            # ⑤ 每小时检查信号结果（win/loss/expired）
            try:
                evolution.check_signal_results()
            except Exception as e:
                logger.warning(f"[主调] 信号结果检查失败: {e}")

            # ⑥ 每48H进化
            try:
                evolution.maybe_evolve()
            except Exception as e:
                logger.warning(f"[主调] 进化引擎异常（跳过）: {e}")

            # ⑦ 审计报告（00/06/12/18 BJT）
            try:
                maybe_push_audit(_macro_state, pool.pool_count())
            except Exception as e:
                logger.warning(f"[主调] 审计推送失败: {e}")

        except Exception as e:
            logger.error(f"[主调] 主循环异常（系统继续运行）: {e}")

        elapsed = time.time() - loop_start
        sleep_t = max(0, SCAN_INTERVAL_SECONDS - elapsed)
        logger.info(f"[主调] 本轮耗时={elapsed:.0f}s  休眠={sleep_t:.0f}s\n")
        time.sleep(sleep_t)


def _get_macro_state(binance_feed, cq_feed) -> dict:
    """
    宏观状态快照（30分钟刷新）。
    包含：BTC净流向状态 / SSR分位 / 综合偏向建议
    """
    netflow = "unknown"
    ssr_pct = 0.5
    try:
        netflow = cq_feed.get_btc_netflow_status()
    except Exception:
        pass
    try:
        ssr_pct = cq_feed.get_ssr_percentile()
    except Exception:
        pass

    if netflow == "outflow" and ssr_pct <= 0.20:
        bias = "🟢 净流出+SSR低位，机构搬仓 → 看多背景"
        status_label = "鲸鱼囤币+稳定币充裕"
    elif netflow == "inflow":
        bias = "🔴 净流入交易所，抛压增加 → 谨慎看多"
        status_label = "散户踩踏风险"
    elif ssr_pct <= 0.20:
        bias = "🟡 SSR低位，稳定币充裕，但需确认流向"
        status_label = "稳定币充裕"
    else:
        bias = "⚪ 数据平稳，无明显偏向"
        status_label = "数据平稳"

    return {
        "bias":    bias,
        "onchain": {
            "netflow":      netflow,
            "ssr_pct":      ssr_pct,
            "status_label": status_label,
            "short_ban":    netflow == "outflow",
        },
    }


if __name__ == "__main__":
    main()
