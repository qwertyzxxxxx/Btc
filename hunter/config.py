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
SCAN_INTERVAL_SEC = 600  # 10分钟扫一次（流量减半，1H行情10分钟内不突变）

# ══════════════════════════════════════
# 主流参数
# ══════════════════════════════════════
MAJOR_LEVERAGE   = 10
MAJOR_SL_MAX_PCT = 0.03  # 止损最大3%
MAJOR_RR_MIN     = 2.0   # 最低盈亏比

# ══════════════════════════════════════
# 山寨参数
# ══════════════════════════════════════
ALT_LEVERAGE     = 3
ALT_SL_MAX_PCT   = 0.05  # 止损最大5%

# 山寨做多触发条件（A/B/C 三个独立条件，任意2个满足触发）
# A: 量比 > ALT_VOL_RATIO
# B: 当前K线收阳
# C: 资金费 < ALT_FUNDING_LOW
ALT_VOL_RATIO    = 3.0      # 量比门槛（原5倍降到3倍）
ALT_FUNDING_LOW  = -0.0005  # 资金费 < -0.05%（空头过热）

# 山寨做空触发条件（X+Y 满足即触发，Z 可选加强）
# X: 24H涨幅 > ALT_SURGE_MIN
# Y: 量比 < ALT_VOL_SHRINK
# Z: 资金费 > ALT_FUNDING_HIGH
ALT_SURGE_MIN    = 0.80   # 24H涨幅 > 80%（原50%调高，避免假信号）
ALT_VOL_SHRINK   = 0.60   # 当前量 < 均量的60%
ALT_FUNDING_HIGH = 0.0005 # 资金费 > +0.05%（原+0.10%降低门槛）

# 山寨盈亏比（独立于主流）
ALT_RR_MIN       = 1.5    # 最低1.5（原2.0，85%胜率下期望值仍为正）

# ══════════════════════════════════════
# 推送控制
# ══════════════════════════════════════
MAX_MAJOR_DAY   = 3   # 主流每天最多3个
MAX_ALT_DAY     = 5   # 山寨每天最多5个
COOLDOWN_MAJOR_H = 4  # 主流同币同方向冷却4小时
COOLDOWN_ALT_H   = 6  # 山寨同币同方向冷却6小时

# ══════════════════════════════════════
# Binance API（无也可运行，只是无法私有功能）
# 兼容 BINANCE_KEY 和 BINANCE_API_KEY 两种写法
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
# 主流、山寨可分频道；没有则全发主频道
# 兼容 TG_CHAT_ID 和 TELEGRAM_CHAT_ID 两种写法
# ══════════════════════════════════════
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
_main_chat = os.getenv("TG_CHAT_ID", os.getenv("TELEGRAM_CHAT_ID", ""))
TG_MAJOR  = os.getenv("TG_MAJOR", _main_chat)  # 主流频道
TG_ALT    = os.getenv("TG_ALT",   _main_chat)  # 山寨频道
