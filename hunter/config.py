"""
config.py — 所有参数集中管理
不需要改代码，改这里就行
"""
import os

# ══════════════════════════════════════
# 固定主流币（永远扫这三个）
# ══════════════════════════════════════
MAJOR_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

# ══════════════════════════════════════
# 山寨：从币安实时抓涨跌榜
# ══════════════════════════════════════
ALT_TOP_N = 15          # 涨榜前N + 跌榜前N

# ══════════════════════════════════════
# 扫描频率
# ══════════════════════════════════════
SCAN_INTERVAL_SEC = 600  # 10分钟扫一次

# ══════════════════════════════════════
# 主流参数
# ══════════════════════════════════════
MAJOR_LEVERAGE   = 10
MAJOR_SL_MAX_PCT = 0.03  # 止损最大3%
MAJOR_RR_MIN     = 2.0   # 最低盈亏比

# ══════════════════════════════════════
# 山寨参数（通用）
# ══════════════════════════════════════
ALT_LEVERAGE  = 3
ALT_RR_MIN    = 1.5   # 最低盈亏比

# ── 模式一：爆发第一波做多 ──────────────
# 全部满足才触发
ALT_M1_VOL_MIN    = 8.0    # 量比 > 8倍（真正爆量）
ALT_M1_CHANGE_MAX = 0.30   # 24H涨幅 < 30%（早期，没涨太多）
ALT_M1_FUND_MAX   = 0.0005 # 资金费 < +0.05%（多头未过热）

# 模式一止盈止损（基于90天回测：最大涨幅中位数62%，回撤40%）
ALT_PUMP_TP1 = 0.15    # +15%（快出，大概率能到）
ALT_PUMP_TP2 = 0.30    # +30%（中位最大涨幅一半）
ALT_PUMP_TP3 = 0.50    # +50%（接近历史最大涨幅中位数）
ALT_PUMP_SL  = 0.05    # -5% 止损硬帽（假信号1H内快速跌穿）

# ── 模式二：暴涨后做空 ───────────────────
# 全部满足才触发
ALT_M2_CHANGE_MIN   = 1.00   # 24H涨幅 > 100%（真正暴涨）
ALT_M2_VOL_MAX      = 0.50   # 量比 < 0.5（量能明显萎缩）
ALT_M2_FUND_MIN     = 0.0008 # 资金费 > +0.08%（多头过热在付钱）
ALT_M2_SHADOW_RATIO = 1.5    # 上影线 > 实体 * 1.5倍

# ══════════════════════════════════════
# 推送控制
# ══════════════════════════════════════
MAX_MAJOR_DAY    = 3  # 主流每天最多3个
MAX_ALT_DAY      = 5  # 山寨每天最多5个
COOLDOWN_MAJOR_H = 4  # 主流同币同方向冷却4小时
COOLDOWN_ALT_H   = 6  # 山寨同币同方向冷却6小时

# ══════════════════════════════════════
# Binance API
# ══════════════════════════════════════
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", os.getenv("BINANCE_KEY", ""))
BINANCE_SECRET  = os.getenv("BINANCE_SECRET", "")

# 代理（iProyal格式 host:port:user:pass → 自动转换）
_raw_proxy = os.getenv("PROXY_URL", "")
PROXY = {}
if _raw_proxy:
    _raw_proxy = _raw_proxy.strip()
    if not _raw_proxy.startswith("http"):
        _parts = _raw_proxy.split(":")
        if len(_parts) == 4:
            _h, _p, _u, _pw = _parts
            _raw_proxy = f"http://{_u}:{_pw}@{_h}:{_p}"
    PROXY = {"http": _raw_proxy, "https": _raw_proxy}

# ══════════════════════════════════════
# Telegram 频道配置
# ══════════════════════════════════════
TG_TOKEN  = os.getenv("TELEGRAM_BOT_TOKEN", "")
_main_chat = os.getenv("TG_CHAT_ID", os.getenv("TELEGRAM_CHAT_ID", ""))
TG_MAJOR  = os.getenv("TG_MAJOR", _main_chat)
TG_ALT    = os.getenv("TG_ALT",   _main_chat)
