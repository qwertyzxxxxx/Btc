"""
V10.8.8 Sovereign Evolution — 全局参数配置中心
所有阈值、权重、API限速、频率均在此文件集中管理。
进化引擎通过正则直接修改本文件完成参数自动调优。
"""

# ── 资产池配置 ───────────────────────────────────────────────
MAJOR_SYMBOLS           = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
MACRO_SYMBOLS           = ["XAUUSDT", "XAGUSDT", "PAXGUSDT", "XAUTUSDT"]
ALTCOIN_MIN_VOLUME_USDT = 50_000_000   # 山寨候选：24H成交额门槛（5000万USDT）
ALTCOIN_TOP_N           = 15           # 取成交量Top15（降噪，减少API消耗）
ALTCOIN_SCAN_DELAY      = 0.3          # 每枚扫描间隔（限速0.3s）

# ── 第二层：五大信号得分权重 ──────────────────────────────────
SCORE_VOLUME_SPIKE      = 20   # 进化引擎更新 04-12 10:25
SCORE_VOLUME_LOW        = 15   # A：成交量放量（低档，2.5~4倍）  V10.9.5新增
SCORE_BB_BREAKOUT       = 26   # 进化引擎更新 04-12 10:25
SCORE_FUNDING_EXTREME   = 16   # 进化引擎更新 04-12 10:25
SCORE_BINANCE_ANNOUNCE  = 16   # 进化引擎更新 04-12 10:25
SCORE_LIQ_CLUSTER       = 11   # 进化引擎更新 04-12 10:25
BASE_MAX_SCORE          = 100  # 基础满分

# ── 第二层：各信号触发阈值 ────────────────────────────────────
VOLUME_SPIKE_RATIO      = 4.0      # V10.9.5：5.0→4.0（满分档：≥4倍均量）
VOLUME_SPIKE_HALF_RATIO = 2.5      # V10.9.5：3.0→2.5（低档：2.5~4倍 → +15）
VOLUME_SPIKE_PERIOD     = 20       # 均量周期（20根1H K线）
BB_WIDTH_THRESHOLD      = 0.025    # 布林带宽度<2.5%触发缩口
BB_BREAKOUT_PCT         = 0.002    # 突破上下轨额外缓冲0.2%
FUNDING_EXTREME_LOW     = -0.0005  # 资金费<-0.05%：空头过热→看多
FUNDING_EXTREME_HIGH    = 0.0015   # 资金费>+0.15%：多头过热→看空
LIQ_CLUSTER_DIST        = 0.08     # 爆仓集群：4H振幅>8%触发
EXHAUSTION_GAIN_3DAY    = 150.0    # 3日涨幅>150%才判定暴涨标的
EXHAUSTION_VOL_RATIO    = 0.60     # 量萎缩：最新量<前2根均量×60%
INFLOW_BUY_RATIO_GATE   = 0.55     # 买力>55%触发大额入金封禁

# ── 第三层：CoinGlass轧空加分（仅ALTCOIN轨道）───────────────
COINGLASS_SHORT_SQUEEZE_SCORE    = 15         # 轧空额外加分
COINGLASS_SHORT_CLUSTER_MIN_USD  = 20_000_000 # $20M门槛
COINGLASS_SHORT_CLUSTER_RANGE    = 0.03       # 价格上方3%扫描区间
TOTAL_MAX_SCORE                  = 115        # 含轧空后总分上限
DUMP_DEFENSE_FUNDING_HIGH        = 0.001      # 资金费>0.1%触发DUMP防御
DUMP_DEFENSE_OI_SURGE_PCT        = 0.15       # OI暴增>15%触发DUMP防御

# ── 第四层：摸顶/Gamma门控 ───────────────────────────────────
RAVE_SURGE_THRESHOLD    = 0.80    # 24H涨幅>80%触发RAVE暴涨检测
RAVE_BUY_RATIO          = 0.55    # 买单占比>55%触发大额入金封禁
GAMMA_OI_SURGE_PCT      = 0.10    # OI涨幅>10%触发Gamma检测
GAMMA_PRICE_SURGE_PCT   = 0.05    # 4H价格涨>5%触发Gamma检测

# ── 第五层：CryptoQuant宏观门控 ──────────────────────────────
CQ_NETFLOW_HOURS        = 4       # BTC连续≥4H净流出触发short_ban
CQ_SSR_LOW_PERCENTILE   = 0.20    # SSR历史20%分位以下激活long_bonus

# ── 第5.5层：链上深度验证（OnChainValidator）────────────────
ONCHAIN_WHALE_RATIO_HIGH     = 0.85   # 巨鲸比例>85%警告
ONCHAIN_EXCHANGE_INFLOW_WARN = 5000   # 单次流入>5000枚触发抛压警告
ONCHAIN_STABLECOIN_SURGE_PCT = 0.10   # 稳定币流入增加>10%=普通买盘信号(+10)
ONCHAIN_SSR_STRONG_SURGE_PCT = 0.15   # V10.9.6：强力稳定币流入>15% + 底部→+20[买盘预警]
ONCHAIN_BOTTOM_PCT           = 0.05   # V10.9.6：价格在20H最低价上方5%以内=底部震荡
ONCHAIN_MINER_FLOW_WARN      = 1000   # 矿工→交易所>1000BTC警告

# ── V10.9.6 宏观熔断模式（MACRO_EVENT_MODE）─────────────────
MACRO_EVENT_CACHE_TTL        = 600    # 宏观事件检测缓存10分钟
MACRO_EVENT_WEIGHT_MACRO     = 0.70   # 熔断激活时：宏观数据权重70%（正常30%）
MACRO_EVENT_WEIGHT_TECH      = 0.30   # 熔断激活时：技术面权重30%（正常50%）
MACRO_EVENT_WEIGHT_ONCHAIN   = 0.00   # 熔断激活时：链上权重归零（新闻主导）
MACRO_EVENT_KEYWORDS = [              # 触发宏观熔断的关键词列表
    "crash", "ban", "hack", "war", "sanctions", "crisis", "emergency",
    "shutdown", "collapse", "fraud", "sec", "federal reserve",
    "interest rate hike", "regulation", "bankrupt", "contagion",
]

# ── V10.9.6 社交热度衰减算法（LunarCrush 4H MA）─────────────
SOCIAL_MOMENTUM_MA_RATIO     = 1.5   # 当前热度 > 4H均线×1.5触发计数
SOCIAL_MOMENTUM_MIN_CYCLES   = 3     # 连续3个扫描周期持续超均线→激活
SOCIAL_MOMENTUM_BONUS        = 10    # 社交热度持续爆发：ALTCOIN+10分
SOCIAL_HISTORY_HOURS         = 4     # 历史窗口：保留最近4小时数据

# ── 第六层：推送阈值控制 ─────────────────────────────────────
PUSH_THRESHOLD          = 60     # V10.9.5：75→60  ≥60分推送（激进模式）
SQUEEZE_MIN_SCORE       = 60     # 轧空触发后最低60分才推
GEMINI_MIN_SCORE        = 75     # ≥75分触发Gemini因果审计（强信号裁判门槛）
SIGNAL_STRONG_SCORE     = 80     # V10.9.5：≥80分标注[🔥 强信号/狙击位]
SIGNAL_WEAK_SCORE       = 60     # V10.9.5：60~79分标注[⚠️ 弱信号/观察位]

# ── 第七层：频道白名单 ────────────────────────────────────────
VALID_TRACKS = ["MAJOR", "MACRO", "ALTCOIN"]

# ── 扫描频率 ─────────────────────────────────────────────────
SCAN_INTERVAL_SECONDS   = 300    # 5分钟扫描一次
POOL_REFRESH_HOUR       = 0      # 每日00:00 BJT刷新候选池
CQ_CACHE_SECONDS        = 3600   # CryptoQuant本地缓存1小时
EVOLUTION_HOURS         = 48     # 每48小时进化一次

# ── 审计报告时刻（BJT整点）────────────────────────────────────
REPORT_HOURS_BJT        = [0, 6, 12, 18]

# ── 主战周期（1H主，4H辅）────────────────────────────────────
PRIMARY_TF              = "1h"
SECONDARY_TF            = "4h"

# ── ATR止盈止损比例 ───────────────────────────────────────────
ATR_STOP_MULT           = 1.5    # 止损 = entry ± ATR×1.5
RR_TP1                  = 2.0    # TP1 = entry ± ATR×2.0（1:2风险比）
RR_TP2                  = 4.0    # TP2 = entry ± ATR×4.0（1:4）
RR_TP3                  = 6.0    # TP3 = entry ± ATR×6.0（1:6）

# ── 动态杠杆范围 ─────────────────────────────────────────────
LEVERAGE_MAJOR_MAX      = 10     # MAJOR轨最高10x
LEVERAGE_MACRO_MAX      = 5      # MACRO轨最高5x
LEVERAGE_ALTCOIN_MAX    = 3      # ALTCOIN轨最高3x

# ── API容错：连续失败→休眠 ────────────────────────────────────
API_MAX_FAIL_COUNT      = 3      # 连续3次失败触发熔断
API_SLEEP_SECONDS       = 1800   # 熔断后静默休眠30分钟（V10.9.0：禁止TG刷屏）

# ── 日志滚动 ─────────────────────────────────────────────────
LOG_MAX_BYTES           = 10_000_000  # 单文件最大10MB
LOG_BACKUP_COUNT        = 3           # 保留3个备份

# ── 进化引擎 - 可进化参数范围 ────────────────────────────────
EVOLUTION_PARAM_BOUNDS = {
    "SCORE_VOLUME_SPIKE":            (10, 35),
    "SCORE_BB_BREAKOUT":             (10, 30),
    "SCORE_FUNDING_EXTREME":         (10, 30),
    "SCORE_BINANCE_ANNOUNCE":        (10, 30),
    "SCORE_LIQ_CLUSTER":             (5,  25),
    "VOLUME_SPIKE_RATIO":            (3.0, 8.0),
    "BB_WIDTH_THRESHOLD":            (0.015, 0.04),
    "FUNDING_EXTREME_LOW":           (-0.001, -0.0003),
    "FUNDING_EXTREME_HIGH":          (0.001, 0.003),
    "COINGLASS_SHORT_SQUEEZE_SCORE": (10, 25),
    "COINGLASS_SHORT_CLUSTER_MIN_USD":(10_000_000, 50_000_000),
    "COINGLASS_SHORT_CLUSTER_RANGE": (0.02, 0.06),
    "PUSH_THRESHOLD":                (60, 85),
    "SQUEEZE_MIN_SCORE":             (65, 85),
    "ONCHAIN_WHALE_RATIO_HIGH":      (0.75, 0.95),
    "ONCHAIN_EXCHANGE_INFLOW_WARN":  (2000, 10000),
    "ONCHAIN_STABLECOIN_SURGE_PCT":  (0.05, 0.20),
}

# ── 进化引擎 - 各轨最小训练样本数 ───────────────────────────
EVOLUTION_MIN_SAMPLES = {
    "MAJOR":   30,
    "MACRO":   20,
    "ALTCOIN": 50,
}
