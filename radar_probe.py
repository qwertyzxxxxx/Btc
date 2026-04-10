"""
Sovereign Hunter V6.0: Iron Law Executor · 全资产阿尔法
════════════════════════════════════════════════════════════
铁律执行官 · 静默猎杀 · 影子战绩 · 自动下单 · 永久云端潜伏

  类1 (压舱石)  : BTC / ETH / SOL
  类2 (美股科技): SNDK / QQQ   (币安合约)
  类3 (贵金属)  : XAUT          (黄金)
  类4 (热点猎场): 合约 24h 涨幅榜 Top10，流动性过滤 Vol > $50M

数据源:
  Binance fapi  · IPRoyal 德国住宅代理
  LunarCrush    · CryptoPanic 新闻感应器
  Gemini 2.5 flash-lite 逻辑审计

评分铁律 (V5.0):
  ≥ 95 分 → 自动下单 (500 USDT × 5x 杠杆)
  90-94 分 → 猎杀指令推送，等待老板确认
  75-89 分 → 影子库记录，不推 Telegram
  < 75 分  → 静默丢弃

Telegram 极简协议 (V5.0):
  只允许两类消息：
    ① 【实战简报】— 0/6/12/18:00 北京时间，6h 定时
    ② 【猎杀指令】— 评分≥90 + 复查通过，随时触发
  严禁：过程日志、API报错、启动确认、404通知

部署: Replit Reserved VM · 自动重启 · logs.txt 心跳监控
════════════════════════════════════════════════════════════
"""

import os
import sys
import re
import time
import json
import uuid
import html as _html
import argparse
import threading
import requests
import ccxt
from datetime import datetime, timezone, timedelta
import api_usage_tracker as _aut    # V10.1 API 财务审计模块
from http.server import BaseHTTPRequestHandler, HTTPServer

# ══════════════════════════════════════════════════════════════
# 密钥加载
# ══════════════════════════════════════════════════════════════
def _require(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if not val:
        print(f"[FATAL] 缺少必要环境变量：{key}")
        print(f"  → 请在 Replit Secrets 中添加 {key} 后重试。")
        sys.exit(1)
    return val

_RAW_PROXY  = _require("PROXY_URL")
TG_TOKEN    = _require("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID  = _require("TELEGRAM_CHAT_ID")

LUNAR_KEY       = os.environ.get("LUNAR_KEY",         "").strip()
GEMINI_KEY      = os.environ.get("GEMINI_API_KEY",   "").strip()
BN_KEY          = os.environ.get("BINANCE_KEY",      "").strip()
BN_SECRET       = os.environ.get("BINANCE_SECRET",   "").strip()
CRYPTOPANIC_KEY = os.environ.get("CRYPTOPANIC_KEY",  "").strip()
AUTO_TRADE      = os.environ.get("AUTO_TRADE", "false").strip().lower() == "true"

# ══════════════════════════════════════════════════════════════
# 代理规范化
# ══════════════════════════════════════════════════════════════
def _normalize_proxy(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    parts = raw.split(":")
    if len(parts) == 4:
        host, port, user, passwd = parts
        normalized = f"http://{user}:{passwd}@{host}:{port}"
        print(f"  [INFO] PROXY_URL 格式已自动修正 → {host}:{port}")
        return normalized
    print(f"[FATAL] PROXY_URL 格式无法识别：{raw[:40]}")
    sys.exit(1)

PROXY_URL  = _normalize_proxy(_RAW_PROXY)
PROXIES    = {"http": PROXY_URL, "https": PROXY_URL}
TG_API_URL = f"https://api.telegram.org/bot{TG_TOKEN}"

# ══════════════════════════════════════════════════════════════
# 四猎场配置常量
# ══════════════════════════════════════════════════════════════
CLASS1_SYMBOLS = ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"]

# 类2：美股科技（尝试合约；不存在则降级到现货 spot）
CLASS2_CANDIDATES = {
    "MUU" : ["MUU/USDT:USDT",  "MUU/USDT"],
    "SNDK": ["SNDK/USDT:USDT", "SNDK/USDT"],
    "QQQ" : ["QQQ/USDT:USDT",  "QQQ/USDT"],
}

# 类3：贵金属（按优先级依次尝试）
CLASS3_CANDIDATES = ["XAUT/USDT:USDT", "PAXG/USDT:USDT",
                     "XAUT/USDT",       "PAXG/USDT"]

CLASS4_VOL_MIN  = 50_000_000   # $50M 24h 流动性过滤

# 宏观共振阈值
GOLD_UP_THRES   =  0.3   # 黄金需涨 > 0.3%
BTC_UP_THRES    =  0.3   # BTC 需同步涨 > 0.3%
STOCK_CRASH_THR = -3.0   # 美股跌超 3% 视为暴跌

# V5.1 宏观猎手阈值
WTI_VOL_THRES   =  3.0   # 原油单日波动 > ±3% → 触发加密仓位风险重测
WTI_GEO_THRES   =  5.0   # 原油单日暴涨 > +5% → 地缘政治预警 + Telegram 弹窗
DXY_SURGE_THRES =  0.8   # 美元指数涨幅 > 0.8% → 风险警报

# V6.0 全资产阿尔法 — 多轨研究 + 高共振过滤
CONFLUENCE_GATE     = 3      # 至少 N 个因子共振才允许 A 级猎杀指令
V6_WIN_RATE_GATE    = 90     # 综合胜率因子 ≥ 90 才视为 A 级
FACTOR_WEIGHTS_FILE = "factor_weights.json"   # 动态学习权重持久化文件

# V10.3 清道夫协议 — 2026 定力框架版
JANITOR_INTERVAL_MIN     = 30    # 清道夫协议每 30 分钟重测持仓
JANITOR_SCORE_ALERT      = 75    # 监控入场线：低于此分进入警戒状态（不是平仓线）
JANITOR_DEATH_THRESHOLD  = 60    # 平仓触发死亡线：<60分 = 因果链断裂，才允许建议平仓
JANITOR_SL_SAFE_BUFFER   = 1.5   # 价格安全垫：距SL >1.5% 且 分≥70 → AI强制静默
JANITOR_COOLDOWN_MIN     = 30    # 硬核冷却：同一标的 30 分钟内严禁重复弹窗
JANITOR_CLIFF_DROP       = 10    # 旁路条件 A：评分断崖下跌 ≥10 分 → 无视冷却立即弹
JANITOR_PNL_SPIKE        = 2.0   # 旁路条件 B：浮亏突然扩大 ≥2% → 无视冷却立即弹
JANITOR_NOISE_FILTER     = 2     # 噪声过滤：分值变化 ≤2 分视为噪声，严禁推送
WHALE_THRESHOLD_USDT  = 50_000 # 巨鲸扫描：单笔成交额 > $50k USDT
KELLY_WIN_FLOOR       = 0.40   # 凯利公式最低胜率假设（保守底线）
VAS_MIN_PCT           = 0.05   # 动态仓位：最低 5% 本金
VAS_MAX_PCT           = 0.20   # 动态仓位：最高 20% 本金
MTF_PENALTY           = 15     # 多周期趋势未对齐时强制扣分

# V10.1 集成战略版 — 战略心跳
PRICE_POLLING_INTERVAL    = 300        # 价格哨兵：每 5 分钟轮询
LIQUIDATION_SCAN_INTERVAL = 600        # 清算扫描：每 10 分钟
NEWS_AUDIT_INTERVAL       = 3600       # 新闻 AI 审计：每 1 小时
SENTINEL_PRICE_MOVE       = 3.0        # 紧急哨兵：价格异动 > 3% → 立即触发审计
SENTINEL_WHALE_USDT       = 200_000    # 紧急哨兵：单笔巨鲸 > $200k → 立即触发审计
SENTINEL_COOLDOWN_S       = 1800       # 哨兵触发后 30min 冷却，防止连续误触

# V10.1 集成战略版 — 2026 策略框架
EMA_BULL_SCORE_CAP    = 89       # EMA 未三线多头排列时，多单分数不可突破 90
FGI_OVERSOLD_THRES    = 20       # F&G < 20 → 超跌奖励 +15 分
FGI_OVERBOUGHT_THRES  = 80       # F&G > 80 → 强制止盈审计 Telegram
FUNDING_HOT_THRESHOLD = 0.1      # 资金费率杀手：> 0.1% 视为过热
FUNDING_HOT_PERIODS   = 6        # 连续 6 个结算周期（≈48h）全过热触发警报
FUNDING_HISTORY_FILE  = "funding_history.json"
SL_LOCK_PROFIT_PCT    = 50.0     # 止损锁定：浮盈 ≥ 50% 时自动将 SL 移至成本+1%
SL_LOCK_COST_PLUS     = 1.0      # 止损锁定位移：成本价 +1%

# V10.0 集成主权版
WHALE_SCORE_THRESHOLD = 100_000   # 巨鲸博弈评分：单笔 > $100k USDT（V9 升级）
REGIME_WAR_WTI_THRES  = 2.0       # 战争/避险模式触发：WTI 波动 > 2%
REGIME_HUNT_BTC_RANGE = 1.5       # 妖币猎杀：BTC 24h 振幅 < 1.5%（横盘）
REGIME_HUNT_ALT_COUNT = 3         # 妖币猎杀：至少 N 个山寨涨幅 > 10%
LIQ_SCAN_LIMIT        = 100       # 清算热力图：每次拉取订单数
LIQ_DANGER_USDT       = 300_000   # 密集爆仓区阈值：$300k USDT 以上视为危险区
GEO_CRISIS_KEYWORDS   = [         # 地缘危机高权重关键词（超集）
    "iran","russia","war","airstrike","missile","sanctions","opec",
    "hormuz","strait","nuclear","military","attack","conflict",
    "ukraine","nato","taiwan","blockade","oil embargo",
]

# 交易参数
INITIAL_CAPITAL = 5_000  # USDT
TRADE_PCT       = 0.10
LEVERAGE        = 5
SCORE_AUTO      = 95     # ≥95 → 自动下单（check_again 通过后执行）
SCORE_ALERT     = 85     # 85-94 → 高价值提醒
NEWS_CRITICAL   = 85     # 新闻影响评分 ≥85 → 触发狙击逻辑
SNIPER_PUSH_SCORE = 75   # ≥75 → 记入影子战绩库
HUNT_SCORE      = 90     # ≥90 → 推送【猎杀指令】Telegram 通知
DAILY_LOSS_LIMIT = 250   # 今日亏损超过 250 USDT（5%）→ 关机休眠
SHADOW_FILE     = "shadow_trades.json"
SHADOW_TIMEOUT_H = 12    # 超时持仓判定（小时）
SPREAD_MAX_PCT  = 0.3    # 盘口价差上限（%），超过则复查中止开单
SELL_SURGE_RATIO = 0.70  # 买卖比低于此值视为卖单激增，中止开单

# 时区
WITA         = timedelta(hours=8)   # 巴厘岛 / 北京时间 UTC+8
DAILY_HOUR   = 16                  # 每天 16:00 WITA 发猎场日报
PATROL_HOURS = {0, 6, 12, 18}     # 每 6 小时巡检（北京时间）


# ══════════════════════════════════════════════════════════════
# 步骤 A：代理验证
# ══════════════════════════════════════════════════════════════
def verify_proxy(max_tries: int = 5) -> str:
    for attempt in range(1, max_tries + 1):
        print(f"  → [第{attempt}次] 获取代理出口 IP...")
        try:
            r  = requests.get("http://httpbin.org/ip", proxies=PROXIES, timeout=15)
            ip = r.json().get("origin", "未知")
            print(f"  出口 IP：{ip}")
        except Exception as e:
            print(f"\n[FATAL] 代理无法连接：{e}")
            sys.exit(1)

        try:
            chk = requests.get(
                "https://fapi.binance.com/fapi/v1/ping",
                proxies=PROXIES, timeout=12)
            if chk.status_code == 200:
                print(f"  [✓] Binance 链路畅通（IP：{ip}）")
                return ip
            elif chk.status_code == 451:
                print(f"  [✗] IP {ip} 被 Binance 地区限制（451），"
                      f"{'重试...' if attempt < max_tries else '次数耗尽'}")
                time.sleep(2)
                continue
            else:
                print(f"  [?] Binance 返回 {chk.status_code}，尝试继续...")
                return ip
        except Exception as e:
            print(f"  [WARN] Binance 连通检测异常: {e}")
            return ip

    print(f"\n[FATAL] 代理连续 {max_tries} 次均为受限 IP。")
    sys.exit(1)


# ══════════════════════════════════════════════════════════════
# 步骤 B：初始化交易所
# ══════════════════════════════════════════════════════════════
def make_exchange(private: bool = False) -> ccxt.binance:
    cfg = {
        "proxies"        : PROXIES,
        "options"        : {"defaultType": "future",
                            "adjustForTimeDifference": True},
        "timeout"        : 20_000,
        "enableRateLimit": True,
    }
    if private and BN_KEY and BN_SECRET:
        cfg["apiKey"] = BN_KEY
        cfg["secret"] = BN_SECRET
    return ccxt.binance(cfg)


def _fetch_ticker_safe(exchange: ccxt.binance, symbol: str) -> dict | None:
    """尝试获取 ticker，失败返回 None（不抛出）。"""
    try:
        t = exchange.fetch_ticker(symbol)
        return t
    except Exception:
        return None


def _fetch_oi_safe(exchange: ccxt.binance, symbol: str) -> float:
    try:
        oi = exchange.fetch_open_interest(symbol)
        return float(oi.get("openInterestAmount") or oi.get("openInterest") or 0)
    except Exception:
        return 0.0


# ══════════════════════════════════════════════════════════════
# 类1：BTC / ETH / SOL（压舱石）
# ══════════════════════════════════════════════════════════════
def get_class1(exchange: ccxt.binance) -> list[dict]:
    results = []
    for sym in CLASS1_SYMBOLS:
        base = sym.split("/")[0]
        t    = _fetch_ticker_safe(exchange, sym)
        oi   = _fetch_oi_safe(exchange, sym) if t else 0.0
        if t:
            price = float(t.get("last") or 0)
            pct   = float(t.get("percentage") or 0)
            vol   = float(t.get("quoteVolume") or 0)
            print(f"  类1 {base}: ${price:,.2f}  ({pct:+.2f}%)")
        else:
            price = pct = vol = 0.0
            print(f"  类1 {base}: 数据获取失败")
        results.append({"symbol": base, "price": price,
                        "pct": pct, "volume_usd": vol, "oi": oi})
    return results


# ══════════════════════════════════════════════════════════════
# 类2：美股科技代币（MUU / SNDK / QQQ）
# ══════════════════════════════════════════════════════════════
def get_class2(exchange: ccxt.binance, markets: dict) -> list[dict]:
    results = []
    for base, candidates in CLASS2_CANDIDATES.items():
        found = None
        for sym in candidates:
            if sym in markets:
                found = sym
                break
        if not found:
            print(f"  类2 {base}: 未在币安上市（跳过）")
            results.append({"symbol": base, "price": 0,
                            "pct": 0, "volume_usd": 0, "available": False})
            continue

        t = _fetch_ticker_safe(exchange, found)
        if t:
            price = float(t.get("last") or 0)
            pct   = float(t.get("percentage") or 0)
            vol   = float(t.get("quoteVolume") or 0)
            print(f"  类2 {base} ({found}): ${price:,.4f}  ({pct:+.2f}%)")
        else:
            price = pct = vol = 0.0
            print(f"  类2 {base}: 行情获取失败")
        results.append({"symbol": base, "price": price,
                        "pct": pct, "volume_usd": vol, "available": True})
    return results


# ══════════════════════════════════════════════════════════════
# 类3：贵金属（XAUT / PAXG）
# ══════════════════════════════════════════════════════════════
def get_class3(exchange: ccxt.binance, markets: dict) -> dict:
    for sym in CLASS3_CANDIDATES:
        if sym not in markets:
            continue
        t = _fetch_ticker_safe(exchange, sym)
        if t:
            base  = sym.split("/")[0]
            price = float(t.get("last") or 0)
            pct   = float(t.get("percentage") or 0)
            vol   = float(t.get("quoteVolume") or 0)
            print(f"  类3 {base} ({sym}): ${price:,.2f}  ({pct:+.2f}%)")
            return {"symbol": base, "price": price,
                    "pct": pct, "volume_usd": vol, "available": True}

    print("  类3 黄金：XAUT/PAXG 均不在市场列表中")
    return {"symbol": "XAUT", "price": 0, "pct": 0,
            "volume_usd": 0, "available": False}


# ══════════════════════════════════════════════════════════════
# 类4：热点猎场（流动性过滤后的涨幅榜 Top10）
# ══════════════════════════════════════════════════════════════
def get_class4(exchange: ccxt.binance) -> tuple[list[dict], list[dict]]:
    print("  → 拉取全市场合约 tickers...")
    try:
        tickers = exchange.fetch_tickers()
    except Exception as e:
        print(f"  [FATAL] 合约榜单获取失败: {e}")
        sys.exit(1)

    movers = []
    for sym, t in tickers.items():
        if not sym.endswith("/USDT:USDT"):
            continue
        pct = t.get("percentage")
        vol = float(t.get("quoteVolume") or 0)
        if pct is None:
            continue
        if vol < CLASS4_VOL_MIN:
            continue   # 流动性不足，过滤掉
        movers.append({
            "symbol"    : sym.split("/")[0],
            "pct"       : float(pct),
            "price"     : float(t.get("last") or 0),
            "volume_usd": vol,
        })

    gainers = sorted(movers, key=lambda x: x["pct"], reverse=True)[:10]
    losers  = sorted(movers, key=lambda x: x["pct"])[:10]
    print(f"  共解析 {len(movers)} 个流动性合格合约（Vol>$50M）")
    return gainers, losers


# ══════════════════════════════════════════════════════════════
# 宏观共振判断
# ══════════════════════════════════════════════════════════════
def check_macro_resonance(
    class1: list[dict],
    class2: list[dict],
    class3: dict,
) -> tuple[bool, dict]:
    """
    返回 (is_resonance, macro_state_dict)
    macro_state 用于 Gemini 审计提示词 + Telegram 报告。
    """
    btc_pct  = next((x["pct"] for x in class1 if x["symbol"] == "BTC"), 0.0)
    eth_pct  = next((x["pct"] for x in class1 if x["symbol"] == "ETH"), 0.0)
    gold_pct = class3.get("pct", 0.0)

    # 美股：取所有可用类2标的的最小涨跌幅（最弱一端）
    avail_c2 = [x for x in class2 if x.get("available") and x["pct"] != 0]
    stock_min = min((x["pct"] for x in avail_c2), default=0.0)
    stock_avg = (sum(x["pct"] for x in avail_c2) / len(avail_c2)) if avail_c2 else 0.0

    gold_up     = gold_pct  > GOLD_UP_THRES
    btc_up      = btc_pct   > BTC_UP_THRES
    stock_ok    = stock_min > STOCK_CRASH_THR   # 没有暴跌

    is_resonance = gold_up and btc_up and stock_ok

    macro_state = {
        "btc_pct"      : btc_pct,
        "eth_pct"      : eth_pct,
        "gold_pct"     : gold_pct,
        "stock_min_pct": stock_min,
        "stock_avg_pct": stock_avg,
        "gold_up"      : gold_up,
        "btc_up"       : btc_up,
        "stock_ok"     : stock_ok,
        "is_resonance" : is_resonance,
    }

    status = "✅ 共振激活" if is_resonance else "😴 条件未满足"
    print(f"  宏观共振：{status}")
    print(f"    金={gold_pct:+.2f}% {'✓' if gold_up else '✗'}  "
          f"BTC={btc_pct:+.2f}% {'✓' if btc_up else '✗'}  "
          f"股市={stock_min:+.2f}% {'✓' if stock_ok else '✗'}")

    return is_resonance, macro_state


# ══════════════════════════════════════════════════════════════
# V5.1 宏观市场：WTI 原油 + DXY 美元指数（Yahoo Finance 免费接口）
# ══════════════════════════════════════════════════════════════
_MACRO_TICKERS = {
    "WTI": "CL=F",        # WTI 原油期货
    "DXY": "DX-Y.NYB",   # 美元指数
    "USO": "USO",         # WTI ETF（备用）
}

def get_macro_market() -> dict:
    """
    拉取 WTI 原油 & DXY 美元指数行情（Yahoo Finance，无需 Key）。
    返回:
      {
        "wti_price": float, "wti_pct": float, "wti_ok": bool,
        "dxy_price": float, "dxy_pct": float, "dxy_ok": bool,
        "geo_alert": bool,   # WTI 单日暴涨 > WTI_GEO_THRES
        "risk_recheck": bool # WTI 波动 > WTI_VOL_THRES
      }
    """
    result = {
        "wti_price": 0.0, "wti_pct": 0.0, "wti_ok": False,
        "dxy_price": 0.0, "dxy_pct": 0.0, "dxy_ok": False,
        "geo_alert": False, "risk_recheck": False,
    }

    def _yf_quote(ticker: str) -> tuple[float, float]:
        """返回 (current_price, pct_change_24h)"""
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
        headers = {"User-Agent": "Mozilla/5.0"}
        try:
            r = requests.get(url, headers=headers, proxies=PROXIES,
                             params={"interval": "1d", "range": "2d"}, timeout=12)
            if r.status_code != 200:
                return 0.0, 0.0
            data = r.json()
            meta  = data["chart"]["result"][0]["meta"]
            price = float(meta.get("regularMarketPrice") or 0)
            prev  = float(meta.get("chartPreviousClose") or meta.get("previousClose") or 0)
            pct   = ((price - prev) / prev * 100) if prev else 0.0
            return price, pct
        except Exception as ex:
            print(f"  [WARN] Yahoo Finance {ticker}: {ex}")
            return 0.0, 0.0

    print("  [V5.1] 抓取 WTI 原油行情...")
    wti_price, wti_pct = _yf_quote("CL=F")
    if wti_price == 0.0:
        print("  [V5.1] WTI 主接口失败，尝试 USO ETF...")
        wti_price, wti_pct = _yf_quote("USO")

    if wti_price > 0:
        result["wti_price"]    = wti_price
        result["wti_pct"]      = wti_pct
        result["wti_ok"]       = True
        result["geo_alert"]    = wti_pct >= WTI_GEO_THRES
        result["risk_recheck"] = abs(wti_pct) >= WTI_VOL_THRES
        print(f"    WTI: ${wti_price:.2f}  {wti_pct:+.2f}%"
              f"{'  ⚠️ 地缘预警' if result['geo_alert'] else ''}"
              f"{'  🔄 风险重测' if result['risk_recheck'] else ''}")

    print("  [V5.1] 抓取 DXY 美元指数行情...")
    dxy_price, dxy_pct = _yf_quote("DX-Y.NYB")
    if dxy_price > 0:
        result["dxy_price"] = dxy_price
        result["dxy_pct"]   = dxy_pct
        result["dxy_ok"]    = True
        print(f"    DXY: {dxy_price:.2f}  {dxy_pct:+.2f}%")

    return result


def _crypto_risk_recheck(class1: list[dict], macro_mkt: dict) -> str:
    """
    当 WTI 波动超阈值时，对加密仓位进行风险重测，返回分析文案。
    """
    wti_pct = macro_mkt.get("wti_pct", 0)
    dxy_pct = macro_mkt.get("dxy_pct", 0)
    btc_pct = next((x["pct"] for x in class1 if x["symbol"] == "BTC"), 0.0)
    eth_pct = next((x["pct"] for x in class1 if x["symbol"] == "ETH"), 0.0)

    # 相关性判断
    if wti_pct > 0 and btc_pct < 0:
        corr_note = "原油↑加密↓ — 资金流向避险能源，加密承压"
    elif wti_pct > 0 and btc_pct > 0:
        corr_note = "原油↑加密↑ — 风险偏好同步走强，流动性充裕"
    elif wti_pct < 0 and btc_pct > 0:
        corr_note = "原油↓加密↑ — 通缩预期缓解，科技/加密获益"
    else:
        corr_note = "原油↓加密↓ — 全面避险模式，需谨慎"

    dxy_note = "美元走强 → 加密承压" if dxy_pct > DXY_SURGE_THRES else (
               "美元走弱 → 加密获益" if dxy_pct < -DXY_SURGE_THRES else "美元平稳")

    lines = [
        f"🔄 <b>加密仓位风险重测（原油波动触发）</b>",
        f"  WTI 波动：<code>{wti_pct:+.2f}%</code>  DXY：<code>{dxy_pct:+.2f}%</code>",
        f"  BTC：<code>{btc_pct:+.2f}%</code>  ETH：<code>{eth_pct:+.2f}%</code>",
        f"  相关性判断：{corr_note}",
        f"  美元信号：{dxy_note}",
    ]
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════
# LunarCrush 社交 Alpha（类4热点榜 Top3 扫描）
# ══════════════════════════════════════════════════════════════
_LUNAR_SLUG: dict[str, str] = {
    "BTC"   : "bitcoin",       "ETH"   : "ethereum",
    "SOL"   : "solana",        "BNB"   : "binancecoin",
    "XRP"   : "ripple",        "DOGE"  : "dogecoin",
    "ADA"   : "cardano",       "AVAX"  : "avalanche-2",
    "DOT"   : "polkadot",      "LINK"  : "chainlink",
    "MATIC" : "matic-network", "UNI"   : "uniswap",
    "ATOM"  : "cosmos",        "LTC"   : "litecoin",
    "TAO"   : "bittensor",     "NEAR"  : "near-protocol",
    "SUI"   : "sui",           "APT"   : "aptos",
    "OP"    : "optimism",      "ARB"   : "arbitrum",
    "INJ"   : "injective-protocol",
    "SEI"   : "sei-network",
}

def get_social_alpha(gainers_top3: list[dict]) -> list[dict]:
    if not LUNAR_KEY:
        print("  [SKIP] LUNAR_KEY 未设置")
        return []

    headers = {"Authorization": f"Bearer {LUNAR_KEY}"}
    results: list[dict] = []

    for coin_data in gainers_top3:
        symbol = coin_data["symbol"]
        slug   = _LUNAR_SLUG.get(symbol, symbol.lower())

        try:
            resp = requests.get(
                f"https://lunarcrush.com/api4/public/coins/{slug}/v1",
                headers=headers, timeout=12)
            if resp.status_code == 401:
                print("  [401] LunarCrush Key 已过期，请重新生成。")
                break
            if resp.status_code == 404:
                print(f"  [SKIP] {symbol} 不在 LunarCrush 数据库")
                continue
            resp.raise_for_status()

            raw  = resp.json().get("data", {})
            rank = int(raw.get("alt_rank") or 9999)
            dom  = float(raw.get("social_dominance") or 0)
            sent = float(raw.get("sentiment") or 0)
            gal  = float(raw.get("galaxy_score") or 0)

            is_alpha = (rank < 10) and (sent > 0)
            tag      = "🔥 ALPHA" if is_alpha else ""
            print(f"  {symbol}: AltRank=#{rank}  Sentiment={sent:.1f}  "
                  f"SocDom={dom:.2f}%  Galaxy={gal:.1f}  {tag}")

            results.append({
                "symbol"          : symbol,
                "pct"             : coin_data["pct"],
                "price"           : coin_data["price"],
                "alt_rank"        : rank,
                "social_dominance": dom,
                "sentiment"       : sent,
                "galaxy_score"    : gal,
                "is_alpha"        : is_alpha,
            })
        except Exception as e:
            print(f"  [WARN] {symbol} LunarCrush 失败: {e}")

    return results


# ══════════════════════════════════════════════════════════════
# Gemini 深度宏观审计（评分制）
# ══════════════════════════════════════════════════════════════
def gemini_macro_audit(macro_state: dict, alpha_coins: list[dict]) -> tuple[int, str]:
    """
    返回 (score: int 0-100, analysis: str)
    未命中或异常 → (0, "")
    """
    if not alpha_coins or not GEMINI_KEY:
        if alpha_coins and not GEMINI_KEY:
            print("  [SKIP] GEMINI_API_KEY 未设置")
        return 0, ""

    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_KEY)
        model = genai.GenerativeModel("gemini-2.5-flash-lite")

        coins_desc = "\n".join(
            f"  • {x['symbol']}: 合约24h涨幅{x['pct']:.2f}%，"
            f"AltRank #{x['alt_rank']}，社交占比{x['social_dominance']:.2f}%，"
            f"Sentiment {x['sentiment']:.1f}"
            for x in alpha_coins
        )

        macro_desc = (
            f"黄金 {macro_state['gold_pct']:+.2f}%（{'上涨' if macro_state['gold_up'] else '未涨'}）、"
            f"BTC {macro_state['btc_pct']:+.2f}%（{'上涨' if macro_state['btc_up'] else '未涨'}）、"
            f"美股指数 {macro_state['stock_avg_pct']:+.2f}%（{'正常' if macro_state['stock_ok'] else '暴跌'}）"
        )

        prompt = (
            "你是全球顶级加密宏观量化分析师。当前市场同时出现以下宏观共振信号：\n\n"
            f"【宏观环境】{macro_desc}\n\n"
            f"【热点 Alpha 候选】\n{coins_desc}\n\n"
            "请执行深度逻辑审计，完成以下4步（每步≤30字，中文）：\n"
            "① 宏观环境是否支持风险资产上行？理由。\n"
            "② 热点币的涨幅是否由真实叙事驱动（非庄家拉盘）？\n"
            "③ 最大风险点是什么（流动性陷阱 / 假突破 / FOMO情绪）？\n"
            "④ 综合建议：规避 / 观察 / 轻仓关注 / 积极布局？\n\n"
            "最后输出一行：【评分: XX】（XX为0-100的整数，"
            "95+代表极高确信度可操作，85-94代表高价值潜伏，<85代表观望）\n\n"
            "严格按照①②③④【评分: XX】格式输出，不要任何多余内容。"
        )

        resp  = model.generate_content(prompt)
        try:   # V10.1 API 成本追踪
            _aut.record_gemini_call(
                resp.usage_metadata.prompt_token_count,
                resp.usage_metadata.candidates_token_count,
                "macro_audit",
            )
        except Exception:
            _aut.record_gemini_call(len(prompt)//4, len(resp.text)//4, "macro_audit")
        text  = resp.text.strip()

        # 提取评分
        import re
        m     = re.search(r"【评分[：:]\s*(\d+)】", text)
        score = int(m.group(1)) if m else 0
        print(f"  [Gemini] 审计完成，评分：{score}")
        return score, text

    except Exception as e:
        print(f"  [WARN] Gemini 审计失败: {e}")
        return 0, ""


# ══════════════════════════════════════════════════════════════
# V5.1 地缘政治影响分析（霍尔木兹海峡专项审计）
# ══════════════════════════════════════════════════════════════
_HORMUZ_KEYWORDS = [
    "hormuz", "霍尔木兹", "iran", "伊朗", "strait", "oil", "crude",
    "middle east", "中东", "opec", "oilfield", "sanction", "制裁",
    "geopolit", "地缘", "israel", "以色列", "houthi", "胡塞",
    "tanker", "油轮", "persian gulf", "波斯湾", "saudi", "沙特",
]

def gemini_geopolitical_audit(
    wti_pct: float,
    dxy_pct: float,
    news_items: list[dict],
) -> str:
    """
    地缘政治影响分析 — 专门审计霍尔木兹/中东/原油相关新闻。
    仅在 WTI 波动 > WTI_VOL_THRES 或存在相关新闻时触发。
    返回分析文案（空字符串 = 未触发）。
    """
    if not GEMINI_KEY:
        return ""

    # 筛选地缘/原油相关新闻
    geo_news = [
        n for n in news_items
        if any(kw in (n.get("title", "") + n.get("domain", "")).lower()
               for kw in _HORMUZ_KEYWORDS)
    ]

    if not geo_news and abs(wti_pct) < WTI_VOL_THRES:
        return ""

    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_KEY)
        model = genai.GenerativeModel("gemini-2.5-flash-lite")

        news_desc = "\n".join(
            f"  [{i+1}] {n.get('title','')[:80]}"
            for i, n in enumerate(geo_news[:5])
        ) if geo_news else "  （无直接相关新闻，基于 WTI 价格波动分析）"

        prompt = (
            "你是全球顶级地缘政治量化分析师，专注于霍尔木兹海峡和中东原油风险。\n\n"
            f"【当前市场数据】\n"
            f"  WTI 原油：{wti_pct:+.2f}%（{'暴涨预警' if wti_pct >= WTI_GEO_THRES else '正常波动'}）\n"
            f"  DXY 美元：{dxy_pct:+.2f}%\n\n"
            f"【相关地缘新闻】\n{news_desc}\n\n"
            "请执行地缘政治影响审计（每步≤30字，中文）：\n"
            "① 霍尔木兹海峡/中东局势当前风险等级？（低/中/高/极高）\n"
            "② 原油波动是否具有地缘政治驱动性？理由。\n"
            "③ 对全球加密货币市场的传导路径和时间窗口？\n"
            "④ 建议交易者的应对动作：加密仓位是否需要对冲？\n\n"
            "最后输出：【地缘风险: X级】（X为低/中/高/极高）\n"
            "严格按照①②③④【地缘风险: X级】格式输出，不要任何多余内容。"
        )

        resp = model.generate_content(prompt)
        try:   # V10.1 API 成本追踪
            _aut.record_gemini_call(
                resp.usage_metadata.prompt_token_count,
                resp.usage_metadata.candidates_token_count,
                "geo_audit",
            )
        except Exception:
            _aut.record_gemini_call(len(prompt)//4, len(resp.text)//4, "geo_audit")
        text = resp.text.strip()
        print(f"  [V5.1-Geo] 地缘政治审计完成")
        return text

    except Exception as e:
        print(f"  [WARN] 地缘政治审计失败: {e}")
        return ""


# ══════════════════════════════════════════════════════════════
# 自动交易信号（评分 ≥ SCORE_AUTO）
# ══════════════════════════════════════════════════════════════
def auto_trade_signal(alpha_coin: dict, score: int) -> str:
    """
    若 AUTO_TRADE=true 且 BN_KEY/BN_SECRET 已配置，执行实际下单；
    否则仅生成信号文案推送 Telegram。
    返回信号文案字符串（无论是否实际下单）。
    """
    symbol   = alpha_coin["symbol"]
    price    = alpha_coin["price"]
    margin   = INITIAL_CAPITAL * TRADE_PCT         # 500 USDT
    notional = margin * LEVERAGE                   # 2500 USDT
    qty      = round(notional / price, 4) if price > 0 else 0

    sig_text = (
        f"🚨 <b>AUTO SIGNAL — 宏观共振激活</b>\n"
        f"  标的：<b>{symbol}/USDT 永续</b>\n"
        f"  方向：<b>LONG</b>\n"
        f"  杠杆：<b>{LEVERAGE}x</b>\n"
        f"  保证金：<b>{margin:.0f} USDT</b>（总仓位 {notional:.0f} USDT）\n"
        f"  参考入场价：<code>{price:,.4f}</code>  数量：<code>{qty}</code>\n"
        f"  Gemini 评分：<b>{score}/100</b>\n"
    )

    if AUTO_TRADE and BN_KEY and BN_SECRET:
        try:
            ex = make_exchange(private=True)
            ex.load_markets()
            ex.set_leverage(LEVERAGE, f"{symbol}/USDT:USDT")
            order = ex.create_market_buy_order(
                f"{symbol}/USDT:USDT",
                qty,
                {"reduceOnly": False}
            )
            sig_text += f"  ✅ 实际下单成功：OrderID <code>{order['id']}</code>\n"
            print(f"  [AUTO TRADE] 下单成功：{symbol} qty={qty}")
        except Exception as e:
            sig_text += f"  ⚠️ 自动下单失败（信号仍有效）：{e}\n"
            print(f"  [AUTO TRADE] 下单失败: {e}")
    else:
        sig_text += "  📋 <i>仅信号，未实际下单（需设置 AUTO_TRADE=true + Binance Keys）</i>\n"

    return sig_text


# ══════════════════════════════════════════════════════════════
# 格式化工具
# ══════════════════════════════════════════════════════════════
def _fmt(price: float) -> str:
    if price >= 1000: return f"{price:,.2f}"
    if price >= 1:    return f"{price:.4f}"
    return f"{price:.6f}"

def _vol(v: float) -> str:
    if v >= 1e9: return f"{v/1e9:.2f}B"
    if v >= 1e6: return f"{v/1e6:.1f}M"
    return f"{v:,.0f}"

def _sign(pct: float) -> str:
    return "+" if pct >= 0 else ""

def _arrow(pct: float) -> str:
    if pct >  1.0: return "↑↑"
    if pct >  0.1: return "↑"
    if pct < -1.0: return "↓↓"
    if pct < -0.1: return "↓"
    return "→"


# ══════════════════════════════════════════════════════════════
# 构建《猎场日报》Telegram 报告
# ══════════════════════════════════════════════════════════════
def build_daily_report(
    proxy_ip    : str,
    class1      : list[dict],
    class2      : list[dict],
    class3      : dict,
    gainers     : list[dict],
    losers      : list[dict],
    macro_state : dict,
    social_items: list[dict],
    score       : int,
    gemini_text : str,
    trade_sig   : str,
) -> str:
    now_utc  = datetime.now(timezone.utc)
    now_wita = now_utc + WITA
    ts = (f"🕐 {now_wita.strftime('%Y-%m-%d %H:%M')} 巴厘岛时间  "
          f"({now_utc.strftime('%H:%M')} UTC)")

    # ── 宏观势能摘要 ──────────────────────────────────────────
    def _strength(pct: float) -> str:
        if pct >  2: return "强势 ↑↑"
        if pct >  0: return "偏强 ↑"
        if pct > -2: return "偏弱 ↓"
        return "弱势 ↓↓"

    gold_sym  = class3.get("symbol", "XAUT")
    gold_pct  = class3.get("pct", 0)
    btc_pct   = macro_state["btc_pct"]
    eth_pct   = macro_state["eth_pct"]
    stock_avg = macro_state["stock_avg_pct"]
    res_flag  = macro_state["is_resonance"]

    macro_line = (
        f"  类3 黄金 {gold_sym}：{_strength(gold_pct)}（{_sign(gold_pct)}{gold_pct:.2f}%）\n"
        f"  类1 BTC：{_strength(btc_pct)}（{_sign(btc_pct)}{btc_pct:.2f}%）\n"
        f"  类1 ETH：{_strength(eth_pct)}（{_sign(eth_pct)}{eth_pct:.2f}%）\n"
        f"  类2 美股均值：{_strength(stock_avg)}（{_sign(stock_avg)}{stock_avg:.2f}%）\n"
    )

    resonance_badge = (
        "🔥 <b>宏观共振激活</b> — 黄金+BTC同涨，美股未暴跌"
        if res_flag else
        "😴 <b>宏观共振未激活</b> — 系统正在休眠，正在过滤当前市场噪音"
    )

    # ── 类1 区块 ──────────────────────────────────────────────
    c1_block = ""
    for t in class1:
        c1_block += (
            f"  {t['symbol']:<5} <code>{_fmt(t['price'])}</code>  "
            f"<code>{_sign(t['pct'])}{t['pct']:.2f}%</code> {_arrow(t['pct'])}\n"
            f"       成交额 <code>{_vol(t['volume_usd'])}</code>  "
            f"OI <code>{_vol(t['oi'])}</code>\n"
        )

    # ── 类2 区块 ──────────────────────────────────────────────
    c2_block = ""
    for t in class2:
        if t.get("available") and t["price"] > 0:
            c2_block += (
                f"  {t['symbol']:<6} <code>{_fmt(t['price'])}</code>  "
                f"<code>{_sign(t['pct'])}{t['pct']:.2f}%</code> {_arrow(t['pct'])}\n"
            )
        else:
            c2_block += f"  {t['symbol']:<6} <i>未上市</i>\n"
    if not c2_block:
        c2_block = "  （类2标的暂未在币安上市）\n"

    # ── 类3 区块 ──────────────────────────────────────────────
    if class3.get("available") and class3["price"] > 0:
        c3_block = (
            f"  {gold_sym} <code>{_fmt(class3['price'])}</code>  "
            f"<code>{_sign(gold_pct)}{gold_pct:.2f}%</code> {_arrow(gold_pct)}\n"
            f"  成交额 <code>{_vol(class3['volume_usd'])}</code>\n"
        )
    else:
        c3_block = "  （黄金合约暂无数据）\n"

    # ── 类4 涨跌榜 ────────────────────────────────────────────
    def rank_block(items: list[dict]) -> str:
        if not items: return "  暂无数据\n"
        out = ""
        for i, it in enumerate(items, 1):
            out += (
                f"  {i:>2}. {it['symbol']:<10}"
                f"<code>{_sign(it['pct'])}{it['pct']:.2f}%</code>  "
                f"<code>{_fmt(it['price'])}</code>  "
                f"Vol <code>{_vol(it['volume_usd'])}</code>\n"
            )
        return out

    # ── 社交 Alpha 区块 ───────────────────────────────────────
    social_block = ""
    if social_items:
        social_block = "━━━━━━━━━━━━━━━━━━━━━━━━━━\n🧠 <b>社交 Alpha 扫描（类4 Top3）</b>\n"
        for s in social_items:
            badge = " 🔥<b>ALPHA</b>" if s["is_alpha"] else ""
            social_block += (
                f"  <b>{s['symbol']}</b>{badge}  "
                f"社交排名 <code>#{s['alt_rank']}</code>  "
                f"讨论占比 <code>{s['social_dominance']:.2f}%</code>  "
                f"情绪 <code>{s['sentiment']:.1f}</code>\n"
            )

    # ── Gemini 审计区块 ───────────────────────────────────────
    gemini_block = ""
    if gemini_text:
        score_badge  = "🚨 AUTO SIGNAL" if score >= SCORE_AUTO else (
                       "⚡ 高价值潜伏"  if score >= SCORE_ALERT else "📋 观望")
        safe_gemini  = _html.escape(gemini_text)
        gemini_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 <b>Gemini 宏观审计</b>  {score_badge} <code>{score}/100</code>\n"
            f"<pre>{safe_gemini}</pre>\n"
        )

    # ── 交易信号区块 ──────────────────────────────────────────
    trade_block = f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n{trade_sig}" if trade_sig else ""

    return (
        "🏹 <b>Sovereign Hunter V4.1 · 猎场日报</b>\n"
        f"{ts}\n"
        f"🌐 出口 IP：<code>{proxy_ip}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📡 <b>宏观势能摘要</b>\n"
        f"{macro_line}"
        f"{resonance_badge}\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🏔️ <b>类1 压舱石</b>\n"
        f"{c1_block}"
        "📈 <b>类2 美股科技代币</b>\n"
        f"{c2_block}"
        "🥇 <b>类3 贵金属（黄金）</b>\n"
        f"{c3_block}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🟢 <b>类4 热点猎场 涨幅 Top10</b>（Vol > $50M）\n"
        f"{rank_block(gainers)}"
        "🔴 <b>类4 热点猎场 跌幅 Top10</b>\n"
        f"{rank_block(losers)}"
        f"{social_block}"
        f"{gemini_block}"
        f"{trade_block}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔗 <i>Binance fapi（住宅代理） · LunarCrush · Gemini 1.5 Flash</i>"
    )


# ══════════════════════════════════════════════════════════════
# Telegram 发送（分段 + 自动重试 3 次）
# ══════════════════════════════════════════════════════════════
def _strip_html_tags(text: str) -> str:
    """移除所有 HTML 标签，转为纯文本（Telegram fallback 用）。"""
    import re as _re
    clean = _re.sub(r'<[^>]+>', '', text)
    # 还原常用 HTML 实体
    clean = clean.replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')
    clean = clean.replace('&quot;', '"').replace('&#39;', "'")
    return clean


def send_telegram(text: str, max_retries: int = 3) -> bool:
    """
    发送 Telegram 消息；超过 4000 字自动分段。
    单段最多重试 max_retries 次（指数退避），全部成功返回 True。
    V7.0：HTML 解析失败时自动降级为纯文本重发，确保消息必达。
    """
    MAX    = 4000
    chunks = [text[i:i + MAX] for i in range(0, len(text), MAX)]
    all_ok = True

    for idx, chunk in enumerate(chunks):
        sent       = False
        html_failed = False   # 标记 HTML 模式是否失败

        for attempt in range(1, max_retries + 1):
            try:
                # HTML 模式失败过则用纯文本降级
                payload_text = _strip_html_tags(chunk) if html_failed else chunk
                parse_mode   = None if html_failed else "HTML"
                payload = {"chat_id": TG_CHAT_ID, "text": payload_text}
                if parse_mode:
                    payload["parse_mode"] = parse_mode

                resp = requests.post(
                    f"{TG_API_URL}/sendMessage",
                    json=payload,
                    timeout=15,
                )
                if resp.ok:
                    mode_tag = "[纯文本]" if html_failed else "[HTML]"
                    print(f"[OK] Telegram 段{idx+1}/{len(chunks)} 已发送{mode_tag}")
                    sent = True
                    break
                else:
                    err_text = resp.text[:120]
                    print(f"[WARN] Telegram 段{idx+1} 第{attempt}次失败 "
                          f"{resp.status_code}: {err_text}")
                    # 检测 HTML 解析错误 → 降级到纯文本
                    if resp.status_code == 400 and (
                        "parse entities" in err_text or "Unsupported" in err_text
                    ):
                        print(f"  → HTML 解析错误，下次尝试降级为纯文本")
                        html_failed = True
            except Exception as e:
                print(f"[WARN] Telegram 段{idx+1} 第{attempt}次异常: {e}")

            if attempt < max_retries:
                time.sleep(2 ** attempt)   # 2s → 4s → 8s 退避

        if not sent:
            print(f"[ERR] Telegram 段{idx+1} 重试 {max_retries} 次均失败")
            all_ok = False

        time.sleep(0.4)

    return all_ok


# ══════════════════════════════════════════════════════════════
# V5.0 心跳记录器（每小时写入 logs.txt，Deployment 健康检测）
# ══════════════════════════════════════════════════════════════
HEARTBEAT_FILE = "logs.txt"

def write_heartbeat(status: str = "OK", extra: str = "") -> None:
    """
    向 logs.txt 追加一行心跳记录。
    Replit Deployment 可通过此文件判断进程是否存活。
    格式: 2026-04-09 10:17 UTC | V5.0 | STATUS | [extra]
    """
    now_utc = datetime.now(timezone.utc)
    ts      = now_utc.strftime("%Y-%m-%d %H:%M UTC")
    line    = f"{ts} | V5.0 Iron Law | {status}"
    if extra:
        line += f" | {extra}"
    try:
        with open(HEARTBEAT_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        print(f"[WARN] 心跳写入失败: {e}")
    print(f"  [💓心跳] {line}")


# ══════════════════════════════════════════════════════════════
# V5.0 健康检查 HTTP 服务器（Replit Deployment 必需）
# ══════════════════════════════════════════════════════════════
class _HealthHandler(BaseHTTPRequestHandler):
    """极简 HTTP 处理器：/health → 200 OK，其余 → 200 OK（防止 Replit 误判停机）"""

    _start_time = time.time()

    def do_GET(self):
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        uptime  = int(time.time() - _HealthHandler._start_time)
        body    = (
            f"Sovereign Hunter V5.0 ONLINE\n"
            f"Time : {now_utc}\n"
            f"Up   : {uptime // 3600}h {(uptime % 3600) // 60}m\n"
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass   # 静默：不向 stdout 输出 HTTP 访问日志


def start_health_server() -> None:
    """
    在后台线程启动健康检查 HTTP 服务器。
    - 生产部署：Replit 注入 PORT，绑定该端口（健康探针必须通过）
    - 本地开发：依次尝试 8082 → 9000 → 9001，避免与其他服务冲突
    - 全部占用时静默跳过，不影响主程序运行
    """
    env_port = os.environ.get("PORT")
    candidates = (
        [int(env_port)] if env_port               # 生产：必须绑定 Replit 注入的端口
        else [8082, 9000, 9001, 9090]             # 开发：依次尝试备用端口
    )
    for port in candidates:
        try:
            server = HTTPServer(("0.0.0.0", port), _HealthHandler)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            print(f"  [🌐健康检查] HTTP 服务器已启动 → 0.0.0.0:{port}  (Deployment 健康探针就绪)")
            return
        except OSError:
            print(f"  [WARN] 健康检查端口 {port} 被占用，尝试下一个...")
    print("  [WARN] 无可用端口，健康检查服务器跳过（本地开发模式正常）")


# ══════════════════════════════════════════════════════════════
# 巡检模块 A：6 小时 OHLCV 趋势
# ══════════════════════════════════════════════════════════════
def get_6h_trend(exchange: ccxt.binance, symbol: str) -> dict:
    """
    拉取最近 7 根 1h K 线，计算 6 小时价格变化幅度与方向。
    失败时返回 pct_6h=None，调用方用 24h 数据兜底。
    """
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, "1h", limit=7)
        if len(ohlcv) < 2:
            return {"pct_6h": None, "direction": "unknown"}
        price_6h_ago = float(ohlcv[0][4])   # 第1根 K 线收盘价
        price_now    = float(ohlcv[-1][4])  # 最新 K 线收盘价
        if price_6h_ago == 0:
            return {"pct_6h": None, "direction": "unknown"}
        pct = (price_now - price_6h_ago) / price_6h_ago * 100
        direction = "up" if pct > 0.2 else ("down" if pct < -0.2 else "flat")
        return {"pct_6h": round(pct, 2), "direction": direction,
                "price_6h_ago": price_6h_ago, "price_now": price_now}
    except Exception as e:
        print(f"  [WARN] {symbol} 6h OHLCV 失败: {e}")
        return {"pct_6h": None, "direction": "unknown"}


# ══════════════════════════════════════════════════════════════
# V10.0 基础 Helper — OI / 资金费率 / RVOL / 避险系数
# ══════════════════════════════════════════════════════════════
def get_open_interest(symbol: str) -> dict:
    """
    从 Binance Futures 公开 API 获取合约持仓量（OI）。
    返回: {oi: float, oi_change_pct: float, available: bool}
    """
    raw = symbol.replace("/USDT:USDT", "USDT").replace("/", "")
    try:
        r1 = requests.get(
            "https://fapi.binance.com/fapi/v1/openInterest",
            params={"symbol": raw}, proxies=PROXIES, timeout=8,
        )
        if r1.status_code != 200:
            return {"available": False}
        oi_now = float(r1.json().get("openInterest", 0))

        # 取 1h 前 OI（history endpoint）
        r2 = requests.get(
            "https://fapi.binance.com/futures/data/openInterestHist",
            params={"symbol": raw, "period": "1h", "limit": 25},
            proxies=PROXIES, timeout=8,
        )
        oi_change_pct = 0.0
        if r2.status_code == 200:
            hist = r2.json()
            if len(hist) >= 2:
                oi_old = float(hist[0].get("sumOpenInterest", oi_now))
                if oi_old > 0:
                    oi_change_pct = (oi_now - oi_old) / oi_old * 100
        return {"available": True, "oi": oi_now,
                "oi_change_pct": round(oi_change_pct, 2)}
    except Exception as e:
        print(f"  [WARN] OI {symbol}: {e}")
        return {"available": False}


def get_funding_rate(symbol: str) -> dict:
    """
    从 Binance Futures 获取当前资金费率。
    返回: {rate: float (%), available: bool}
    正资金费率→多头支付→多头过热；负→空头过热。
    """
    raw = symbol.replace("/USDT:USDT", "USDT").replace("/", "")
    try:
        r = requests.get(
            "https://fapi.binance.com/fapi/v1/premiumIndex",
            params={"symbol": raw}, proxies=PROXIES, timeout=8,
        )
        if r.status_code != 200:
            return {"available": False}
        rate_raw = float(r.json().get("lastFundingRate", 0))
        return {"available": True, "rate": round(rate_raw * 100, 4)}
    except Exception as e:
        print(f"  [WARN] 资金费率 {symbol}: {e}")
        return {"available": False}


def get_rvol(exchange: ccxt.binance, symbol: str, lookback: int = 20) -> dict:
    """
    计算相对成交量 RVOL（当前成交量 / N 根 K 线均值）。
    RVOL > 2.0 → 显著放量；> 3.0 → 爆量。
    返回: {rvol: float, vol_now: float, vol_avg: float, available: bool}
    """
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, "1h", limit=lookback + 1)
        if len(ohlcv) < 5:
            return {"available": False}
        vols     = [c[5] for c in ohlcv]
        vol_now  = vols[-1]
        vol_avg  = sum(vols[:-1]) / max(len(vols) - 1, 1)
        rvol     = vol_now / vol_avg if vol_avg > 0 else 1.0
        return {"available": True, "rvol": round(rvol, 2),
                "vol_now": vol_now, "vol_avg": vol_avg}
    except Exception as e:
        print(f"  [WARN] RVOL {symbol}: {e}")
        return {"available": False}


def get_risk_aversion_coef(macro_mkt: dict, news_items: list[dict]) -> float:
    """
    计算实时避险情绪系数 [0.0 – 1.0]。
    多个因子叠加：WTI 暴涨 + DXY 上涨 + 地缘危机新闻 → 系数升高。
    """
    coef = 0.0
    wti_pct = abs(macro_mkt.get("wti_pct", 0)) if macro_mkt else 0
    dxy_pct = macro_mkt.get("dxy_pct", 0) if macro_mkt else 0

    if wti_pct > 3.0:   coef += 0.40
    elif wti_pct > 1.5: coef += 0.20

    if dxy_pct > 0.5:   coef += 0.20
    elif dxy_pct > 0.2: coef += 0.10

    geo_hits = sum(
        1 for n in news_items[:10]
        for kw in GEO_CRISIS_KEYWORDS
        if kw in (n.get("title","") + n.get("domain","")).lower()
    )
    coef += min(0.40, geo_hits * 0.08)  # 每条危机新闻 +0.08，上限 0.4

    return min(1.0, round(coef, 2))


# ══════════════════════════════════════════════════════════════
# 巡检模块 B：Binance 合约账户余额
# ══════════════════════════════════════════════════════════════
def get_account_balance() -> dict:
    """
    若 BN_KEY / BN_SECRET 已配置，查询 Binance 合约账户净值。
    未配置时返回 {"available": False}。
    """
    if not (BN_KEY and BN_SECRET):
        return {"available": False}
    try:
        ex = make_exchange(private=True)
        bal = ex.fetch_balance({"type": "future"})
        usdt = bal.get("USDT") or {}
        total    = float(usdt.get("total")  or 0)
        free     = float(usdt.get("free")   or 0)
        unrealiz = total - free
        change   = (total - INITIAL_CAPITAL) / INITIAL_CAPITAL * 100
        return {
            "available"    : True,
            "total"        : total,
            "free"         : free,
            "unrealized"   : unrealiz,
            "change_pct"   : change,
        }
    except Exception as e:
        print(f"  [WARN] 账户余额查询失败: {e}")
        return {"available": False, "error": str(e)}


# ══════════════════════════════════════════════════════════════
# 巡检模块 C：宽松社交扫描（AltRank < 30，Top10）
# ══════════════════════════════════════════════════════════════
def get_patrol_social(gainers_top10: list[dict]) -> list[dict]:
    """
    与 get_social_alpha 类似，但阈值放宽为 AltRank < 30（潜伏区），覆盖涨幅榜 Top10。
    只需 Sentiment > 0 即计入候选，不强制 is_alpha。
    """
    if not LUNAR_KEY:
        print("  [SKIP] LUNAR_KEY 未设置，跳过 LunarCrush 巡检")
        return []

    headers  = {"Authorization": f"Bearer {LUNAR_KEY}"}
    results: list[dict] = []

    for coin_data in gainers_top10:
        symbol = coin_data["symbol"]
        slug   = _LUNAR_SLUG.get(symbol, symbol.lower())
        try:
            resp = requests.get(
                f"https://lunarcrush.com/api4/public/coins/{slug}/v1",
                headers=headers, timeout=12)
            if resp.status_code == 401:
                print("  [401] LunarCrush Key 已过期")
                break
            if resp.status_code == 404:
                continue
            resp.raise_for_status()

            raw  = resp.json().get("data", {})
            rank = int(raw.get("alt_rank")          or 9999)
            dom  = float(raw.get("social_dominance") or 0)
            sent = float(raw.get("sentiment")        or 0)
            gal  = float(raw.get("galaxy_score")     or 0)

            in_ambush = (rank < 30) and (sent > 0)   # 潜伏区条件（放宽至30）
            tag       = "🎯 潜伏区" if in_ambush else ""
            print(f"  {symbol}: AltRank=#{rank}  Sent={sent:.1f}  "
                  f"SocDom={dom:.2f}%  {tag}")

            results.append({
                "symbol"          : symbol,
                "pct"             : coin_data["pct"],
                "price"           : coin_data["price"],
                "volume_usd"      : coin_data.get("volume_usd", 0),
                "alt_rank"        : rank,
                "social_dominance": dom,
                "sentiment"       : sent,
                "galaxy_score"    : gal,
                "in_ambush"       : in_ambush,
            })
        except Exception as e:
            print(f"  [WARN] {symbol} 巡检社交失败: {e}")

    return results


# ══════════════════════════════════════════════════════════════
# 巡检模块 D1：CryptoPanic 新闻情报抓取
# ══════════════════════════════════════════════════════════════
def _parse_rss_items(xml_bytes: bytes, source: str) -> list[dict]:
    """将 RSS XML 解析成统一的新闻 dict 格式。"""
    import xml.etree.ElementTree as ET
    try:
        root  = ET.fromstring(xml_bytes)
        items = root.findall(".//item")
        result = []
        for idx, it in enumerate(items[:8]):
            title = (it.find("title").text or "").strip()       if it.find("title")       is not None else ""
            link  = (it.find("link").text  or "").strip()       if it.find("link")        is not None else ""
            pub   = (it.find("pubDate").text or "").strip()     if it.find("pubDate")     is not None else ""
            if not title:
                continue
            # 尝试提取提币种关键词（简单匹配大写 3-5 字母）
            currencies = re.findall(r"\b(BTC|ETH|SOL|XRP|BNB|USDT|DOGE|ADA|AVAX|MATIC|LINK|DOT)\b",
                                    title.upper())
            result.append({
                "id":           f"{source}_{idx}",
                "title":        title,
                "url":          link,
                "currencies":   list(dict.fromkeys(currencies)),   # 去重保序
                "votes":        0,
                "published_at": pub,
                "is_important": False,
                "source":       source,
            })
        return result
    except Exception as e:
        print(f"  [WARN] RSS 解析失败({source}): {e}")
        return []


def get_news_intel() -> list[dict]:
    """
    双层新闻情报抓取策略（全部走 PROXY_URL，防 IP 污染）：
      层1：CryptoPanic Growth API v2（/api/growth/v2/posts/）
            - filter=important → 重要新闻
            - filter=hot       → 1小时热榜
      层2：CoinDesk + CoinTelegraph RSS（API Key 不可用时兜底）
    返回去重后最多 10 条，important 优先，再按 panic_score 排序。
    """
    items  : dict[str, dict] = {}
    api_ok = False
    BASE   = "https://cryptopanic.com/api/growth/v2/posts/"

    def _parse_v2_post(p: dict, is_imp_filter: bool) -> dict:
        vt        = p.get("votes") or {}
        imp_votes = vt.get("important", 0)
        pos_votes = vt.get("positive",  0)
        panic     = p.get("panic_score", 0)
        is_imp    = is_imp_filter or imp_votes >= 2 or panic >= 30
        return {
            "id":           str(p["id"]),
            "title":        p.get("title", ""),
            "url":          p.get("original_url") or p.get("url", ""),
            "currencies":   [c["code"] for c in p.get("instruments", [])],
            "votes":        imp_votes + pos_votes,
            "panic_score":  panic,
            "published_at": p.get("published_at", ""),
            "is_important": is_imp,
            "source":       "CryptoPanic",
        }

    # ══ 层1：CryptoPanic Growth API v2 ════════════════════════
    if CRYPTOPANIC_KEY:
        now_utc = datetime.now(timezone.utc)

        # ① filter=important（无时间限制，权威重要新闻）
        try:
            r = requests.get(BASE, params={
                "auth_token": CRYPTOPANIC_KEY,
                "public":     "true",
                "kind":       "news",
                "filter":     "important",
            }, proxies=PROXIES, timeout=15)
            if r.status_code == 200:
                for p in r.json().get("results", [])[:10]:
                    d = _parse_v2_post(p, True)
                    items[d["id"]] = d
                print(f"  [新闻] CryptoPanic v2 important  {len(items)} 条")
                api_ok = True
            else:
                print(f"  [WARN] CryptoPanic v2 important 返回 {r.status_code}")
        except Exception as e:
            print(f"  [WARN] CryptoPanic v2 important 失败: {e}")

        # ② filter=hot（1 小时内热榜 Top5）
        try:
            r = requests.get(BASE, params={
                "auth_token": CRYPTOPANIC_KEY,
                "public":     "true",
                "kind":       "news",
                "filter":     "hot",
            }, proxies=PROXIES, timeout=15)
            if r.status_code == 200:
                added = 0
                for p in r.json().get("results", []):
                    try:
                        pub   = datetime.fromisoformat(
                                    p["published_at"].replace("Z", "+00:00"))
                        age_h = (now_utc - pub).total_seconds() / 3600
                    except Exception:
                        age_h = 0
                    if age_h > 1:
                        continue
                    d = _parse_v2_post(p, False)
                    if d["id"] not in items:
                        items[d["id"]] = d
                        added += 1
                    if added >= 5:
                        break
                print(f"  [新闻] CryptoPanic v2 hot(1h)  +{added} 条")
                api_ok = True
            else:
                print(f"  [WARN] CryptoPanic v2 hot 返回 {r.status_code}")
        except Exception as e:
            print(f"  [WARN] CryptoPanic v2 hot 失败: {e}")

    # ══ 层2：行业权威 RSS 兜底 ════════════════════════════════
    if not api_ok or len(items) < 5:
        rss_sources = [
            ("CoinDesk",      "https://www.coindesk.com/arc/outboundfeeds/rss/"),
            ("CoinTelegraph", "https://cointelegraph.com/rss"),
        ]
        for name, url in rss_sources:
            if len(items) >= 10:
                break
            try:
                r = requests.get(url, proxies=PROXIES, timeout=15,
                                 headers={"User-Agent": "Mozilla/5.0"})
                if r.status_code == 200:
                    parsed = _parse_rss_items(r.content, name)
                    before = len(items)
                    for n in parsed:
                        if n["id"] not in items:
                            items[n["id"]] = n
                    print(f"  [新闻] {name} RSS  +{len(items)-before} 条")
                else:
                    print(f"  [WARN] {name} RSS 返回 {r.status_code}")
            except Exception as e:
                print(f"  [WARN] {name} RSS 失败: {e}")

    # 排序：重要 > panic_score > votes
    result = sorted(
        items.values(),
        key=lambda x: (x["is_important"], x.get("panic_score", 0), x["votes"]),
        reverse=True,
    )[:10]
    imp_cnt = sum(1 for n in result if n["is_important"])
    print(f"  [新闻] 共获取 {len(result)} 条情报（重要标记:{imp_cnt}）")
    return result


# ══════════════════════════════════════════════════════════════
# 巡检模块 D2：Gemini 新闻深度解读
# ══════════════════════════════════════════════════════════════
def gemini_news_analysis(news_items: list[dict]) -> tuple[int, str]:
    """
    对突发新闻进行 Gemini 深度解读。
    返回 (impact_score 0-100, analysis_text)
    impact_score ≥ NEWS_CRITICAL(85) 时调用方应触发特快通知。
    """
    if not news_items or not GEMINI_KEY:
        return 0, ""

    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_KEY)
        model = genai.GenerativeModel("gemini-2.5-flash-lite")

        news_ctx = "\n".join(
            f"  [{i+1}] {'⚠️重要' if n['is_important'] else '🔥热榜'}  "
            f"{n['title']}  "
            f"（标的：{', '.join(n['currencies'][:3]) if n['currencies'] else '宏观'}  "
            f"热度票数：{n['votes']}）"
            for i, n in enumerate(news_items[:8])
        )

        prompt = (
            "你是加密市场顶级新闻分析师，专注于判断新闻对价格的即时冲击力。\n\n"
            f"【当前突发新闻列表】\n{news_ctx}\n\n"
            "请对以上新闻进行综合分析，严格按以下格式输出（中文，不加多余说明）：\n\n"
            "【事件本质】：用一句话说清当前最重要的事件是什么\n"
            "【市场冲击】：是对大盘(BTC/ETH/SOL 类1)还是热点山寨(类4)的冲击？"
            "方向是利多还是利空？\n"
            "【操作建议】：当前是「利好出尽，谨慎追涨」还是「情绪低点，黄金坑买入」？\n"
            "【影响评分】：XX\n\n"
            "注：影响评分 0-100，100=极端重大，85+=需立即关注，70-84=值得留意，<70=常规信息。\n"
            "最后一行必须严格为「【影响评分】：XX」格式，XX 为纯数字。"
        )

        resp  = model.generate_content(prompt)
        try:   # V10.1 API 成本追踪
            _aut.record_gemini_call(
                resp.usage_metadata.prompt_token_count,
                resp.usage_metadata.candidates_token_count,
                "news_analysis",
            )
        except Exception:
            _aut.record_gemini_call(len(prompt)//4, len(resp.text)//4, "news_analysis")
        text  = resp.text.strip()

        # 从最后若干行提取数字评分
        score = 0
        for line in reversed(text.splitlines()):
            line = line.strip()
            if "影响评分" in line:
                m = re.search(r"(\d+)", line)
                if m:
                    score = min(100, int(m.group(1)))
                break

        print(f"  [Gemini] 新闻解读完成，影响评分：{score}/100")
        return score, text

    except Exception as e:
        print(f"  [WARN] Gemini 新闻解读失败: {e}")
        return 0, ""


# ══════════════════════════════════════════════════════════════
# V5.0 影子战绩系统（Paper-Trade Database）
# ══════════════════════════════════════════════════════════════
def _load_shadow_trades() -> list:
    """从 shadow_trades.json 加载所有虚拟订单，文件不存在时返回空列表。"""
    try:
        if os.path.exists(SHADOW_FILE):
            with open(SHADOW_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return []


def _save_shadow_trades(trades: list) -> None:
    """持久化写入 shadow_trades.json。"""
    try:
        with open(SHADOW_FILE, "w", encoding="utf-8") as f:
            json.dump(trades, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"  [WARN] 影子战绩写入失败: {e}")


def record_shadow_trade(
    symbol      : str,
    entry_price : float,
    tp1         : float,
    tp2         : float,
    sl          : float,
    score       : int,
    reason      : str = "",
    factors     : list[str] | None = None,   # V6.0 因子组合记录
    track       : str = "",                   # V6.0 研究赛道标识
) -> None:
    """
    记录一条虚拟订单进影子战绩库。
    只要 Gemini 综合评分 ≥ SNIPER_PUSH_SCORE(75) 就调用此函数。
    V6.0 新增：factors（因子组合）+ track（赛道）用于动态学习加权。
    """
    trades = _load_shadow_trades()
    trade  = {
        "id"          : str(uuid.uuid4())[:8],
        "symbol"      : symbol,
        "entry_price" : entry_price,
        "tp1"         : tp1,
        "tp2"         : tp2,
        "sl"          : sl,
        "score"       : score,
        "reason"      : reason[:80] if reason else "",
        "opened_at"   : datetime.now(timezone.utc).isoformat(),
        "status"      : "open",      # open / tp1 / tp2 / sl / timeout
        "pnl_pct"     : None,
        "closed_at"   : None,
        "factors"     : factors or [],   # V6.0
        "track"       : track or "",     # V6.0
    }
    trades.append(trade)
    _save_shadow_trades(trades)
    print(f"  [影子] 记录虚拟订单 {symbol}  入场={entry_price}  TP1={tp1}  SL={sl}  评分={score}")


def check_shadow_trades(exchange: ccxt.binance) -> int:
    """
    每小时结算一次所有 open 状态的虚拟订单。
    检查当前价格是否触及 TP1 / TP2 / SL，或超过 SHADOW_TIMEOUT_H 小时。
    返回本次结算的条数。
    """
    trades  = _load_shadow_trades()
    changed = 0
    now_utc = datetime.now(timezone.utc)

    for t in trades:
        if t["status"] != "open":
            continue

        sym = t["symbol"]
        # 超时检查
        try:
            opened = datetime.fromisoformat(t["opened_at"])
            age_h  = (now_utc - opened).total_seconds() / 3600
        except Exception:
            age_h  = 0

        if age_h > SHADOW_TIMEOUT_H:
            t["status"]    = "timeout"
            t["pnl_pct"]   = 0.0
            t["closed_at"] = now_utc.isoformat()
            changed += 1
            print(f"  [影子] {sym} 超时({SHADOW_TIMEOUT_H}h)，标记 timeout")
            continue

        # 获取当前价格
        try:
            tk    = exchange.fetch_ticker(sym)
            price = tk.get("last") or 0.0
        except Exception:
            continue   # 拿不到价格跳过

        if price <= 0:
            continue

        entry = t["entry_price"]
        tp1   = t["tp1"]
        tp2   = t["tp2"]
        sl    = t["sl"]

        # ── V10.1 止损锁定：浮盈 ≥ 50% 时自动将 SL 移至成本+1% ─
        cur_pnl_pct = (price - entry) / entry * 100
        locked_sl   = round(entry * (1 + SL_LOCK_COST_PLUS / 100), 8)
        if cur_pnl_pct >= SL_LOCK_PROFIT_PCT and sl < locked_sl:
            t["sl"] = locked_sl
            sl      = locked_sl
            changed += 1
            print(f"  [V10.1-SL锁] {sym} 浮盈{cur_pnl_pct:.1f}% ≥ {SL_LOCK_PROFIT_PCT:.0f}%"
                  f"  → SL 自动锁定至成本+{SL_LOCK_COST_PLUS:.0f}%: {locked_sl:.6f}")

        if price >= tp2:
            pnl = (tp2 - entry) / entry * 100
            t["status"]    = "tp2"
            t["pnl_pct"]   = round(pnl, 2)
            t["closed_at"] = now_utc.isoformat()
            changed += 1
            print(f"  [影子] {sym} 命中 TP2  +{pnl:.2f}%")
        elif price >= tp1:
            pnl = (tp1 - entry) / entry * 100
            t["status"]    = "tp1"
            t["pnl_pct"]   = round(pnl, 2)
            t["closed_at"] = now_utc.isoformat()
            changed += 1
            print(f"  [影子] {sym} 命中 TP1  +{pnl:.2f}%")
        elif price <= sl:
            pnl = (sl - entry) / entry * 100
            t["status"]    = "sl"
            t["pnl_pct"]   = round(pnl, 2)
            t["closed_at"] = now_utc.isoformat()
            changed += 1
            print(f"  [影子] {sym} 触发止损  {pnl:.2f}%")

    if changed:
        _save_shadow_trades(trades)
    return changed


def get_shadow_stats(hours: int = 24) -> dict:
    """
    统计过去 N 小时内已结算的虚拟订单的胜率和平均盈亏。
    返回 dict: {total, wins, losses, timeouts, win_rate, avg_pnl, open_count}
    """
    trades  = _load_shadow_trades()
    now_utc = datetime.now(timezone.utc)
    cutoff  = now_utc.timestamp() - hours * 3600

    closed  = []
    open_n  = 0
    for t in trades:
        if t["status"] == "open":
            open_n += 1
            continue
        try:
            closed_ts = datetime.fromisoformat(t["closed_at"]).timestamp()
            if closed_ts >= cutoff:
                closed.append(t)
        except Exception:
            pass

    total    = len(closed)
    wins     = sum(1 for t in closed if t["status"] in ("tp1", "tp2"))
    losses   = sum(1 for t in closed if t["status"] == "sl")
    timeouts = sum(1 for t in closed if t["status"] == "timeout")
    win_rate = wins / total * 100 if total > 0 else 0
    pnls     = [t["pnl_pct"] for t in closed if t["pnl_pct"] is not None]
    avg_pnl  = sum(pnls) / len(pnls) if pnls else 0.0

    return {
        "total"    : total,
        "wins"     : wins,
        "losses"   : losses,
        "timeouts" : timeouts,
        "win_rate" : round(win_rate, 1),
        "avg_pnl"  : round(avg_pnl, 2),
        "open_count": open_n,
    }


# ══════════════════════════════════════════════════════════════
# V6.0 动态因子学习（72h 历史胜率 → 自动加权）
# ══════════════════════════════════════════════════════════════
def get_factor_weights_72h() -> dict[str, float]:
    """
    扫描过去 72h 已结算影子交易，统计每个因子的真实胜率，
    返回 factor_name → weight 字典（默认 1.0，胜率高的提升到 1.5，胜率低的降至 0.6）。
    """
    trades  = _load_shadow_trades()
    now_utc = datetime.now(timezone.utc)
    cutoff  = now_utc.timestamp() - 72 * 3600

    factor_win  : dict[str, int] = {}
    factor_total: dict[str, int] = {}

    for t in trades:
        if t["status"] == "open":
            continue
        try:
            closed_ts = datetime.fromisoformat(t["closed_at"]).timestamp()
        except Exception:
            continue
        if closed_ts < cutoff:
            continue

        is_win = t["status"] in ("tp1", "tp2")
        for f in t.get("factors", []):
            factor_total[f] = factor_total.get(f, 0) + 1
            if is_win:
                factor_win[f] = factor_win.get(f, 0) + 1

    weights: dict[str, float] = {}
    for f, total in factor_total.items():
        if total < 2:
            weights[f] = 1.0
            continue
        wr = factor_win.get(f, 0) / total
        if wr >= 0.75:
            weights[f] = 1.5    # 高胜率因子 → 加权
        elif wr >= 0.50:
            weights[f] = 1.0    # 中等因子 → 保持
        else:
            weights[f] = 0.6    # 低胜率因子 → 降权

    return weights


def _factor_score(factors_met: list[str], factors_all: list[str],
                  weights: dict[str, float]) -> tuple[int, int, float]:
    """
    根据动态权重计算加权胜率因子分数。
    返回 (factors_met_count, factors_total, weighted_score_0_to_100)
    """
    total_w = sum(weights.get(f, 1.0) for f in factors_all)
    met_w   = sum(weights.get(f, 1.0) for f in factors_met)
    score   = (met_w / total_w * 100) if total_w > 0 else 0.0
    return len(factors_met), len(factors_all), round(score, 1)


# ══════════════════════════════════════════════════════════════
# V6.0 五轨研究路径 (Multi-Track Research)
# ══════════════════════════════════════════════════════════════
def study_mainstream(
    class1     : list[dict],
    trends_6h  : dict,
    macro_mkt  : dict,
    weights    : dict[str, float],
    mtf_data   : dict | None = None,   # V7.0 MTF 三维周期数据
    oi_data    : dict | None = None,   # V10.0 合约持仓量 OI
    fund_data  : dict | None = None,   # V10.0 资金费率
    regime     : dict | None = None,   # V10.0 市场机制
    ema_data   : dict | None = None,   # V10.1 日线 EMA 三线排列
    fgi        : dict | None = None,   # V10.1 F&G 情绪指数
) -> dict:
    """
    V10.0 主流币赛道分析 (BTC / ETH / SOL)。
    核心指标：OI 异动 + 资金费率 + ETF 代理流向 + BTC 动量 + DXY
    5 个核心因子 → 逻辑脱钩，不依赖山寨/美股比较。
    """
    FACTORS = ["oi_surge", "funding_bullish", "btc_momentum",
               "etf_proxy_inflow", "dxy_weakening"]

    btc = next((x for x in class1 if x["symbol"] == "BTC"), {})
    eth = next((x for x in class1 if x["symbol"] == "ETH"), {})
    sol = next((x for x in class1 if x["symbol"] == "SOL"), {})
    btc_pct = btc.get("pct", 0)
    eth_pct = eth.get("pct", 0)
    sol_pct = sol.get("pct", 0)
    btc_6h  = trends_6h.get("BTC", {}).get("pct_6h") or 0
    dxy_pct = macro_mkt.get("dxy_pct", 0) if macro_mkt else 0

    # V10.0 OI 持仓量异动（24h OI 增长 > +3% = 资金流入信号）
    oi_chg  = oi_data.get("oi_change_pct", 0) if oi_data and oi_data.get("available") else 0
    # V10.0 资金费率（0% ~ +0.05% 为健康多头；>0.1% 过热；负值 = 空头主导）
    fund_rt = fund_data.get("rate", 0) if fund_data and fund_data.get("available") else 0
    # ETF 代理流向：BTC 24h 涨幅 + 成交量倍率（BTC 独立上涨暗示机构资金流入）
    btc_vol_surge = btc.get("volume_usd", 0) > 5_000_000_000  # $5B+日成交为机构级

    met = []
    if oi_chg > 3.0:                          met.append("oi_surge")
    if -0.01 <= fund_rt <= 0.05:              met.append("funding_bullish")   # 不过热也不熊
    if btc_6h > 0.3:                          met.append("btc_momentum")
    if btc_pct > 1.0 and btc_vol_surge:       met.append("etf_proxy_inflow")
    if dxy_pct < -DXY_SURGE_THRES:            met.append("dxy_weakening")

    cnt, total, base_score = _factor_score(met, FACTORS, weights)

    # V10.0 战争模式：能源/黄金权重提升时，主流抵抗力保持
    regime_note = ""
    if regime:
        if regime.get("regime") == "war":
            regime_note = " [⚔️战争模式]"
        elif regime.get("regime") == "hunt":
            regime_note = " [🎯妖币模式]"

    # V7.0 MTF 周期审计（战争/妖币模式不免罚主流）
    mtf_note = ""
    mtf_penalty_applied = 0
    if mtf_data:
        aligned = mtf_data.get("aligned", 3)
        if aligned < 3:
            mtf_penalty_applied = MTF_PENALTY * (3 - aligned) // 2
            base_score = max(0, base_score - mtf_penalty_applied)
            mtf_note = (f" [MTF {aligned}/3 -{mtf_penalty_applied}]"
                        f" 15m={'✓' if mtf_data.get('tf_15m') else '✗'} "
                        f"1h={'✓' if mtf_data.get('tf_1h') else '✗'} "
                        f"4h={'✓' if mtf_data.get('tf_4h') else '✗'}")
        else:
            mtf_note = " [MTF 3/3✓]"

    score = base_score

    # ── V10.1 F&G 情绪熔断：超跌奖励 +15 ────────────────────
    fgi_note = ""
    if fgi and fgi.get("available"):
        fgi_val = fgi["value"]
        if fgi_val < FGI_OVERSOLD_THRES:
            score    = min(100, score + 15)
            fgi_note = f" [😱FGI={fgi_val}超跌+15]"
        elif fgi_val > FGI_OVERBOUGHT_THRES:
            fgi_note = f" [🤑FGI={fgi_val}过热⚠️]"

    # ── V10.1 EMA 三线排列门控：未对齐时评分封顶 89 ─────────
    ema_note = ""
    if ema_data and ema_data.get("available"):
        if not ema_data.get("bull_aligned"):
            score    = min(score, EMA_BULL_SCORE_CAP)
            ema_note = f" [EMA❌封顶{EMA_BULL_SCORE_CAP}]"
        else:
            ema_note = " [EMA✅三线多头]"

    grade = "A" if cnt >= CONFLUENCE_GATE and score >= V6_WIN_RATE_GATE else (
            "B" if cnt >= 2 else "C")

    signal_sym = "BTC/USDT:USDT" if btc_pct >= eth_pct else "ETH/USDT:USDT"
    oi_str   = f"  OI {oi_chg:+.1f}%" if oi_data and oi_data.get("available") else ""
    fund_str = f"  资金费{fund_rt:+.3f}%" if fund_data and fund_data.get("available") else ""
    return {
        "track"        : "mainstream",
        "label"        : "主流 BTC/ETH/SOL",
        "score"        : score,
        "factors_met"  : met,
        "factors_total": total,
        "grade"        : grade,
        "signal"       : signal_sym,
        "is_confluent" : grade == "A",
        "mtf_note"     : mtf_note,
        "summary"      : (f"BTC {btc_pct:+.2f}%  ETH {eth_pct:+.2f}%  SOL {sol_pct:+.2f}%"
                          f"{oi_str}{fund_str}{mtf_note}{regime_note}{fgi_note}{ema_note}"),
    }


def study_alts(
    patrol_social: list[dict],
    news_items   : list[dict],
    gainers      : list[dict],
    weights      : dict[str, float],
    mtf_data     : dict | None = None,   # V7.0 MTF 三维周期数据
    rvol_data    : dict | None = None,   # V10.0 相对成交量 RVOL
    whale_hits   : list[dict] | None = None,  # V10.0 巨鲸扫货数据
    regime       : dict | None = None,   # V10.0 市场机制
) -> dict:
    """
    V10.0 山寨币赛道分析 — 彻底脱钩 BTC/美股。
    核心指标：RVOL(相对成交量) + 社交脉搏 + 盘口大单 + AltRank精英 + 动量突破
    独立逻辑：只要山寨自身爆发，必须给出 A 级信号。
    """
    FACTORS = ["rvol_surge", "social_pulse", "large_order_flow",
               "altrank_elite", "momentum_breakout"]

    best_alt   = next((c for c in patrol_social if c.get("in_ambush")), None)
    top_gainer = gainers[0] if gainers else {}

    # RVOL 爆量：当前成交量 > 均值 2.0 倍
    rvol_val = rvol_data.get("rvol", 1.0) if rvol_data and rvol_data.get("available") else 1.0
    # 社交脉搏：社交主导度 > 1.5% 或情绪 > 68
    social_dom  = best_alt.get("social_dominance", 0) if best_alt else 0
    sentiment   = best_alt.get("sentiment", 0) if best_alt else 0
    # 盘口大单：巨鲸在该币有买入动作
    alt_sym_raw = (_ref_raw := (best_alt.get("ccxt_symbol") if best_alt else (
                   top_gainer.get("ccxt_symbol") if top_gainer else "")))
    whale_buy_hit = any(
        wh.get("side") == "BUY" and wh.get("symbol") == alt_sym_raw
        for wh in (whale_hits or [])
    )
    # AltRank 精英：AltRank < 20（顶级社交动量）
    alt_rank = best_alt.get("alt_rank", 9999) if best_alt else 9999
    # 动量突破：24h 涨幅 > 8%（强势突破）
    top_pct = top_gainer.get("pct", 0) if top_gainer else 0

    met = []
    if rvol_val >= 2.0:                                      met.append("rvol_surge")
    if social_dom > 1.5 or sentiment > 68:                   met.append("social_pulse")
    if whale_buy_hit or top_gainer.get("volume_usd", 0) > CLASS4_VOL_MIN * 3:
                                                             met.append("large_order_flow")
    if alt_rank < 20:                                        met.append("altrank_elite")
    if top_pct > 8.0:                                        met.append("momentum_breakout")

    cnt, total, base_score = _factor_score(met, FACTORS, weights)

    # V10.0 妖币猎杀模式：放宽 4h MTF 要求（只需 15m+1h 共振）
    mtf_note = ""
    relax_mtf = regime.get("relax_mtf", False) if regime else False
    if mtf_data:
        aligned = mtf_data.get("aligned", 3)
        # 妖币模式：只要 15m+1h 对齐（≥2）就不惩罚
        effective_gate = 2 if relax_mtf else 3
        if aligned < effective_gate:
            penalty = MTF_PENALTY * (effective_gate - aligned) // 2
            base_score = max(0, base_score - penalty)
            mode_tag = "[猎杀模式2/3✓]" if relax_mtf else f"[MTF {aligned}/3 -{penalty}]"
            mtf_note = (f" {mode_tag}"
                        f" 15m={'✓' if mtf_data.get('tf_15m') else '✗'} "
                        f"1h={'✓' if mtf_data.get('tf_1h') else '✗'} "
                        f"4h={'✓' if mtf_data.get('tf_4h') else '✗'}")
        else:
            mtf_note = " [MTF✓]"

    # V10.0 妖币猎杀模式：alt_suppress 倍率
    if regime and regime.get("regime") == "hunt":
        base_score = min(100, base_score * regime.get("alt_suppress", 1.0))
    elif regime and regime.get("regime") == "war":
        base_score = max(0, base_score * regime.get("alt_suppress", 1.0))

    score = round(base_score, 1)
    grade = "A" if cnt >= CONFLUENCE_GATE and score >= V6_WIN_RATE_GATE else (
            "B" if cnt >= 2 else "C")

    _ref = best_alt if best_alt else (top_gainer if top_gainer else {})
    best_sym = _ref.get("ccxt_symbol", "")
    best_pct = _ref.get("pct", 0)
    rvol_str = f"  RVOL×{rvol_val:.1f}" if rvol_data and rvol_data.get("available") else ""
    return {
        "track"        : "alts",
        "label"        : "山寨 独立逻辑",
        "score"        : score,
        "factors_met"  : met,
        "factors_total": total,
        "grade"        : grade,
        "signal"       : best_sym,
        "is_confluent" : grade == "A",
        "mtf_note"     : mtf_note,
        "summary"      : ((f"{best_alt['symbol']} AltRank#{alt_rank} "
                           f"{best_pct:+.2f}%") if best_alt else
                          (f"{top_gainer.get('symbol','?')} {top_pct:+.2f}%"
                           if top_gainer else "无山寨爆发信号")
                          ) + rvol_str + mtf_note,
    }


def study_oil(
    macro_mkt   : dict,
    news_items  : list[dict],
    weights     : dict[str, float],
    risk_coef   : float = 0.0,   # V10.0 避险系数 [0-1]
    regime      : dict | None = None,
) -> dict:
    """
    V10.0 原油能源赛道分析 — 地缘危机 + 避险情绪主导。
    核心指标：地缘危机关键词 + 避险系数 + WTI 暴涨 + 能源分歧（与加密反向）
    战争/避险模式下权重自动 ×2.0。
    """
    FACTORS = ["geo_crisis_hit", "risk_aversion_high", "wti_spike", "energy_diverge"]

    wti_pct = macro_mkt.get("wti_pct", 0) if macro_mkt else 0
    dxy_pct = macro_mkt.get("dxy_pct", 0) if macro_mkt else 0
    wti_ok  = macro_mkt.get("wti_ok", False) if macro_mkt else False
    wti_p   = macro_mkt.get("wti_price", 0) if macro_mkt else 0

    # 地缘危机新闻命中（超集关键词）
    geo_crisis_hit = any(
        kw in (n.get("title","") + n.get("domain","")).lower()
        for n in news_items[:12]
        for kw in GEO_CRISIS_KEYWORDS
    )
    # 能源分歧：WTI 上涨而 BTC/DXY 疲软（真正的避险资金流入能源）
    energy_diverge = wti_pct > 2.0 and dxy_pct > 0

    met = []
    if geo_crisis_hit:                           met.append("geo_crisis_hit")
    if risk_coef >= 0.4:                         met.append("risk_aversion_high")
    if wti_ok and abs(wti_pct) >= REGIME_WAR_WTI_THRES: met.append("wti_spike")
    if energy_diverge:                           met.append("energy_diverge")

    cnt, total, base_score = _factor_score(met, FACTORS, weights)

    # V10.0 战争模式：能源赛道权重加乘
    regime_boost = 1.0
    regime_note  = ""
    if regime:
        regime_boost = regime.get("oil_boost", 1.0)
        if regime_boost > 1.0:
            regime_note = f" [⚔️战争+{regime_boost:.0f}x]"
    base_score = min(100, base_score * regime_boost)

    score = round(base_score, 1)
    grade = "A" if cnt >= CONFLUENCE_GATE and score >= V6_WIN_RATE_GATE else (
            "B" if cnt >= 2 else "C")

    return {
        "track"        : "oil",
        "label"        : "原油 WTI/能源",
        "score"        : score,
        "factors_met"  : met,
        "factors_total": total,
        "grade"        : grade,
        "signal"       : "WTI/USD (参考)",
        "is_confluent" : grade == "A",
        "summary"      : (f"WTI ${wti_p:.2f}  {wti_pct:+.2f}%  避险={risk_coef:.2f}"
                          f"  DXY {dxy_pct:+.2f}%{regime_note}"),
    }


def study_stocks(
    class2      : list[dict],
    macro_state : dict,
    weights     : dict[str, float],
) -> dict:
    """
    美股赛道分析（QQQ/SNDK + 宏观共振）。
    4 个核心因子，满足 ≥3 + 加权分 ≥90 → A 级。
    """
    FACTORS = ["stock_positive", "multi_stock_up", "no_crash", "macro_resonance"]

    avail  = [x for x in class2 if x.get("available") and x["price"] > 0]
    s_avg  = macro_state.get("stock_avg_pct", 0)
    s_min  = macro_state.get("stock_min_pct", 0)
    is_res = macro_state.get("is_resonance", False)

    met = []
    if s_avg > 0.3:                             met.append("stock_positive")
    if len([x for x in avail if x["pct"] > 0]) >= 2: met.append("multi_stock_up")
    if s_min > STOCK_CRASH_THR:                 met.append("no_crash")
    if is_res:                                  met.append("macro_resonance")

    cnt, total, score = _factor_score(met, FACTORS, weights)
    grade = "A" if cnt >= CONFLUENCE_GATE and score >= V6_WIN_RATE_GATE else (
            "B" if cnt >= 2 else "C")

    best_stock = max(avail, key=lambda x: x["pct"]) if avail else {}
    return {
        "track"        : "stocks",
        "label"        : "美股 QQQ/SNDK",
        "score"        : score,
        "factors_met"  : met,
        "factors_total": total,
        "grade"        : grade,
        "signal"       : best_stock.get("ccxt_symbol", ""),
        "is_confluent" : grade == "A",
        "summary"      : f"股指均值 {s_avg:+.2f}%  最弱 {s_min:+.2f}%  共振={'✓' if is_res else '✗'}",
    }


def study_gold(
    class3      : dict,
    macro_state : dict,
    macro_mkt   : dict,
    weights     : dict[str, float],
    news_items  : list[dict] | None = None,   # V10.0 地缘新闻
    risk_coef   : float = 0.0,                # V10.0 避险系数
    regime      : dict | None = None,         # V10.0 市场机制
) -> dict:
    """
    V10.0 黄金赛道分析 — 地缘避险主导。
    核心指标：地缘安全港 + 避险系数 + 黄金突破 + 美元逃离
    战争/避险模式下权重自动 ×1.8。
    """
    FACTORS = ["geo_safe_haven", "risk_aversion_high", "gold_breakout", "dxy_dollar_flee"]

    gold_pct   = class3.get("pct", 0)
    gold_vol   = class3.get("volume_usd", 0)
    gold_avail = class3.get("available", False)
    dxy_pct    = macro_mkt.get("dxy_pct", 0) if macro_mkt else 0
    gold_sym   = class3.get("symbol", "XAUT")
    gold_price = class3.get("price", 0)

    # 地缘安全港关键词（含安全港相关词）
    safe_kws = GEO_CRISIS_KEYWORDS + ["gold","safe haven","hedge","refuge","inflation"]
    geo_safe_hit = any(
        kw in (n.get("title","") + n.get("domain","")).lower()
        for n in (news_items or [])[:12]
        for kw in safe_kws
    )
    # 黄金突破：涨幅 > GOLD_UP_THRES 且有足够流动性
    gold_breakout = gold_pct > GOLD_UP_THRES and gold_avail and gold_vol > 5_000_000
    # 美元逃离：DXY 明显下跌（机构减持美元换黄金）
    dollar_flee   = dxy_pct < -DXY_SURGE_THRES

    met = []
    if geo_safe_hit:      met.append("geo_safe_haven")
    if risk_coef >= 0.3:  met.append("risk_aversion_high")
    if gold_breakout:     met.append("gold_breakout")
    if dollar_flee:       met.append("dxy_dollar_flee")

    cnt, total, base_score = _factor_score(met, FACTORS, weights)

    # V10.0 战争模式：黄金赛道权重加乘
    regime_boost = 1.0
    regime_note  = ""
    if regime:
        regime_boost = regime.get("gold_boost", 1.0)
        if regime_boost > 1.0:
            regime_note = f" [⚔️避险+{regime_boost:.1f}x]"
    base_score = min(100, base_score * regime_boost)

    score = round(base_score, 1)
    grade = "A" if cnt >= CONFLUENCE_GATE and score >= V6_WIN_RATE_GATE else (
            "B" if cnt >= 2 else "C")

    return {
        "track"        : "gold",
        "label"        : f"黄金 {gold_sym}",
        "score"        : score,
        "factors_met"  : met,
        "factors_total": total,
        "grade"        : grade,
        "signal"       : class3.get("ccxt_symbol", "XAUT/USDT:USDT"),
        "is_confluent" : grade == "A",
        "summary"      : (f"{gold_sym} ${gold_price:,.0f}  {gold_pct:+.2f}%  "
                          f"避险={risk_coef:.2f}  DXY {dxy_pct:+.2f}%{regime_note}"),
    }


# ══════════════════════════════════════════════════════════════
# V6.0 高共振过滤器（90% 胜率硬关卡）
# ══════════════════════════════════════════════════════════════
def high_confluence_filter(tracks: list[dict]) -> list[dict]:
    """
    从五轨研究结果中筛选 A 级信号：
    必须同时满足：
      ① 因子共振数 ≥ CONFLUENCE_GATE (3)
      ② 加权胜率分 ≥ V6_WIN_RATE_GATE (90)
    单一维度波动（如只有涨幅）直接判定为噪音。
    """
    return [t for t in tracks if t["is_confluent"]]


def build_confluence_summary(tracks: list[dict]) -> str:
    """
    构建五轨胜率仪表盘文案（用于实战简报）。
    """
    grade_icon = {"A": "🔴 A级", "B": "🟡 B级", "C": "⚫ C级"}
    lines = []
    for t in tracks:
        bar_n = int(t["score"] / 20)
        bar   = "█" * bar_n + "░" * (5 - bar_n)
        gi    = grade_icon.get(t["grade"], "⚫")
        lines.append(
            f"  {gi} <b>{t['label']}</b>  [{bar}] <code>{t['score']:.0f}%</code>  "
            f"因子 {t['factors_met']}/{t['factors_total']}\n"
            f"    <i>{t['summary']}</i>\n"
        )
    return "".join(lines)


# ══════════════════════════════════════════════════════════════
# V7.0 ① 动态仓位引擎 VAS (Variable Allocation System)
# ══════════════════════════════════════════════════════════════
def position_sizer(confluence_score: float, shadow_stats: dict) -> dict:
    """
    凯利公式 + 共振评分双维度动态仓位分配。
    confluence_score: 0-100 加权胜率分
    返回: {pct, usdt_amount, kelly_fraction, label}
    """
    # 历史胜率（取影子战绩，不足时用保守底线）
    total = shadow_stats.get("total", 0)
    wr    = (shadow_stats.get("win_rate", 50) / 100) if total >= 5 else KELLY_WIN_FLOOR
    wr    = max(KELLY_WIN_FLOOR, wr)  # 底线保护

    avg_pnl = shadow_stats.get("avg_pnl", 2.0)
    # 胜负盈亏比估计（简化：赢时2.5%，亏时1.5%）
    win_pnl  = max(1.5, avg_pnl) if avg_pnl > 0 else 2.5
    loss_pnl = 1.5   # 典型止损幅度
    b = win_pnl / loss_pnl  # 盈亏比

    # 凯利分数: f* = p - (1-p)/b，半凯利（保守）
    kelly_full = wr - (1 - wr) / b
    kelly_half = max(0, kelly_full * 0.5)  # 半凯利保守系数

    # 共振评分映射：90→5%，95→12.5%，100→20%
    score_pct = VAS_MIN_PCT + (confluence_score - V6_WIN_RATE_GATE) / (
                100 - V6_WIN_RATE_GATE) * (VAS_MAX_PCT - VAS_MIN_PCT)
    score_pct = max(VAS_MIN_PCT, min(VAS_MAX_PCT, score_pct))

    # 综合：以共振评分为主，凯利调节（±30%）
    kelly_adj   = max(0.7, min(1.3, 0.7 + kelly_half))
    final_pct   = score_pct * kelly_adj
    final_pct   = max(VAS_MIN_PCT, min(VAS_MAX_PCT, final_pct))
    usdt_amount = INITIAL_CAPITAL * final_pct

    if final_pct >= 0.15:
        label = f"积极布局 {final_pct*100:.1f}%"
    elif final_pct >= 0.10:
        label = f"标准仓位 {final_pct*100:.1f}%"
    else:
        label = f"谨慎轻仓 {final_pct*100:.1f}%"

    return {
        "pct"           : round(final_pct, 4),
        "usdt_amount"   : round(usdt_amount, 1),
        "kelly_fraction": round(kelly_half, 4),
        "score_pct"     : round(score_pct, 4),
        "label"         : label,
    }


# ══════════════════════════════════════════════════════════════
# V7.0 ② 三维周期审计 MTF (Multi-TimeFrame Alignment)
# ══════════════════════════════════════════════════════════════
def get_mtf_alignment(exchange: ccxt.binance, symbol: str) -> dict:
    """
    检查 [15m, 1h, 4h] 三个周期趋势是否共同向上。
    返回: {tf_15m: bool, tf_1h: bool, tf_4h: bool, aligned: int, is_full: bool}
    """
    result = {"tf_15m": False, "tf_1h": False, "tf_4h": False,
              "aligned": 0, "is_full": False}
    try:
        for tf_key, tf_str, limit in [
            ("tf_15m", "15m", 8),
            ("tf_1h",  "1h",  6),
            ("tf_4h",  "4h",  4),
        ]:
            try:
                ohlcv = exchange.fetch_ohlcv(symbol, tf_str, limit=limit)
                if len(ohlcv) < 3:
                    continue
                # 简单趋势：最新3根收盘价均值 > 前面3根均值
                recent  = sum(c[4] for c in ohlcv[-3:]) / 3
                earlier = sum(c[4] for c in ohlcv[-6:-3]) / 3 if len(ohlcv) >= 6 else ohlcv[0][4]
                result[tf_key] = recent > earlier
            except Exception:
                pass  # 某周期失败不影响其他周期
        result["aligned"]  = sum([result["tf_15m"], result["tf_1h"], result["tf_4h"]])
        result["is_full"]  = result["aligned"] == 3
    except Exception as e:
        print(f"  [WARN] MTF {symbol}: {e}")
    return result


# ══════════════════════════════════════════════════════════════
# ══════════════════════════════════════════════════════════════
# V10.1 ① EMA 趋势审计（21/55/200 日线 EMA）
# ══════════════════════════════════════════════════════════════
def get_ema_alignment_daily(
    exchange: ccxt.binance, symbol: str = "BTC/USDT:USDT"
) -> dict:
    """
    V10.1 趋势审计：计算日线 21/55/200 EMA。
    三线多头排列 = price > EMA21 > EMA55 > EMA200。
    仅当条件满足时，主流多单评分方可突破 90 分（EMA_BULL_SCORE_CAP 门控）。
    """
    result = {
        "ema21": None, "ema55": None, "ema200": None,
        "price": None, "bull_aligned": False, "available": False,
    }
    try:
        ohlcv  = exchange.fetch_ohlcv(symbol, "1d", limit=210)
        if len(ohlcv) < 55:
            return result
        closes = [c[4] for c in ohlcv]

        def _ema(prices: list, period: int) -> float:
            k   = 2.0 / (period + 1)
            val = sum(prices[:period]) / period   # SMA 种子
            for p in prices[period:]:
                val = p * k + val * (1.0 - k)
            return val

        price  = closes[-1]
        ema21  = _ema(closes, 21)  if len(closes) >= 21  else None
        ema55  = _ema(closes, 55)  if len(closes) >= 55  else None
        ema200 = _ema(closes, 200) if len(closes) >= 200 else None

        bull_aligned = (
            ema21 is not None and ema55 is not None and ema200 is not None
            and price > ema21 > ema55 > ema200
        )
        result.update({
            "ema21"      : round(ema21,  2) if ema21  else None,
            "ema55"      : round(ema55,  2) if ema55  else None,
            "ema200"     : round(ema200, 2) if ema200 else None,
            "price"      : round(price,  2),
            "bull_aligned": bull_aligned,
            "available"  : True,
        })
        tag = "✅ 三线多头" if bull_aligned else "❌ 未对齐"
        e21s = f"{ema21:.0f}" if ema21 else "N/A"
        e55s = f"{ema55:.0f}" if ema55 else "N/A"
        e200s = f"{ema200:.0f}" if ema200 else "N/A"
        print(f"  [V10.1-EMA] 日线 EMA21={e21s}  EMA55={e55s}  EMA200={e200s}  {tag}")
    except Exception as e:
        print(f"  [WARN] EMA 日线计算失败: {e}")
    return result


# ══════════════════════════════════════════════════════════════
# V10.1 ② F&G 情绪熔断（Alternative.me Fear & Greed Index）
# ══════════════════════════════════════════════════════════════
def get_fear_greed_index() -> dict:
    """
    V10.1 情绪熔断：从 Alternative.me 获取最新 F&G 指数（无需 API Key）。
    < 20 → 超跌奖励 +15；> 80 → 触发止盈审计 Telegram。
    """
    result = {"value": 50, "classification": "Neutral", "available": False}
    try:
        r = requests.get(
            "https://api.alternative.me/fng/?limit=1",
            proxies=PROXIES, timeout=10,
        )
        if r.status_code == 200:
            data = r.json().get("data", [{}])[0]
            val  = int(data.get("value", 50))
            cls  = data.get("value_classification", "Neutral")
            result = {"value": val, "classification": cls, "available": True}
            if val < FGI_OVERSOLD_THRES:
                emoji = "😱 极度恐慌"
            elif val > FGI_OVERBOUGHT_THRES:
                emoji = "🤑 极度贪婪"
            else:
                emoji = "😐 中性"
            print(f"  [V10.1-FGI] 贪婪恐惧指数: {val} ({cls}) {emoji}")
    except Exception as e:
        print(f"  [WARN] F&G 指数获取失败: {e}")
    return result


# ══════════════════════════════════════════════════════════════
# V10.1 ③ 资金费率杀手（连续 48h 过热追踪）
# ══════════════════════════════════════════════════════════════
def _load_funding_history() -> list:
    try:
        with open(FUNDING_HISTORY_FILE) as f:
            return json.load(f)
    except Exception:
        return []


def _save_funding_history(history: list) -> None:
    try:
        with open(FUNDING_HISTORY_FILE, "w") as f:
            json.dump(history[-(FUNDING_HOT_PERIODS * 4):], f, indent=2)
    except Exception as e:
        print(f"  [WARN] 资金费率历史保存失败: {e}")


def check_funding_rate_killer(
    symbol: str = "BTC/USDT:USDT",
) -> dict:
    """
    V10.1 资金费率杀手：记录每次巡检的 BTC 资金费率。
    若连续 FUNDING_HOT_PERIODS（≈48h）均 > FUNDING_HOT_THRESHOLD，
    标记 hot=True，触发清算热力图追踪 + Telegram 多头踩踏预警。
    """
    result = {"hot": False, "consecutive_periods": 0, "latest_rate": None}
    try:
        fund = get_funding_rate(symbol)
        rate = fund.get("rate") if fund.get("available") else None
        if rate is None:
            return result

        history = _load_funding_history()
        history.append({
            "ts"  : datetime.now(timezone.utc).isoformat(),
            "rate": rate,
        })
        _save_funding_history(history)

        # 取最近 N 个周期
        recent     = history[-FUNDING_HOT_PERIODS:]
        hot        = (len(recent) >= FUNDING_HOT_PERIODS
                      and all(h["rate"] > FUNDING_HOT_THRESHOLD for h in recent))
        consec     = sum(1 for h in reversed(recent)
                         if h["rate"] > FUNDING_HOT_THRESHOLD)

        result = {
            "hot"               : hot,
            "consecutive_periods": consec,
            "latest_rate"       : round(rate, 4),
        }
        if hot:
            print(f"  [V10.1-FR杀手] ⚠️ 资金费率连续过热 {consec}周期 ≈{consec*8}h！"
                  f"  最新={rate:+.4f}%  多头踩踏风险激活！")
        else:
            print(f"  [V10.1-FR] 资金费率={rate:+.4f}%  "
                  f"过热计数={consec}/{FUNDING_HOT_PERIODS}（{consec*8}h）")
    except Exception as e:
        print(f"  [WARN] 资金费率杀手检查失败: {e}")
    return result


# V7.0 ③ 巨鲸扫描 Whale Pulse
# ══════════════════════════════════════════════════════════════
def scan_whale_pulse(symbols: list[str]) -> list[dict]:
    """
    通过 Binance Futures AggTrades 接口扫描大单成交。
    只要单笔折合 > WHALE_THRESHOLD_USDT ($50k)，记为巨鲸信号。
    返回: [{symbol, side, usdt_vol, price, count}]
    """
    results = []
    base_url = "https://fapi.binance.com/fapi/v1/aggTrades"

    for sym_ccxt in symbols[:8]:   # 最多扫描8个标的，控制时耗
        # 把 ccxt 格式 BTC/USDT:USDT 转为 BTCUSDT
        raw = sym_ccxt.replace("/USDT:USDT", "USDT").replace("/", "")
        try:
            r = requests.get(
                base_url,
                params={"symbol": raw, "limit": 100},
                proxies=PROXIES, timeout=8,
            )
            if r.status_code != 200:
                continue
            trades = r.json()
            whale_buys = whale_sells = 0
            whale_buy_vol = whale_sell_vol = 0.0

            max_single_usdt = 0.0
            for t in trades:
                qty   = float(t.get("q", 0))
                price = float(t.get("p", 0))
                usdt  = qty * price
                if usdt < WHALE_THRESHOLD_USDT:
                    continue
                if usdt > max_single_usdt:
                    max_single_usdt = usdt
                is_sell = t.get("m", False)   # maker = seller
                if is_sell:
                    whale_sells   += 1
                    whale_sell_vol += usdt
                else:
                    whale_buys    += 1
                    whale_buy_vol  += usdt

            if whale_buys + whale_sells > 0:
                dominant_side = "BUY" if whale_buy_vol >= whale_sell_vol else "SELL"
                # V10.0: usdt = max single trade size，用于 $100k 博弈评分分级
                results.append({
                    "symbol"         : sym_ccxt,
                    "raw_sym"        : raw,
                    "side"           : dominant_side,
                    "buy_vol"        : round(whale_buy_vol / 1000, 1),
                    "sell_vol"       : round(whale_sell_vol / 1000, 1),
                    "count"          : whale_buys + whale_sells,
                    "usdt"           : max_single_usdt,  # V10.0 最大单笔金额
                })
                tier = "🔥 超大单" if max_single_usdt >= WHALE_SCORE_THRESHOLD else "大单"
                print(f"  [🐳 巨鲸] {raw}  {dominant_side}  {tier} "
                      f"买{whale_buy_vol/1000:.0f}k  卖{whale_sell_vol/1000:.0f}k USDT")
        except Exception as e:
            print(f"  [WARN] Whale {sym_ccxt}: {e}")

    return results


# ══════════════════════════════════════════════════════════════
# V10.1 ④ 清道夫协议 Janitor Protocol（持仓胜率重测 + 冷却静默）
# ══════════════════════════════════════════════════════════════
_JANITOR_STATE_FILE = "janitor_state.json"


def _load_janitor_state() -> dict:
    """加载清道夫警报状态（冷却时间 + 静默计数）。"""
    try:
        with open(_JANITOR_STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def _save_janitor_state(state: dict) -> None:
    """持久化清道夫警报状态。"""
    try:
        with open(_JANITOR_STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        print(f"  [WARN] 清道夫状态保存失败: {e}")


def run_janitor(exchange: ccxt.binance, proxy_ip: str) -> None:
    """
    V10.3 清道夫协议 — 2026 定力框架版：每 30 分钟对虚拟持仓执行胜率重测。

    ══ 三层平仓门控（缺一不可）══
      门控1 [因果链死亡线]  : 评分 < JANITOR_DEATH_THRESHOLD(60) 才允许发【平仓建议】
                              70-74分"平庸区"严禁推送平仓，仅发监控预警
      门控2 [价格安全垫]    : 距SL >1.5% 且 分≥70 → AI强制静默，尊重老板原始计划
      门控3 [50%浮盈保护]   : 浮盈≥50% → 仅推送"移动止损至成本价"，永不建议市价平仓

    ══ 分区警报规则 ══
      ≥75分  → 健康区：清除状态，跳过
      70-74  → 平庸区：安全垫保护/监控日志（严禁平仓建议）
      60-69  → 警告区：推送[逻辑衰退监控]（无平仓建议，仅观察）
      <60    → 死亡区：推送[因果链断裂]，建议市价平仓

    ══ 强制静默（Strict Cooldown）══
    同一标的 30 分钟内严禁重复推送，除非旁路条件触发：
      A. 评分断崖下跌 ≥10 分
      B. 浮亏突然扩大 ≥2%

    ══ 状态字段 ══
    janitor_state.json → { "SYM": { "last_alert_ts", "last_score", "last_pnl_pct" } }
    """
    trades = _load_shadow_trades()
    open_trades = [t for t in trades if t["status"] == "open"]
    if not open_trades:
        return

    print(f"\n  [🧹 清道夫 V10.3] 检查 {len(open_trades)} 条虚拟持仓 "
          f"（死亡线{JANITOR_DEATH_THRESHOLD}分 · 安全垫{JANITOR_SL_SAFE_BUFFER}% · 冷却{JANITOR_COOLDOWN_MIN}min）...")

    now_utc = datetime.now(timezone.utc)
    jstate  = _load_janitor_state()
    state_dirty = False

    for t in open_trades:
        sym    = t["symbol"]
        sl_val = t.get("sl", 0.0)
        try:
            tk    = exchange.fetch_ticker(sym)
            price = tk.get("last") or 0.0
        except Exception:
            continue
        if price <= 0:
            continue

        entry   = t["entry_price"]
        pnl_pct = (price - entry) / entry * 100
        age_h   = (now_utc - datetime.fromisoformat(t["opened_at"])).total_seconds() / 3600

        base_score = t.get("score", 80)
        time_decay = min(15, age_h * 1.5)
        pnl_adj    = max(-15, min(10, pnl_pct * 2))
        new_score  = max(0, min(100, base_score - time_decay + pnl_adj))

        # SL距离计算（距止损仍有多少空间）
        dist_from_sl_pct = ((price - sl_val) / price * 100
                            if sl_val > 0 and price > 0 else 999.0)

        print(f"    {sym[:16]}  入场={entry:.4f}  现价={price:.4f}  "
              f"浮动={pnl_pct:+.2f}%  重测分={new_score:.0f}  距SL={dist_from_sl_pct:.1f}%")

        # ── ① 50%浮盈保护路径（不走正常健康跳过逻辑）──────────
        profit_protected = pnl_pct >= SL_LOCK_PROFIT_PCT

        # ── ② 健康区：评分达标 → 清除状态，跳过 ──────────────
        if new_score >= JANITOR_SCORE_ALERT:
            if sym in jstate:
                del jstate[sym]
                state_dirty = True
            continue

        # ── ③ 盈利中但未触及50%保护线 → 不介入 ───────────────
        if pnl_pct > 0 and not profit_protected:
            if sym in jstate:
                del jstate[sym]
                state_dirty = True
            continue

        # ── ④ 价格安全垫判断 ────────────────────────────────────
        # 距SL >1.5% 且 分≥70 且 非保护模式 → AI强制静默
        sl_safe = (dist_from_sl_pct > JANITOR_SL_SAFE_BUFFER
                   and new_score >= 70
                   and not profit_protected)

        # ── ⑤ 因果链死亡判定 ────────────────────────────────────
        logic_dead = new_score < JANITOR_DEATH_THRESHOLD   # 分<60 = 完全死亡

        # ── ⑥ 读取历史状态 ──────────────────────────────────────
        sdata         = jstate.get(sym, {})
        last_alert_ts = sdata.get("last_alert_ts")
        last_score    = sdata.get("last_score",   new_score)
        last_pnl_pct  = sdata.get("last_pnl_pct", pnl_pct)

        # ── ⑦ 变化量计算 ────────────────────────────────────────
        delta_score = last_score - new_score     # 正值 = 评分在恶化
        delta_pnl   = pnl_pct  - last_pnl_pct   # 负值 = 浮亏在扩大

        # ── ⑧ 旁路条件 A / B ────────────────────────────────────
        cliff_drop = delta_score >= JANITOR_CLIFF_DROP
        pnl_spike  = delta_pnl  <= -JANITOR_PNL_SPIKE

        # ── ⑨ 价格安全垫强制静默（旁路A/B 时豁免）────────────
        if sl_safe and not cliff_drop and not pnl_spike:
            print(f"  [🧹 清道夫] 🛡️ {sym[:16]} 安全垫静默"
                  f"  距SL={dist_from_sl_pct:.1f}%>{JANITOR_SL_SAFE_BUFFER}%"
                  f"  分={new_score:.0f}≥70  尊重原始计划")
            jstate[sym] = {
                "last_alert_ts": last_alert_ts,
                "last_score"   : round(new_score, 1),
                "last_pnl_pct" : round(pnl_pct, 2),
            }
            state_dirty = True
            continue

        # ── ⑩ 冷却判定 ──────────────────────────────────────────
        elapsed_min = float("inf")
        if last_alert_ts:
            elapsed_min = (
                now_utc - datetime.fromisoformat(last_alert_ts)
            ).total_seconds() / 60
        in_cooldown = elapsed_min < JANITOR_COOLDOWN_MIN

        # ── ⑪ 三路发送决策 ─────────────────────────────────────
        should_send   = False
        bypass_reason = ""
        send_type     = "warning"   # "sl_lock" | "logic_dead" | "warning"

        if profit_protected:
            # 路径1: [触发50%保护逻辑] — 移动止损提醒，永不平仓
            send_type = "sl_lock"
            if cliff_drop or pnl_spike:
                should_send   = True
                bypass_reason = "50%保护-旁路触发"
            elif not in_cooldown:
                should_send   = True
                bypass_reason = "50%保护-冷却到期"

        elif logic_dead:
            # 路径2: [因果链断裂] — 评分<60，允许建议市价平仓
            send_type = "logic_dead"
            if last_alert_ts is None:
                should_send   = (JANITOR_SCORE_ALERT - new_score) > JANITOR_NOISE_FILTER
                bypass_reason = "首次-因果链断裂"
            elif cliff_drop or pnl_spike:
                should_send   = True
                bypass_reason = (f"断崖 -{delta_score:.0f}分" if cliff_drop
                                 else f"浮亏激增 {delta_pnl:+.2f}%")
            elif not in_cooldown:
                meaningful    = abs(delta_score) > JANITOR_NOISE_FILTER or delta_pnl <= -1.0
                should_send   = meaningful
                bypass_reason = f"冷却到期 {elapsed_min:.0f}min" if meaningful else ""

        else:
            # 路径3: [逻辑衰退监控] — 60-74分警告区，仅发观察提示，严禁平仓建议
            send_type = "warning"
            if last_alert_ts is None:
                should_send   = (JANITOR_SCORE_ALERT - new_score) > JANITOR_NOISE_FILTER
                bypass_reason = "首次-评分警告"
            elif cliff_drop or pnl_spike:
                should_send   = True
                bypass_reason = (f"断崖 -{delta_score:.0f}分" if cliff_drop
                                 else f"浮亏激增 {delta_pnl:+.2f}%")
            elif not in_cooldown:
                meaningful    = abs(delta_score) > JANITOR_NOISE_FILTER or delta_pnl <= -1.0
                should_send   = meaningful
                bypass_reason = f"冷却到期 {elapsed_min:.0f}min" if meaningful else ""

        # ── ⑫ 推送消息 / 静默处理 ──────────────────────────────
        if should_send:
            now_bj = (now_utc + WITA).strftime("%Y-%m-%d %H:%M")

            if send_type == "sl_lock":
                # ════ [触发50%保护逻辑] 移动止损提醒 ════
                msg = (
                    f"🔒 <b>[触发50%保护逻辑] 清道夫协议 V10.3</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🎯 持仓：<code>{sym}</code>\n"
                    f"💰 浮盈：<code>+{pnl_pct:.2f}%</code>  "
                    f"评分：<code>{new_score:.0f}/100</code>\n"
                    f"⏳ 持仓时长：<code>{age_h:.1f}h</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🔐 <b>2026框架风控</b>：浮盈 {pnl_pct:.1f}% ≥ {SL_LOCK_PROFIT_PCT:.0f}%\n"
                    f"📌 <b>建议操作</b>："
                    f"将止损移至成本价 <code>{entry:.6f}</code>\n"
                    f"⛔ <i>此场景 AI 不建议市价平仓 — 尊重趋势，锁住利润</i>\n"
                    f"🔕 <i>下次提醒最早：{JANITOR_COOLDOWN_MIN}min 后</i>\n"
                    f"⏰ {now_bj} 北京时间"
                )

            elif send_type == "logic_dead":
                # ════ [因果链断裂] 建议市价平仓 ════
                reasons = []
                if age_h > SHADOW_TIMEOUT_H * 0.6:
                    reasons.append(f"持仓时间 {age_h:.1f}h 接近超时上限")
                if pnl_pct < -1.0:
                    reasons.append(f"浮亏 {pnl_pct:.2f}%，入场逻辑受损")
                if delta_score > JANITOR_NOISE_FILTER:
                    reasons.append(f"评分从 {last_score:.0f} 衰减至 {new_score:.0f}（死亡线{JANITOR_DEATH_THRESHOLD}分）")
                if cliff_drop:
                    reasons.append(f"⚡ 断崖下跌 {delta_score:.0f} 分，旁路A触发")
                if pnl_spike:
                    reasons.append(f"⚡ 浮亏急扩 {delta_pnl:+.2f}%，旁路B触发")
                original_factors = t.get("factors", [])
                if original_factors:
                    reasons.append(f"原入场因子已失效: {', '.join(original_factors[:3])}")
                if not reasons:
                    reasons.append(f"综合评分 {new_score:.0f} 低于因果链死亡线 {JANITOR_DEATH_THRESHOLD}")
                msg = (
                    f"☠️ <b>[因果链断裂] 清道夫协议 V10.3</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🎯 持仓：<code>{sym}</code>\n"
                    f"📉 浮亏：<code>{pnl_pct:+.2f}%</code>  "
                    f"评分：<code>{new_score:.0f}/100</code>"
                    f"（死亡线 {JANITOR_DEATH_THRESHOLD} 分）\n"
                    f"⏳ 持仓时长：<code>{age_h:.1f}h</code>  "
                    f"距SL：<code>{dist_from_sl_pct:.1f}%</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🔍 <b>逻辑失效原因</b>\n"
                )
                for i, r in enumerate(reasons, 1):
                    msg += f"  {i}. {r}\n"
                msg += (
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🚪 <b>建议操作</b>：市价平仓"
                    f"（止损参考 <code>{sl_val:.4f}</code>）\n"
                    f"🔕 <i>下次提醒最早：{JANITOR_COOLDOWN_MIN}min 后</i>\n"
                    f"⏰ {now_bj} 北京时间\n"
                    f"🔗 <i>V10.3 清道夫 · 定力框架 · 因果链断裂才平仓</i>"
                )

            else:
                # ════ [逻辑衰退监控] 60-74分警告区 — 仅观察，不平仓 ════
                bypass_tag = (f"⚡{'断崖-' + str(int(delta_score)) + '分' if cliff_drop else ''}"
                              f"{'浮亏激增' + str(round(delta_pnl, 1)) + '%' if pnl_spike else ''}"
                              f"{'（旁路触发）' if cliff_drop or pnl_spike else ''}")
                msg = (
                    f"⚠️ <b>[逻辑衰退监控] 清道夫协议 V10.3</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🎯 持仓：<code>{sym}</code>\n"
                    f"📊 评分：<code>{new_score:.0f}/100</code>（警告区 60-74）"
                    f"  浮动：<code>{pnl_pct:+.2f}%</code>\n"
                    f"⏳ 持仓时长：<code>{age_h:.1f}h</code>  "
                    f"距SL：<code>{dist_from_sl_pct:.1f}%</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"📡 <b>状态</b>：逻辑衰退中，尚未触及因果链断裂线"
                    f"（{JANITOR_DEATH_THRESHOLD}分）\n"
                    f"🔒 <b>操作</b>：继续持有，硬性止损"
                    f" <code>{sl_val:.4f}</code> 保护中\n"
                    f"{bypass_tag + chr(10) if bypass_tag.strip('⚡') else ''}"
                    f"⛔ <i>评分须跌破 {JANITOR_DEATH_THRESHOLD} 分才会建议平仓"
                    f"（当前距死亡线 {new_score - JANITOR_DEATH_THRESHOLD:.0f} 分）</i>\n"
                    f"⏰ {now_bj} 北京时间"
                )

            send_telegram(msg)
            print(f"  [🧹 清道夫] ✉️ [{send_type}] → {sym}  [{bypass_reason}]")

            jstate[sym] = {
                "last_alert_ts": now_utc.isoformat(),
                "last_score"   : round(new_score, 1),
                "last_pnl_pct" : round(pnl_pct, 2),
            }
            state_dirty = True

        else:
            # 严格静默：仅记日志，last_alert_ts 保持不变
            remaining = max(0, JANITOR_COOLDOWN_MIN - elapsed_min)
            print(f"  [🧹 清道夫] 🔇 {sym[:16]} 硬核静默"
                  f"（冷却剩余 {remaining:.0f}min）"
                  f"  分={new_score:.0f}  Δ={delta_score:+.1f}  浮亏={pnl_pct:+.2f}%")
            jstate[sym] = {
                "last_alert_ts": last_alert_ts,
                "last_score"   : round(new_score, 1),
                "last_pnl_pct" : round(pnl_pct, 2),
            }
            state_dirty = True

    if state_dirty:
        _save_janitor_state(jstate)

    # 清理已关闭持仓的陈旧状态
    open_syms = {t["symbol"] for t in open_trades}
    stale     = [s for s in list(jstate.keys()) if s not in open_syms]
    if stale:
        for s in stale:
            del jstate[s]
        _save_janitor_state(jstate)


# ══════════════════════════════════════════════════════════════
# V10.0 ⑥ 市场机制切换（V9 掠食者-机制检测）
# ══════════════════════════════════════════════════════════════
def market_regime_switch(
    macro_mkt : dict,
    class1    : list[dict],
    gainers   : list[dict],
) -> dict:
    """
    V10.0 自动市场机制切换：
    ① 战争/避险模式：WTI 波动 > 2% → 能源/黄金权重 ×2.0，山寨评分 ×0.5
    ② 妖币猎杀模式：BTC 横盘(<1.5%) + 多个山寨爆发 → 山寨权重 ×1.5，放宽 4h MTF
    ③ 正常模式：均等权重
    返回 regime dict 供 study_* 函数使用。
    """
    wti_pct = abs(macro_mkt.get("wti_pct", 0)) if macro_mkt else 0
    dxy_pct = macro_mkt.get("dxy_pct", 0) if macro_mkt else 0

    btc = next((x for x in class1 if x["symbol"] == "BTC"), {})
    btc_24h_pct = abs(btc.get("pct", 0))

    # ━━ 检测①：战争/避险模式 ━━
    war_triggered = wti_pct >= REGIME_WAR_WTI_THRES
    if war_triggered:
        return {
            "regime"      : "war",
            "description" : (f"⚔️ 战争/避险模式 已激活"
                             f" [WTI波动 {wti_pct:.2f}% ≥ {REGIME_WAR_WTI_THRES}%]"
                             f" → 能源/黄金优先，山寨压制"),
            "oil_boost"   : 2.0,    # 原油权重 ×2.0
            "gold_boost"  : 1.8,    # 黄金权重 ×1.8
            "alt_suppress": 0.5,    # 山寨评分 ×0.5 压制
            "relax_mtf"   : False,  # 不放宽 MTF
        }

    # ━━ 检测②：妖币猎杀模式 ━━
    alt_surge_count = sum(1 for g in gainers if g.get("pct", 0) > 10)
    hunt_triggered  = (btc_24h_pct < REGIME_HUNT_BTC_RANGE
                       and alt_surge_count >= REGIME_HUNT_ALT_COUNT)
    if hunt_triggered:
        return {
            "regime"      : "hunt",
            "description" : (f"🎯 妖币猎杀模式 已激活"
                             f" [BTC 24h={btc_24h_pct:.2f}% 横盘, "
                             f"{alt_surge_count}个山寨涨>10%]"
                             f" → 山寨非对称进攻，放宽4h MTF"),
            "oil_boost"   : 0.8,    # 能源赛道权重降低
            "gold_boost"  : 0.8,    # 黄金权重降低
            "alt_suppress": 1.5,    # 山寨评分 ×1.5 加权
            "relax_mtf"   : True,   # 只需 15m+1h 对齐（≥2）
        }

    # ━━ 正常模式 ━━
    return {
        "regime"      : "normal",
        "description" : "🟢 正常市场模式 [WTI/BTC 均无极端信号] → 均等权重",
        "oil_boost"   : 1.0,
        "gold_boost"  : 1.0,
        "alt_suppress": 1.0,
        "relax_mtf"   : False,
    }


# ══════════════════════════════════════════════════════════════
# V10.0 ⑦ 清算热力图 (V9 掠食者-博弈审计)
# ══════════════════════════════════════════════════════════════
def liquidation_map_scan(
    symbols    : list[str],
    price_dict : dict[str, float],
) -> list[dict]:
    """
    V10.0 清算热力图：扫描 Binance Futures 最近爆仓订单，
    识别价格附近的高杠杆爆仓密集区。
    当价格杀入密集区且成交量收缩 → 给出'反向狩猎'指令。
    返回 liq_results 列表，每项包含：
      {symbol, nearest_liq_zone, liq_density_usdt, is_danger_zone, hunt_signal, side}
    """
    results = []
    for sym in symbols[:6]:  # 最多扫 6 个标的，控制耗时
        raw = sym.replace("/USDT:USDT", "USDT").replace("/", "")
        try:
            r = requests.get(
                "https://fapi.binance.com/fapi/v1/allForceOrders",
                params={"symbol": raw, "limit": LIQ_SCAN_LIMIT},
                proxies=PROXIES, timeout=10,
            )
            if r.status_code != 200:
                continue
            orders = r.json()
            if not orders:
                continue

            # 把爆仓订单按价格区间（0.5%）聚合 → 找密集区
            liq_zones: dict[float, dict] = {}
            for o in orders:
                avg_price = float(o.get("averagePrice", 0))
                qty       = float(o.get("executedQty", 0))
                side      = o.get("side", "")  # "BUY" = 空头爆仓; "SELL" = 多头爆仓
                usdt_val  = avg_price * qty
                if avg_price <= 0:
                    continue
                # 0.5% 价格区间分桶
                bucket = round(avg_price / (avg_price * 0.005)) * (avg_price * 0.005)
                if bucket not in liq_zones:
                    liq_zones[bucket] = {"usdt": 0.0, "long_liq": 0.0, "short_liq": 0.0}
                liq_zones[bucket]["usdt"] += usdt_val
                if side == "SELL":
                    liq_zones[bucket]["long_liq"] += usdt_val   # 多头爆仓
                else:
                    liq_zones[bucket]["short_liq"] += usdt_val  # 空头爆仓

            if not liq_zones:
                continue

            current_price = price_dict.get(sym, 0)
            if current_price <= 0:
                continue

            # 找距当前价格 5% 以内的密集爆仓区
            nearby = {
                p: v for p, v in liq_zones.items()
                if abs(p - current_price) / current_price <= 0.05
            }
            if not nearby:
                continue

            top_zone  = max(nearby, key=lambda p: nearby[p]["usdt"])
            zone_data = nearby[top_zone]
            liq_usdt  = zone_data["usdt"]
            is_danger = liq_usdt >= LIQ_DANGER_USDT

            # 反向狩猎信号：价格进入密集多头爆仓区 + 密集度高 → 可能诱多陷阱
            # 或进入密集空头爆仓区 → 可能诱空陷阱
            long_dominant  = zone_data["long_liq"] > zone_data["short_liq"]
            hunt_signal    = "反向做空(诱多陷阱)" if (is_danger and long_dominant) else (
                             "反向做多(诱空陷阱)" if (is_danger and not long_dominant) else "")

            results.append({
                "symbol"           : sym,
                "raw"              : raw,
                "nearest_liq_zone" : round(top_zone, 4),
                "liq_density_usdt" : round(liq_usdt),
                "is_danger_zone"   : is_danger,
                "long_liq_usdt"    : round(zone_data["long_liq"]),
                "short_liq_usdt"   : round(zone_data["short_liq"]),
                "hunt_signal"      : hunt_signal,
                "current_price"    : current_price,
            })

        except Exception as e:
            print(f"  [WARN] 清算热力图 {sym}: {e}")
            continue

    return results


# ══════════════════════════════════════════════════════════════
# V7.0 ⑤ 系统自进化报告（每日凌晨简报专属板块）
# ══════════════════════════════════════════════════════════════
def build_self_evolution_report() -> str:
    """
    生成'系统自进化'板块：我今天学到了什么，修正了哪个参数。
    基于 72h 动态因子权重与影子战绩分析。
    """
    try:
        weights = get_factor_weights_72h()
        stats   = get_shadow_stats(hours=24)
        stats72 = get_shadow_stats(hours=72)

        if not weights and stats.get("total", 0) == 0:
            return (
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "🧠 <b>【系统自进化】</b>  数据积累中，尚无学习样本。\n"
                "  持续观察中，等待第一批影子交易结算...\n"
            )

        # 分析哪些因子在提升/降级
        upgraded   = [(f, w) for f, w in weights.items() if w > 1.2]
        downgraded = [(f, w) for f, w in weights.items() if w < 0.8]
        neutral    = [(f, w) for f, w in weights.items() if 0.8 <= w <= 1.2]

        upgraded.sort(key=lambda x: -x[1])
        downgraded.sort(key=lambda x: x[1])

        lines = [
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n",
            "🧠 <b>【系统自进化】今日学习报告</b>\n",
        ]

        if stats.get("total", 0) > 0:
            lines.append(
                f"  📊 24h 战绩：{stats['total']} 单  "
                f"胜率 <code>{stats['win_rate']:.1f}%</code>  "
                f"均盈亏 <code>{stats['avg_pnl']:+.2f}%</code>\n"
            )
        if stats72.get("total", 0) > 0:
            lines.append(
                f"  📅 72h 累计：{stats72['total']} 单  "
                f"胜率 <code>{stats72['win_rate']:.1f}%</code>\n"
            )

        if upgraded:
            lines.append("  📈 <b>强化因子</b>（高胜率加权 ×1.5）：\n")
            for f, w in upgraded[:3]:
                lines.append(f"    <code>+{f}</code> → 权重 {w:.1f}x\n")

        if downgraded:
            lines.append("  📉 <b>降权因子</b>（低胜率降权 ×0.6）：\n")
            for f, w in downgraded[:3]:
                lines.append(f"    <code>-{f}</code> → 权重 {w:.1f}x\n")

        # 今日结论
        if stats.get("win_rate", 0) >= 60:
            conclusion = "系统表现优秀，当前策略参数有效，保持运行。"
        elif stats.get("win_rate", 0) >= 40:
            conclusion = "系统运行平稳，部分因子权重已自动调整，继续观察。"
        else:
            conclusion = "系统处于低胜率区间，已启动降权保护，提高共振门槛。"

        lines.append(f"  💡 <b>今日结论</b>：{conclusion}\n")

        # ── V10.1 API 成本审计（每日 08:30 巡检附加）────────────
        try:
            cost_block = _aut.build_cost_audit_block()
            lines.append(cost_block)
        except Exception as _ce:
            lines.append(f"  ⚠️ 成本审计读取失败: {_ce}\n")

        return "".join(lines)

    except Exception as e:
        return (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🧠 <b>【系统自进化】</b>  分析失败: {str(e)[:60]}\n"
        )


# ══════════════════════════════════════════════════════════════
# V5.0 复查模块（The Auditor — check_again）
# ══════════════════════════════════════════════════════════════
def check_again(exchange: ccxt.binance, symbol: str) -> tuple[bool, str]:
    """
    开单前最终复查：
      1. 重新抓取币安最新盘口（Order Book Top10）
      2. 计算最优买卖价差（Spread）
      3. 检查买卖比（bid_vol / ask_vol）
    返回 (pass: bool, reason: str)
      pass=True  → 允许开单
      pass=False → 强制撤回（reason 说明原因）
    """
    try:
        ob       = exchange.fetch_order_book(symbol, limit=10)
        bids     = ob.get("bids", [])
        asks     = ob.get("asks", [])
        if not bids or not asks:
            return False, "盘口数据为空"

        best_bid = bids[0][0]
        best_ask = asks[0][0]
        spread   = (best_ask - best_bid) / best_bid * 100

        bid_vol  = sum(p * q for p, q in bids)
        ask_vol  = sum(p * q for p, q in asks)
        ratio    = bid_vol / ask_vol if ask_vol > 0 else 1.0

        print(f"  [复查] {symbol}  价差={spread:.3f}%  买卖比={ratio:.2f}")

        if spread > SPREAD_MAX_PCT:
            return False, f"价差过大 {spread:.3f}% > {SPREAD_MAX_PCT}%，流动性不足"
        if ratio < SELL_SURGE_RATIO:
            return False, f"卖单激增 买卖比={ratio:.2f} < {SELL_SURGE_RATIO}，大户压单"

        return True, f"复查通过 价差={spread:.3f}% 买卖比={ratio:.2f}"

    except Exception as e:
        return False, f"复查异常: {e}"


# ══════════════════════════════════════════════════════════════
# V5.0 今日亏损守卫（Account Self-Protection）
# ══════════════════════════════════════════════════════════════
_DAILY_PNL_FILE = "daily_pnl.json"


def _today_key() -> str:
    return (datetime.now(timezone.utc) + WITA).strftime("%Y-%m-%d")


def record_trade_pnl(pnl_usdt: float) -> None:
    """记录一笔实际交易的盈亏（USDT）。"""
    key  = _today_key()
    data = {}
    if os.path.exists(_DAILY_PNL_FILE):
        try:
            with open(_DAILY_PNL_FILE) as f:
                data = json.load(f)
        except Exception:
            pass
    data[key] = data.get(key, 0.0) + pnl_usdt
    with open(_DAILY_PNL_FILE, "w") as f:
        json.dump(data, f)


def daily_loss_guard() -> tuple[bool, float]:
    """
    检查今日累计亏损是否达到 DAILY_LOSS_LIMIT（250 USDT）。
    返回 (is_safe: bool, today_pnl: float)
      is_safe=False → 系统应进入休眠，不再开新仓
    """
    key  = _today_key()
    data = {}
    if os.path.exists(_DAILY_PNL_FILE):
        try:
            with open(_DAILY_PNL_FILE) as f:
                data = json.load(f)
        except Exception:
            pass
    today_pnl = data.get(key, 0.0)
    is_safe   = today_pnl > -DAILY_LOSS_LIMIT
    return is_safe, today_pnl


# ══════════════════════════════════════════════════════════════
# V5.0 猎杀指令推送（极简格式）
# ══════════════════════════════════════════════════════════════
def send_hunt_order(
    symbol    : str,
    price     : float,
    sl_pct    : float,
    reason    : str,
    score     : int,
    confirm_needed: bool = False,
) -> None:
    """
    推送【猎杀指令】到 Telegram，极简一行格式：
      🚨 [币种] 90% 胜率机会 | 入场: [Price] | 止损: -1.5% | 理由: [一句话]
    confirm_needed=True 时额外附上确认提示（90-94分区间）。
    """
    short  = symbol.split("/")[0]
    sl_str = f"-{abs(sl_pct):.1f}%"
    reason_short = reason[:60].replace("\n", " ")
    line   = (
        f"🚨 <b>{short}</b> {score}% 胜率机会 | "
        f"入场: <code>${price:,.4f}</code> | "
        f"止损: <code>{sl_str}</code> | "
        f"理由: {_html.escape(reason_short)}"
    )
    if confirm_needed:
        line += (
            f"\n\n⚠️ <b>评分 {score}/100（90-95区间）</b>\n"
            "老板，是否确认开单？\n"
            "回复 <code>/confirm</code> 执行 或 忽略此消息跳过"
        )
    send_telegram(line)


# ══════════════════════════════════════════════════════════════
# V4.3.1 新增：新闻雷达自检
# ══════════════════════════════════════════════════════════════
def test_news_sensor() -> bool:
    """
    启动自检：连接 CryptoPanic v2 API，抓取 1 小时内 Important 新闻。
    成功 → Telegram 推送上线确认。失败 → 降级到 RSS，静默继续。
    """
    if not CRYPTOPANIC_KEY:
        print("  [新闻雷达] CRYPTOPANIC_KEY 未设置，跳过自检")
        return False
    try:
        r = requests.get(
            "https://cryptopanic.com/api/growth/v2/posts/",
            params={"auth_token": CRYPTOPANIC_KEY, "public": "true",
                    "kind": "news", "filter": "important"},
            proxies=PROXIES, timeout=15,
        )
        if r.status_code != 200:
            print(f"  [新闻雷达] API 返回 {r.status_code}，自检失败")
            return False

        now_utc = datetime.now(timezone.utc)
        results = r.json().get("results", [])
        recent  = []
        for p in results:
            try:
                pub   = datetime.fromisoformat(p["published_at"].replace("Z", "+00:00"))
                age_h = (now_utc - pub).total_seconds() / 3600
                if age_h <= 1:
                    recent.append(p["title"])
            except Exception:
                pass
            if len(recent) >= 5:
                break

        count = len(recent)
        print(f"  [新闻雷达] 1小时内 Important 新闻: {count} 条")
        # V5.0 极简协议：启动自检静默，不推送 Telegram（避免噪音）
        print(f"  [新闻雷达] CryptoPanic v2 API 连接正常，系统就绪（静默模式）")
        return True

    except Exception as e:
        print(f"  [新闻雷达] 自检异常: {e}")
        return False


# ══════════════════════════════════════════════════════════════
# V4.3.1 新增：盘口深度审计
# ══════════════════════════════════════════════════════════════
def get_order_book_depth(exchange: ccxt.binance, symbol: str) -> dict:
    """
    拉取 symbol 的买卖单深度（Top 20 档），计算：
      - bid_vol / ask_vol 比值（>1.3 → 买盘积极，<0.7 → 压单诱多）
      - 结论：'买盘主导'/'卖盘主导'/'均衡'
    """
    try:
        ob      = exchange.fetch_order_book(symbol, limit=20)
        bids    = ob.get("bids", [])   # [[price, qty], ...]
        asks    = ob.get("asks", [])
        bid_vol = sum(p * q for p, q in bids) if bids else 0
        ask_vol = sum(p * q for p, q in asks) if asks else 0
        ratio   = bid_vol / ask_vol if ask_vol > 0 else 1.0

        if ratio >= 1.3:
            conclusion = "买盘主导 ↑（做多信号）"
        elif ratio <= 0.7:
            conclusion = "卖盘压制 ↓（警惕诱多）"
        else:
            conclusion = "买卖均衡（方向不明）"

        return {
            "symbol":     symbol,
            "bid_vol":    bid_vol,
            "ask_vol":    ask_vol,
            "ratio":      ratio,
            "conclusion": conclusion,
        }
    except Exception as e:
        print(f"  [WARN] 盘口深度获取失败({symbol}): {e}")
        return {"symbol": symbol, "ratio": 1.0, "conclusion": "盘口数据不可用", "bid_vol": 0, "ask_vol": 0}


# ══════════════════════════════════════════════════════════════
# V4.3.1 新增：Gemini 狙击手审计（新闻 + 盘口 → A级作战方案）
# ══════════════════════════════════════════════════════════════
def gemini_sniper_audit(
    news_items  : list[dict],
    coin_symbol : str,
    coin_price  : float,
    depth       : dict,
) -> tuple[int, str, str, float, float, float]:
    """
    针对单一标的，结合利好新闻 + 盘口深度，生成 A 级作战方案。
    返回 (score, plan_text, reason_line, tp1_pct, tp2_pct, sl_pct)
      reason_line: 一句话理由（用于猎杀指令极简格式）
      tp1/tp2/sl_pct: 百分比数值（正数，如 3.0 代表 3%）
    """
    if not GEMINI_KEY:
        return 0, "", "", 3.0, 6.0, 1.5
    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_KEY)
        model = genai.GenerativeModel("gemini-2.5-flash-lite")

        news_ctx = "\n".join(
            f"  [{i+1}] {n['title'][:80]}"
            for i, n in enumerate(news_items[:5])
        )
        depth_ctx = (
            f"  标的：{coin_symbol}  当前价：${coin_price:,.4f}\n"
            f"  买盘量(USD)：${depth['bid_vol']:,.0f}\n"
            f"  卖盘量(USD)：${depth['ask_vol']:,.0f}\n"
            f"  买卖比：{depth['ratio']:.2f}  结论：{depth['conclusion']}"
        )

        prompt = (
            "你是顶级加密量化狙击手，专注新闻驱动的短线爆发机会。\n\n"
            f"【触发新闻】\n{news_ctx}\n\n"
            f"【盘口深度（Top20档）】\n{depth_ctx}\n\n"
            "请输出【A级作战方案】（中文，严格按以下格式，不要输出其他内容）：\n\n"
            "【一句话理由】：用20字内总结做多/做空核心逻辑\n"
            "【入场逻辑】：新闻与盘口共同支撑的理由（2句）\n"
            "【入场区间】：$X.XX ~ $X.XX\n"
            "【止损建议】：$X.XX（-X.X%，触发条件）\n"
            "【止盈目标】：第一目标 $X.XX（+X.X%）  第二目标 $X.XX（+X.X%）\n"
            "【盘口风险】：根据买卖比判断是否存在大户压单风险（1句）\n"
            "【综合评分】：XX\n\n"
            "最后一行必须严格为「【综合评分】：XX」，XX 为0-100的纯数字。"
        )

        resp = model.generate_content(prompt)
        try:   # V10.1 API 成本追踪
            _aut.record_gemini_call(
                resp.usage_metadata.prompt_token_count,
                resp.usage_metadata.candidates_token_count,
                "sniper_audit",
            )
        except Exception:
            _aut.record_gemini_call(len(prompt)//4, len(resp.text)//4, "sniper_audit")
        text = resp.text.strip()

        # 解析评分
        score = 0
        for line in reversed(text.splitlines()):
            if "综合评分" in line:
                m = re.search(r"(\d+)", line)
                if m:
                    score = min(100, int(m.group(1)))
                break

        # 解析一句话理由
        reason_line = ""
        for line in text.splitlines():
            if "一句话理由" in line:
                reason_line = re.sub(r"【.*?】[：:]?\s*", "", line).strip()
                break
        if not reason_line:
            reason_line = "新闻驱动 + 买盘主导"

        # 解析 TP1 / TP2 / SL 百分比
        def _extract_pct(pattern: str, txt: str, default: float) -> float:
            m = re.search(pattern, txt)
            if m:
                try:
                    return float(m.group(1))
                except Exception:
                    pass
            return default

        sl_pct  = _extract_pct(r"止损建议.*?-(\d+\.?\d*)%", text, 1.5)
        tp1_pct = _extract_pct(r"第一目标.*?\+(\d+\.?\d*)%", text, 3.0)
        tp2_pct = _extract_pct(r"第二目标.*?\+(\d+\.?\d*)%", text, 6.0)

        print(f"  [狙击] {coin_symbol} 评分={score}  SL=-{sl_pct}%  TP1=+{tp1_pct}%  TP2=+{tp2_pct}%")
        return score, text, reason_line, tp1_pct, tp2_pct, sl_pct

    except Exception as e:
        print(f"  [WARN] Gemini 狙击审计失败({coin_symbol}): {e}")
        return 0, "", "", 3.0, 6.0, 1.5


# ══════════════════════════════════════════════════════════════
# V4.3.1 新增：新闻驱动分级猎杀触发器
# ══════════════════════════════════════════════════════════════
# 受新闻利好影响的优先标的（按类4动态排序，此处设固定候选）
SNIPER_CANDIDATES = ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"]

def sniper_news_trigger(
    exchange   : ccxt.binance,
    news_items : list[dict],
    news_score : int,
    news_analysis: str,
) -> None:
    """
    严禁死等宏观共振！
    只要 news_score ≥ NEWS_CRITICAL(85) 且存在 Important 利好新闻：
      1. 识别受影响币种（从新闻 currencies 字段提取，兜底用 BTC）
      2. 拉取盘口深度（Top20 档）
      3. Gemini 生成 A 级作战方案
      4. 推送 Telegram【A级作战方案】特快通知
    """
    imp_news = [n for n in news_items if n.get("is_important")]
    if not imp_news:
        return

    now_bj_ts = (datetime.now(timezone.utc) + WITA).strftime("%Y-%m-%d %H:%M")

    # 从 Important 新闻中提取受影响币种，优先类1
    affected: list[str] = []
    for n in imp_news[:3]:
        for code in n.get("currencies", []):
            sym = f"{code}/USDT:USDT"
            if sym in exchange.markets and sym not in affected:
                affected.append(sym)
    if not affected:
        affected = ["BTC/USDT:USDT"]   # 宏观新闻默认审计 BTC
    affected = affected[:2]            # 最多同时审计 2 个标的

    print(f"  [狙击] 受影响标的: {affected}")

    # V5.0 亏损守卫：今日已超亏损上限则不开新仓，但仍记录影子
    is_safe, today_pnl = daily_loss_guard()
    if not is_safe:
        print(f"  [⛔守卫] 今日累计亏损 {today_pnl:.1f} U ≥ {DAILY_LOSS_LIMIT} U，进入休眠，禁止开单")

    for sym in affected:
        # 拉取实时价格
        try:
            tk    = exchange.fetch_ticker(sym)
            price = tk["last"] or 0.0
        except Exception:
            price = 0.0

        # 盘口深度审计
        print(f"  [狙击] 拉取盘口深度: {sym}...")
        depth = get_order_book_depth(exchange, sym)

        # Gemini A级作战方案（含一句话理由）
        print(f"  [狙击] 生成 A级作战方案: {sym}...")
        score, plan, reason_line, tp1_p, tp2_p, sl_p = gemini_sniper_audit(imp_news, sym, price, depth)

        if score < SNIPER_PUSH_SCORE:
            print(f"  [狙击] {sym} 评分 {score} < {SNIPER_PUSH_SCORE}，跳过")
            continue

        # ── 影子战绩记录（评分≥75 均记录）───────────────────
        sl_price  = price * (1 - sl_p / 100) if sl_p else price * 0.985
        tp1_price = price * (1 + tp1_p / 100) if tp1_p else price * 1.03
        tp2_price = price * (1 + tp2_p / 100) if tp2_p else price * 1.06
        record_shadow_trade(
            symbol      = sym,
            entry_price = price,
            tp1         = tp1_price,
            tp2         = tp2_price,
            sl          = sl_price,
            score       = score,
            reason      = reason_line,
        )

        # ── 评分 < HUNT_SCORE(90)：影子只记录，不推送 Telegram ─
        if score < HUNT_SCORE:
            print(f"  [狙击] {sym} 评分 {score} → 已入影子库，低于{HUNT_SCORE}不推送 Telegram")
            continue

        # ── 评分 ≥ 90：推送【猎杀指令】极简格式 ─────────────
        # 复查门（check_again）
        ok, chk_reason = check_again(exchange, sym)
        if not ok:
            print(f"  [复查] {sym} 复查未通过：{chk_reason}，中止推送")
            continue

        confirm = (score < SCORE_AUTO)   # 90-94 → 需要老板确认
        send_hunt_order(sym, price, sl_p or 1.5, reason_line, score, confirm_needed=confirm)
        print(f"  [狙击] 猎杀指令已推送 → {sym}  评分={score}  确认模式={confirm}")

        # ── 评分 ≥ 95 + 今日亏损未超限 + 复查通过 → 自动下单 ─
        if score >= SCORE_AUTO and is_safe and AUTO_TRADE and BN_KEY and BN_SECRET:
            print(f"  [AUTO TRADE] 评分{score}≥95 + 亏损守卫通过，执行自动下单...")
            margin   = INITIAL_CAPITAL * TRADE_PCT
            notional = margin * LEVERAGE
            qty      = round(notional / price, 4) if price > 0 else 0
            try:
                ex = make_exchange(private=True)
                ex.load_markets()
                ex.set_leverage(LEVERAGE, sym)
                order = ex.create_market_buy_order(sym, qty, {"reduceOnly": False})
                print(f"  [AUTO TRADE] 下单成功 OrderID={order['id']}")
            except Exception as e:
                print(f"  [AUTO TRADE] 下单失败: {e}")


# ══════════════════════════════════════════════════════════════
# 巡检模块 D：Gemini 点位方案生成
# ══════════════════════════════════════════════════════════════
def gemini_patrol_audit(
    trends_6h   : dict,       # {"BTC": {...}, "ETH": {...}, "SOL": {...}}
    gold_pct    : float,
    stock_avg   : float,
    candidates  : list[dict], # patrol_social 筛出的潜伏区币种
) -> str:
    """
    基于 6h 宏观趋势 + 潜伏区候选，生成入场/止损/止盈方案。
    无候选或无 GEMINI_KEY 时返回空字符串。
    """
    # 强制扫描：取所有候选（不仅限 in_ambush），按 AltRank 升序排列
    all_cands = sorted(candidates, key=lambda c: c.get("alt_rank", 9999))
    if not all_cands or not GEMINI_KEY:
        return ""

    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_KEY)
        model = genai.GenerativeModel("gemini-2.5-flash-lite")

        def fmt_trend(t: dict) -> str:
            p6 = t.get("pct_6h")
            if p6 is None:
                return "6h数据不可用"
            d = {"up": "上升", "down": "下跌", "flat": "横盘"}.get(
                    t.get("direction", ""), "")
            return f"6h涨跌 {p6:+.2f}%（{d}）"

        macro_ctx = (
            f"BTC：{fmt_trend(trends_6h.get('BTC', {}))}\n"
            f"ETH：{fmt_trend(trends_6h.get('ETH', {}))}\n"
            f"SOL：{fmt_trend(trends_6h.get('SOL', {}))}\n"
            f"黄金(XAUT)：24h {gold_pct:+.2f}%\n"
            f"美股指数均值：24h {stock_avg:+.2f}%"
        )

        coins_ctx = "\n".join(
            f"  • {c['symbol']}：价格 {_fmt(c['price'])}，"
            f"24h涨幅 {c['pct']:+.2f}%，"
            f"Vol {_vol(c['volume_usd'])}，"
            f"AltRank #{c['alt_rank']}，Sentiment {c['sentiment']:.1f}"
            for c in all_cands
        )

        prompt = (
            "你是顶级加密量化交易员，擅长在任何市场环境下找到可执行点位。\n\n"
            f"【过去6小时宏观环境】\n{macro_ctx}\n\n"
            f"【类4涨幅榜候选（AltRank<30，Vol>$50M）】\n{coins_ctx}\n\n"
            "⚠️ 强制要求：即使市场未共振，你也必须从上述候选中选出至少2个"
            "最具潜力的标的（允许高风险机会），输出以下格式（中文）：\n\n"
            "【SYMBOL】  ⚡ 胜率评级：XX%  风险等级：低/中/高\n"
            "  入场区间：$X.XX ~ $X.XX（说明触发条件）\n"
            "  止损位：$X.XX（-X%，理由）\n"
            "  止盈位1：$X.XX（+X%）  止盈位2：$X.XX（+X%）\n"
            "  关键催化：1-2句（什么因素会驱动上涨）\n"
            "  风险提示：1句\n\n"
            "胜率≥75%视为可执行。若某标的胜率<60%但有催化潜力，标注"
            "「⚠️ 高风险机会」后仍需列出。不要输出任何额外说明。"
        )

        resp = model.generate_content(prompt)
        try:   # V10.1 API 成本追踪
            _aut.record_gemini_call(
                resp.usage_metadata.prompt_token_count,
                resp.usage_metadata.candidates_token_count,
                "patrol_audit",
            )
        except Exception:
            _aut.record_gemini_call(len(prompt)//4, len(resp.text)//4, "patrol_audit")
        print(f"  [Gemini] 巡检点位方案已生成（强制输出模式）")
        return resp.text.strip()

    except Exception as e:
        print(f"  [WARN] Gemini 巡检审计失败: {e}")
        return ""


# ══════════════════════════════════════════════════════════════
# 巡检模块 D2：新闻强制精选 — 不管共振，Gemini 必须选出最可能异动的标的
# ══════════════════════════════════════════════════════════════
def gemini_force_news_pick(news_items: list[dict]) -> str:
    """
    强制 Gemini 从新闻列表里选出「最可能在未来 4-12 小时发生异动」的标的，
    并给出完整入场 / 止损 / 止盈推演。
    不需要满足任何共振条件，不得以「市场不明朗」为由拒绝回答。
    """
    if not GEMINI_KEY or not news_items:
        return ""
    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_KEY)
        model = genai.GenerativeModel("gemini-2.5-flash-lite")

        news_ctx = "\n".join(
            f"  {i+1}. [{'/'.join(n['currencies'][:2]) if n['currencies'] else '综合'}] "
            f"{'⚠️' if n['is_important'] else '🔥'} {n['title']}"
            for i, n in enumerate(news_items[:10])
        )

        prompt = (
            "你是全球最顶级的加密新闻驱动交易猎手，专门从突发新闻里找出短期异动机会。\n\n"
            f"【当前 CryptoPanic 最新情报（{len(news_items)} 条）】\n{news_ctx}\n\n"
            "⚠️ 强制任务：你必须从上述新闻中，选出「最可能在未来 4-12 小时发生明显异动」"
            "的 1 个核心标的，进行完整推演。\n"
            "禁止回答「市场不明朗」「建议等待」等回避性答案。哪怕是高风险机会也要分析。\n\n"
            "输出格式（严格按以下中文格式）：\n\n"
            "【精选标的】：SYMBOL\n"
            "【触发新闻】：（引用最相关的那条新闻标题）\n"
            "【异动逻辑】：（2-3句，解释为什么这条新闻会驱动价格）\n"
            "【胜率评估】：XX%  风险等级：低/中/高\n"
            "【入场区间】：$X.XX ~ $X.XX（说明最佳入场时机）\n"
            "【止损位】：$X.XX（-X%，被证伪的信号是什么）\n"
            "【止盈位1】：$X.XX（+X%）  【止盈位2】：$X.XX（+X%）\n"
            "【操作窗口】：预计在未来 X-X 小时内有效\n"
            "【风险提示】：（1句，最大的做错场景）\n"
        )

        resp = model.generate_content(prompt)
        result = resp.text.strip()
        print(f"  [Gemini] 新闻精选推演完成")
        return result

    except Exception as e:
        print(f"  [WARN] Gemini 新闻精选失败: {e}")
        return ""


# ══════════════════════════════════════════════════════════════
# 巡检报告构建
# ══════════════════════════════════════════════════════════════
def build_patrol_report(
    proxy_ip      : str,
    class1        : list[dict],
    class2        : list[dict],
    class3        : dict,
    gainers       : list[dict],
    macro_state   : dict,
    trends_6h     : dict,
    patrol_social : list[dict],
    patrol_points : str,
    balance       : dict,
    next_patrol_bj: str,
    news_items        : list[dict] | None = None,
    news_analysis     : str               = "",
    news_score        : int               = 0,
    news_force_pick   : str               = "",
    shadow_stats      : dict | None       = None,
    macro_mkt         : dict | None       = None,
    geo_analysis      : str               = "",
    risk_recheck_block: str               = "",
    a_grade_block     : str               = "",   # V6.0 A 级信号板块
    confluence_block  : str               = "",   # V6.0 五轨仪表盘
    evo_block         : str               = "",   # V7.0 系统自进化板块
    regime_block      : str               = "",   # V10.0 市场机制板块
    liq_block         : str               = "",   # V10.0 清算热力图板块
) -> str:
    now_utc = datetime.now(timezone.utc)
    now_bj  = now_utc + WITA
    ts = (f"🕐 {now_bj.strftime('%Y-%m-%d %H:%M')} 北京时间  "
          f"({now_utc.strftime('%H:%M')} UTC)")

    # ── 大盘体感（6h趋势） ─────────────────────────────────────
    def trend_line(sym: str, ticker: dict, t6: dict) -> str:
        p6  = t6.get("pct_6h")
        p24 = ticker["pct"]
        arr = _arrow(p6 if p6 is not None else p24)
        if p6 is not None:
            return (f"  {sym:<5} 6h <code>{p6:+.2f}%</code>  "
                    f"24h <code>{p24:+.2f}%</code>  "
                    f"现价 <code>{_fmt(ticker['price'])}</code>  {arr}\n")
        else:
            return (f"  {sym:<5} 6h <i>N/A</i>  "
                    f"24h <code>{p24:+.2f}%</code>  "
                    f"现价 <code>{_fmt(ticker['price'])}</code>  {arr}\n")

    c1_by_sym = {t["symbol"]: t for t in class1}
    feel_block = ""
    for sym in ("BTC", "ETH", "SOL"):
        feel_block += trend_line(sym, c1_by_sym.get(sym, {"pct":0,"price":0}),
                                 trends_6h.get(sym, {}))

    # ── 宏观共振分析 ───────────────────────────────────────────
    gold_sym  = class3.get("symbol", "XAUT")
    gold_pct  = class3.get("pct", 0)
    stock_avg = macro_state["stock_avg_pct"]
    avail_c2  = [x for x in class2 if x.get("available") and x["price"] > 0]

    def _bull_bear(pct: float) -> str:
        if pct >  2: return "多头强势 ↑↑"
        if pct >  0: return "偏多 ↑"
        if pct > -2: return "偏空 ↓"
        return "空头弱势 ↓↓"

    macro_block = (
        f"  QQQ/美股指数：<code>{_sign(stock_avg)}{stock_avg:.2f}%</code>  "
        f"{_bull_bear(stock_avg)}\n"
    )
    for t in avail_c2:
        macro_block += (f"  {t['symbol']}：<code>{_sign(t['pct'])}{t['pct']:.2f}%</code>  "
                        f"{_bull_bear(t['pct'])}\n")
    macro_block += (
        f"  {gold_sym}（黄金）：<code>{_sign(gold_pct)}{gold_pct:.2f}%</code>  "
        f"{_bull_bear(gold_pct)}\n"
    )

    # 共振结论
    res = macro_state["is_resonance"]
    if res:
        resonance_conclusion = "⚡ <b>多空共振：黄金+BTC同向上涨，美股稳健 → 偏多格局</b>"
    elif macro_state["gold_pct"] < -1 and macro_state["btc_pct"] < -1:
        resonance_conclusion = "🔻 <b>多空共振：黄金+BTC同跌 → 避险情绪升温，偏空格局</b>"
    else:
        resonance_conclusion = "😴 <b>大势中性：各资产方向分歧，暂无明确共振信号</b>"

    # ── 猎场搜寻（潜伏区） ─────────────────────────────────────
    ambush = [c for c in patrol_social if c.get("in_ambush")]
    if ambush:
        hunt_block = ""
        for c in ambush:
            hunt_block += (
                f"  🎯 <b>{c['symbol']}</b>  "
                f"涨幅 <code>{c['pct']:+.2f}%</code>  "
                f"Vol <code>{_vol(c['volume_usd'])}</code>\n"
                f"     AltRank <code>#{c['alt_rank']}</code>  "
                f"Sentiment <code>{c['sentiment']:.1f}</code>  "
                f"SocDom <code>{c['social_dominance']:.2f}%</code>\n"
            )
    elif patrol_social:
        hunt_block = "  当前涨幅榜 Top10 均不在潜伏区（AltRank ≥ 30 或 Sentiment ≤ 0）\n"
    else:
        hunt_block = "  LunarCrush 扫描未运行（LUNAR_KEY 未设置或暂时不可用）\n"

    # ── 点位方案（对 Gemini 原始输出做 HTML 转义，防止破坏消息格式）
    if patrol_points:
        safe_points = _html.escape(patrol_points)
        points_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📐 <b>点位方案（强制输出 · ≥75%胜率门槛 · Gemini生成）</b>\n"
            f"<pre>{safe_points}</pre>\n"
        )
    else:
        points_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📐 <b>点位方案</b>  LunarCrush 无候选数据，暂跳过\n"
        )

    # ── 新闻精选推演板块 ───────────────────────────────────────
    if news_force_pick:
        safe_pick = _html.escape(news_force_pick)
        news_pick_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🔬 <b>【新闻精选推演】Gemini 强制选出最可能异动标的</b>\n"
            f"<pre>{safe_pick}</pre>\n"
        )
    else:
        news_pick_block = ""

    # ── 突发情报解读板块 ───────────────────────────────────────
    news_block = ""
    if news_items:
        # 标题列表（最多 5 条，转义 HTML 特殊字符）
        headline_lines = ""
        for i, n in enumerate(news_items[:5], 1):
            tag = "⚠️" if n["is_important"] else "🔥"
            cur = f"[{'/'.join(n['currencies'][:2])}] " if n["currencies"] else ""
            headline_lines += (
                f"  {tag} {cur}"
                f"<a href=\"{n['url']}\">{_html.escape(n['title'][:60])}"
                f"{'…' if len(n['title'])>60 else ''}</a>\n"
            )

        if news_analysis:
            score_badge = "🚨 Critical" if news_score >= NEWS_CRITICAL else "📋 常规"
            safe_analysis = _html.escape(news_analysis)
            analysis_block = (
                f"\n{score_badge}  <b>影响评分 <code>{news_score}/100</code></b>\n"
                f"<pre>{safe_analysis}</pre>\n"
            )
        else:
            analysis_block = "\n  <i>Gemini 解读：GEMINI_KEY 未配置或分析失败</i>\n"

        news_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📡 <b>【突发情报解读】CryptoPanic · Gemini 作战分析</b>\n"
            f"{headline_lines}"
            f"{analysis_block}"
        )
    else:
        news_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📡 <b>【突发情报解读】</b>  "
            "暂无重要新闻（CRYPTOPANIC_KEY 未设置或当前无突发事件）\n"
        )

    # ── 影子战绩板块 ────────────────────────────────────────────
    if shadow_stats and shadow_stats.get("total", 0) > 0:
        s = shadow_stats
        wr_bar = "🟢" * int(s["win_rate"] / 20) + "⚪" * (5 - int(s["win_rate"] / 20))
        shadow_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📈 <b>【影子战绩】过去24h 虚拟胜率看板</b>\n"
            f"  信号总数：<code>{s['total']}</code>  "
            f"止盈：<code>{s['wins']}</code>  "
            f"止损：<code>{s['losses']}</code>  "
            f"超时：<code>{s['timeouts']}</code>\n"
            f"  胜率：{wr_bar} <b><code>{s['win_rate']:.1f}%</code></b>  "
            f"平均盈亏：<code>{s['avg_pnl']:+.2f}%</code>\n"
            f"  当前持仓（虚拟）：<code>{s['open_count']}</code> 条\n"
        )
    elif shadow_stats is not None:
        shadow_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📈 <b>【影子战绩】</b>  过去24h 暂无已结算信号，持续监控中\n"
            f"  当前开仓（虚拟）：<code>{shadow_stats.get('open_count', 0)}</code> 条\n"
        )
    else:
        shadow_block = ""

    # ── 系统状态（净值 + 持仓快照）─────────────────────────────
    if balance.get("available"):
        chg    = balance["change_pct"]
        chg_s  = f"{_sign(chg)}{chg:.2f}%"
        bal_line = (
            f"  账户净值：<code>{balance['total']:.2f} USDT</code>  "
            f"（初始 5000 USDT，<code>{chg_s}</code>）\n"
            f"  可用余额：<code>{balance['free']:.2f} USDT</code>  "
            f"未实现盈亏：<code>{balance['unrealized']:+.2f} USDT</code>\n"
        )
    else:
        bal_line = "  账户净值：<i>Binance Keys 未配置（初始 5000 USDT 基准）</i>\n"

    status_block = (
        f"  代理出口：<code>{proxy_ip}</code>  ✅ 德国住宅节点\n"
        f"{bal_line}"
        f"  下次巡检：<b>{next_patrol_bj}</b> 北京时间\n"
    )

    # ── V5.1 原油 + DXY + 三市相关性板块 ────────────────────────
    oil_block = ""
    if macro_mkt and macro_mkt.get("wti_ok"):
        wti_p   = macro_mkt["wti_price"]
        wti_pct = macro_mkt["wti_pct"]
        dxy_p   = macro_mkt["dxy_price"]
        dxy_pct = macro_mkt["dxy_pct"]
        btc_pct = macro_state.get("btc_pct", 0)

        # 三市相关性
        if wti_pct > 0 and btc_pct < 0:
            corr = "🔴 原油↑加密↓ — 资金流向能源，加密承压"
        elif wti_pct > 0 and btc_pct > 0:
            corr = "🟢 原油↑加密↑ — 风险偏好同步，流动性充裕"
        elif wti_pct < 0 and btc_pct > 0:
            corr = "🟡 原油↓加密↑ — 通缩预期缓解，科技/加密获益"
        else:
            corr = "⚫ 原油↓加密↓ — 全面避险，谨慎操作"

        dxy_note = ("💵 美元走强 → 加密承压" if dxy_pct > DXY_SURGE_THRES else
                    "💵 美元走弱 → 加密获益" if dxy_pct < -DXY_SURGE_THRES else
                    "💵 美元平稳")

        geo_badge = "  🚨 <b>地缘预警</b>" if macro_mkt.get("geo_alert") else (
                    "  🔄 <b>风险重测</b>" if macro_mkt.get("risk_recheck") else "")

        oil_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🛢 <b>【宏观猎场】原油 vs 美股 vs 加密</b>{geo_badge}\n"
            f"  WTI 原油：<code>${wti_p:.2f}</code>  "
            f"<code>{wti_pct:+.2f}%</code>  {_arrow(wti_pct)}\n"
        )
        if macro_mkt.get("dxy_ok"):
            oil_block += (
                f"  DXY 美元：<code>{dxy_p:.2f}</code>  "
                f"<code>{dxy_pct:+.2f}%</code>  {_arrow(dxy_pct)}\n"
            )
        oil_block += (
            f"  {corr}\n"
            f"  {dxy_note}\n"
        )
        if risk_recheck_block:
            import html as _html3
            oil_block += f"<pre>{_html3.escape(risk_recheck_block)}</pre>\n"
        if geo_analysis:
            import html as _html4
            oil_block += (
                f"  🌐 <b>Gemini 地缘分析</b>\n"
                f"  <pre>{_html4.escape(geo_analysis[:300])}</pre>\n"
            )

    return (
        "📊 <b>Sovereign Hunter V10.0 · 集成主权版 · 实战简报</b>\n"
        f"{ts}\n"
        f"{regime_block}"
        f"{a_grade_block}"
        f"{liq_block}"
        f"{confluence_block}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🌡️ <b>【大盘体感】BTC / ETH / SOL</b>\n"
        f"{feel_block}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔭 <b>【宏观共振】黄金 vs BTC vs 美股</b>\n"
        f"{macro_block}"
        f"{resonance_conclusion}\n"
        f"{oil_block}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🎯 <b>【猎场搜寻】AltRank≤30 · Top10</b>\n"
        f"{hunt_block}"
        f"{points_block}"
        f"{news_pick_block}"
        f"{shadow_block}"
        f"{news_block}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "⚙️ <b>【账户状态】</b>\n"
        f"{status_block}"
        f"{evo_block}"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🔗 <i>V10.0 集成主权版 · 精密分赛道 + 掠食者博弈 · 收割市场非理性</i>"
    )


# ══════════════════════════════════════════════════════════════
# V6.0 运行巡检（五轨研究 + 90% 硬关卡 + 静默等待协议）
# ══════════════════════════════════════════════════════════════
def run_patrol(proxy_ip: str, exchange: ccxt.binance) -> None:
    """
    V6.0 六小时定时巡检：
    ① 五轨研究路径独立评分
    ② 90% 胜率硬关卡过滤
    ③ 无 A 级信号 → 静默等待模式（极简 Telegram）
    ④ 有 A 级信号 → 全量实战简报 + 猎杀指令
    """
    # ── V10.1 熔断检查：日费用超限时降频运行 ──────────────────
    cb = _aut.check_circuit_breaker()
    if cb["tripped"]:
        msg = (
            f"⚡ <b>API 熔断器触发</b>\n"
            f"今日 Gemini 消耗: <b>${cb['spent_today']:.3f}</b> "
            f"（限额: ${cb['limit']:.2f}）\n"
            f"巡检将降至 <b>1小时</b> 间隔直至明日重置。"
        )
        print(f"  [CIRCUIT BREAKER] 熔断! 今日已耗 ${cb['spent_today']:.3f}")
        try:
            send_telegram(msg, parse_mode="HTML")
        except Exception:
            pass
        global PATROL_HOURS
        PATROL_HOURS = set(range(24))      # 每小时检查但不执行 Gemini

    print("  → 重新加载市场列表...")
    try:
        exchange.load_markets()
    except Exception as e:
        print(f"  [WARN] 市场重载失败，沿用缓存: {e}")

    markets = exchange.markets

    # ── 基础数据采集 ──────────────────────────────────────────
    print("\n  [V6] 数据采集：五猎场...")
    class1 = get_class1(exchange)
    class2 = get_class2(exchange, markets)
    class3 = get_class3(exchange, markets)
    # V10.1 Binance 市场调用计量（fetch_tickers=3轨 ≈ 3次，每轨 OHLCV ≈ 6次）
    _aut.record_binance_calls(market=15, trade=0)
    _aut.record_proxy_kb(kb=80 + 48)
    gainers, _ = get_class4(exchange)
    _, macro_state = check_macro_resonance(class1, class2, class3)

    # 6h 趋势
    trends_6h: dict[str, dict] = {}
    for sym_full, key in [("BTC/USDT:USDT", "BTC"),
                           ("ETH/USDT:USDT", "ETH"),
                           ("SOL/USDT:USDT", "SOL")]:
        trends_6h[key] = get_6h_trend(exchange, sym_full)

    # 宏观市场
    print("\n  [V6] 宏观市场扫描（WTI + DXY）...")
    macro_mkt = get_macro_market()
    macro_state.update({k: macro_mkt[k] for k in macro_mkt})

    # 新闻情报
    print("\n  [V6] 新闻情报采集...")
    news_items    = get_news_intel()
    news_score    = 0
    news_analysis = ""
    news_force_pick = ""
    if news_items:
        news_score, news_analysis = gemini_news_analysis(news_items)
        if news_score >= NEWS_CRITICAL:
            print("  [⚡狙击] 评分≥85，启动分级猎杀...")
            sniper_news_trigger(exchange, news_items, news_score, news_analysis)
        news_force_pick = gemini_force_news_pick(news_items)

    # 社交 Alpha
    print("\n  [V6] 社交 Alpha 扫描...")
    patrol_social = get_patrol_social(gainers[:10])

    # ── V6.0 动态因子权重（72h 学习）─────────────────────────
    print("\n  [V6] 加载 72h 动态因子权重...")
    weights = get_factor_weights_72h()
    if weights:
        top_w = sorted(weights.items(), key=lambda x: -x[1])[:3]
        print(f"    高权重因子: {[(f, w) for f, w in top_w]}")
    else:
        print("    权重库为空（初始均等 1.0）")

    # ── V7.0 MTF 三维周期审计（BTC 主链 + 最佳山寨）─────────
    print("\n  [V7] MTF 三维周期趋势审计 [15m/1h/4h]...")
    btc_mtf = get_mtf_alignment(exchange, "BTC/USDT:USDT")
    print(f"    BTC MTF: 15m={'✓' if btc_mtf['tf_15m'] else '✗'} "
          f"1h={'✓' if btc_mtf['tf_1h'] else '✗'} "
          f"4h={'✓' if btc_mtf['tf_4h'] else '✗'} "
          f"对齐={btc_mtf['aligned']}/3")
    best_alt_sym = (next((c for c in patrol_social if c.get("in_ambush")), {}
                    ).get("ccxt_symbol") or (gainers[0].get("ccxt_symbol") if gainers else None))
    alt_mtf = get_mtf_alignment(exchange, best_alt_sym) if best_alt_sym else None
    if alt_mtf:
        print(f"    ALT MTF ({best_alt_sym}): 对齐={alt_mtf['aligned']}/3")

    # ── V10.0 市场机制切换 ─────────────────────────────────────
    print("\n  [V10] 市场机制检测（战争/妖币猎杀/正常）...")
    regime = market_regime_switch(macro_mkt, class1, gainers)
    print(f"    当前机制: {regime['description']}")

    # ── V10.0 BTC 合约 OI + 资金费率 ───────────────────────────
    print("\n  [V10] BTC OI + 资金费率...")
    btc_oi   = get_open_interest("BTC/USDT:USDT")
    btc_fund = get_funding_rate("BTC/USDT:USDT")
    if btc_oi.get("available"):
        print(f"    BTC OI变化={btc_oi['oi_change_pct']:+.2f}%  "
              f"资金费率={btc_fund.get('rate',0):+.4f}%")

    # ── V10.0 山寨 RVOL 相对成交量 ─────────────────────────────
    print("\n  [V10] 山寨 RVOL 相对成交量...")
    alt_rvol: dict = {"available": False}
    if best_alt_sym:
        alt_rvol = get_rvol(exchange, best_alt_sym)
        if alt_rvol.get("available"):
            print(f"    {best_alt_sym} RVOL={alt_rvol['rvol']:.2f}x")

    # ── V10.0 避险情绪系数 ─────────────────────────────────────
    risk_coef = get_risk_aversion_coef(macro_mkt, news_items)
    print(f"\n  [V10] 避险情绪系数: {risk_coef:.2f}")

    # ── V10.0 清算热力图扫描 ───────────────────────────────────
    print("\n  [V10] 清算热力图扫描（爆仓密集区）...")
    liq_syms = ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"]
    if best_alt_sym and best_alt_sym not in liq_syms:
        liq_syms.append(best_alt_sym)
    # 构建当前价格字典
    price_snap = {x.get("ccxt_symbol", ""): x.get("price", 0)
                  for x in class1 if x.get("ccxt_symbol")}
    liq_results = liquidation_map_scan(liq_syms, price_snap)
    for lr in liq_results:
        danger_tag = "🔴 危险区" if lr["is_danger_zone"] else "🟡 低密度"
        hunt_tag   = f" → {lr['hunt_signal']}" if lr["hunt_signal"] else ""
        print(f"    {lr['raw']:12s} {danger_tag} 爆仓密度={lr['liq_density_usdt']:,.0f}USDT{hunt_tag}")

    # ── V10.0 巨鲸扫描 Whale Pulse（升级至 $100k）──────────────
    print("\n  [V10] 巨鲸扫描中（AggTrade $100k+ 过滤）...")
    whale_syms = ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"]
    if best_alt_sym and best_alt_sym not in whale_syms:
        whale_syms.append(best_alt_sym)
    whale_hits = scan_whale_pulse(whale_syms)
    print(f"    巨鲸信号命中: {len(whale_hits)} 个")
    # V10.1 OI/资金/RVOL/清算/鲸鱼 Binance 调用计量
    _aut.record_binance_calls(market=20, trade=0)
    _aut.record_proxy_kb(kb=15 * len(whale_syms) + 20)

    # ── V10.1 战略框架：EMA 趋势审计 ─────────────────────────
    print("\n  [V10.1] EMA 三线趋势审计（21/55/200 日线）...")
    ema_data = get_ema_alignment_daily(exchange, "BTC/USDT:USDT")

    # ── V10.1 战略框架：F&G 情绪熔断 ──────────────────────────
    print("\n  [V10.1] F&G 贪婪恐惧指数...")
    fgi = get_fear_greed_index()

    # F&G > 80 → 止盈审计 Telegram
    if fgi.get("available") and fgi["value"] > FGI_OVERBOUGHT_THRES:
        now_bj_str = (datetime.now(timezone.utc) + WITA).strftime("%H:%M")
        fgi_alert = (
            f"🤑 <b>F&G 极度贪婪止盈审计</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"恐惧贪婪指数：<b>{fgi['value']}</b>（{fgi['classification']}）\n"
            f"⚠️ 市场过度贪婪，多头风险上升\n"
            f"📋 建议：检查开仓止盈位，锁定 30-50% 利润\n"
            f"🔕 避免追高，等待回调信号\n"
            f"⏰ {now_bj_str} 北京时间 · V10.1 情绪熔断"
        )
        send_telegram(fgi_alert)
        print(f"  [V10.1-FGI] ✉️ 止盈审计已推送（FGI={fgi['value']}）")

    # ── V10.1 战略框架：资金费率杀手（48h 追踪）──────────────
    print("\n  [V10.1] 资金费率杀手（48h 连续过热检测）...")
    fr_killer = check_funding_rate_killer("BTC/USDT:USDT")

    # 资金费率连续过热 → 清算热力图追踪 + 预警
    if fr_killer.get("hot"):
        liq_hot_syms = ["BTC/USDT:USDT", "ETH/USDT:USDT"]
        liq_hot = liquidation_map_scan(liq_hot_syms, price_snap)
        danger_zones = [lr for lr in liq_hot if lr["is_danger_zone"]]
        now_bj_str = (datetime.now(timezone.utc) + WITA).strftime("%H:%M")
        fr_msg = (
            f"⚡ <b>资金费率杀手预警</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"BTC 资金费率连续 {fr_killer['consecutive_periods']} 个周期 "
            f"（≈{fr_killer['consecutive_periods']*8}h）> {FUNDING_HOT_THRESHOLD}%\n"
            f"当前费率：<code>{fr_killer['latest_rate']:+.4f}%</code>\n"
            f"🔥 多头过度挤压，清算踩踏风险激活！\n"
        )
        if danger_zones:
            fr_msg += f"🔴 发现 {len(danger_zones)} 个高密度爆仓区：\n"
            for dz in danger_zones[:3]:
                fr_msg += f"  • {dz['raw']} 密度={dz['liq_density_usdt']:,.0f}USDT\n"
        fr_msg += f"⏰ {now_bj_str} 北京时间 · V10.1 资金费率杀手"
        send_telegram(fr_msg)
        print(f"  [V10.1-FR杀手] ✉️ 多头踩踏预警已推送！")

    # ── V10.0 五轨独立评分（传入新参数）─────────────────────────
    print("\n  [V10] 五轨研究路径评分（集成战略版）...")
    t_main   = study_mainstream(class1, trends_6h, macro_mkt, weights,
                                mtf_data=btc_mtf, oi_data=btc_oi,
                                fund_data=btc_fund, regime=regime,
                                ema_data=ema_data, fgi=fgi)
    t_alts   = study_alts(patrol_social, news_items, gainers, weights,
                           mtf_data=alt_mtf, rvol_data=alt_rvol,
                           whale_hits=whale_hits, regime=regime)
    t_oil    = study_oil(macro_mkt, news_items, weights,
                         risk_coef=risk_coef, regime=regime)
    t_stocks = study_stocks(class2, macro_state, weights)
    t_gold   = study_gold(class3, macro_state, macro_mkt, weights,
                          news_items=news_items, risk_coef=risk_coef, regime=regime)
    all_tracks = [t_main, t_alts, t_oil, t_stocks, t_gold]

    # 巨鲸命中：提升对应赛道优先级分数（V10: $100k → +8分；$50k → +5分）
    for wh in whale_hits:
        whale_bonus = 8 if wh.get("usdt", 0) >= WHALE_SCORE_THRESHOLD else 5
        for t in all_tracks:
            if t.get("signal") == wh["symbol"] or (
               t["track"] == "mainstream" and wh["raw_sym"].startswith("BTC")):
                if wh["side"] == "BUY":
                    t["score"] = min(100, t["score"] + whale_bonus)
                    t["summary"] += f" 🐳[鲸买+{whale_bonus}]"

    for t in all_tracks:
        grade_badge = "🔴 A级" if t["grade"]=="A" else ("🟡 B级" if t["grade"]=="B" else "⚫ C级")
        print(f"    [{grade_badge}] {t['label']:16s} 因子{t['factors_met']}/{t['factors_total']} "
              f"加权分={t['score']:.0f}%  共振={'✅' if t['is_confluent'] else '✗'}")

    # ── V6.0 高共振过滤器（90% 硬关卡）──────────────────────
    a_grade_tracks = high_confluence_filter(all_tracks)
    print(f"\n  [V10] 高共振过滤结果：{len(a_grade_tracks)} 条 A 级信号 "
          f"（门槛：因子≥{CONFLUENCE_GATE} + 加权分≥{V6_WIN_RATE_GATE}）")

    # ── 地缘政治预警（WTI 暴涨 → 独立推送）──────────────────
    geo_analysis = ""
    if macro_mkt.get("wti_ok"):
        geo_analysis = gemini_geopolitical_audit(
            macro_mkt["wti_pct"], macro_mkt["dxy_pct"], news_items)

    if macro_mkt.get("geo_alert"):
        wti_p, wti_pct, dxy_pct = (macro_mkt["wti_price"],
                                    macro_mkt["wti_pct"], macro_mkt["dxy_pct"])
        now_bj_str = (datetime.now(timezone.utc) + WITA).strftime("%Y-%m-%d %H:%M")
        geo_alert_msg = (
            f"⚠️ <b>宏观环境突变 — 地缘政治预警</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🛢 WTI 原油：<code>${wti_p:.2f}</code>  "
            f"<b><code>{wti_pct:+.2f}%</code></b>  🔥 地缘暴涨\n"
            f"💵 DXY 美元：<code>{dxy_pct:+.2f}%</code>\n"
            f"⏰ {now_bj_str} 北京时间\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🚨 <b>建议止盈/平仓高杠杆加密货币仓位，切换至避险/能源赛道。</b>\n"
        )
        if geo_analysis:
            import html as _html2
            geo_alert_msg += (
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🌐 <b>Gemini 地缘分析</b>\n"
                f"<pre>{_html2.escape(geo_analysis)}</pre>\n"
            )
        geo_alert_msg += "🔗 <i>V6.0 全资产阿尔法 · 宏观收割机</i>"
        send_telegram(geo_alert_msg)

    # ── 风险重测板块 ──────────────────────────────────────────
    risk_recheck_block = ""
    if macro_mkt.get("risk_recheck") and not macro_mkt.get("geo_alert"):
        risk_recheck_block = _crypto_risk_recheck(class1, macro_mkt)

    # ── 账户余额 + 影子战绩结算 ──────────────────────────────
    balance = get_account_balance()
    now_bj      = datetime.now(timezone.utc) + WITA
    patrol_hrs  = sorted(PATROL_HOURS)
    next_hour   = next((h for h in patrol_hrs if h > now_bj.hour), patrol_hrs[0])
    next_bj_str = f"{next_hour:02d}:00"

    print("\n  [影子] 影子战绩结算...")
    settled_n = check_shadow_trades(exchange)
    shadow_stats = get_shadow_stats(hours=24)
    print(f"    24h 胜率 {shadow_stats['win_rate']:.1f}%  平均盈亏 {shadow_stats['avg_pnl']:+.2f}%")

    # ══════════════════════════════════════════════════════════
    # V6.0 静默等待协议：无 A 级信号 → 极简报告
    # ══════════════════════════════════════════════════════════
    if not a_grade_tracks:
        print("\n  [V7] 无 A 级信号 → 静默等待模式，推送极简简报")
        now_bj_ts = now_bj.strftime("%Y-%m-%d %H:%M")

        # Gemini 点位方案（静默模式下省略）
        patrol_points = ""

        # V7.0 自进化板块（静默模式也追加）
        quiet_evo = ""
        qh, qm = now_bj.hour, now_bj.minute
        if (qh == 0 and qm < 30) or (qh == 8 and 25 <= qm <= 35):
            quiet_evo = build_self_evolution_report()

        # V7.0 巨鲸摘要（静默模式）
        quiet_whale = ""
        if whale_hits:
            quiet_whale = (
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🐳 巨鲸动态：{len(whale_hits)} 个标的出现大单 "
                f"({', '.join(w['raw_sym'][:6] for w in whale_hits[:3])})\n"
            )

        quiet_regime_line = regime['description'] if regime else "正常模式"
        quiet_report = (
            f"📊 <b>Sovereign Hunter V10.0 · 集成主权版 · 实战简报</b>\n"
            f"🕐 {now_bj_ts} 北京时间\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🧠 <b>市场机制：</b>{quiet_regime_line}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"😶 <b>当前全市场处于低胜率噪音区，系统保持空仓潜伏。</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📉 <b>五轨胜率仪表盘</b>（90% 关卡未达标）\n"
            f"{build_confluence_summary(all_tracks)}"
            f"{quiet_whale}"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        )
        if shadow_stats and shadow_stats.get("total", 0) > 0:
            s = shadow_stats
            quiet_report += (
                f"📈 影子战绩 24h：胜率 <code>{s['win_rate']:.1f}%</code>  "
                f"盈亏 <code>{s['avg_pnl']:+.2f}%</code>  "
                f"信号 <code>{s['total']}</code> 条\n"
            )
        quiet_report += (
            f"{quiet_evo}"
            f"⏰ 下次巡检：<b>{next_bj_str}</b> 北京时间\n"
            f"🔗 <i>V10.0 集成主权版 · 冷酷等待，等猎物自投罗网</i>"
        )
        send_telegram(quiet_report)
        print("  ✅ 巡检完成（静默模式）")
        return

    # ══════════════════════════════════════════════════════════
    # V6.0 有 A 级信号 → 全量实战简报
    # ══════════════════════════════════════════════════════════
    print(f"\n  [V6] 检测到 {len(a_grade_tracks)} 条 A 级信号！生成全量实战简报...")

    # Gemini 点位方案（仅在有 A 级信号时运行）
    patrol_points = ""
    if patrol_social:
        patrol_points = gemini_patrol_audit(
            trends_6h, class3.get("pct", 0),
            macro_state["stock_avg_pct"], patrol_social,
        )

    # ── V7.0 VAS 动态仓位计算（为每条 A 级信号分配本金）─────
    vas_block = ""
    if a_grade_tracks:
        vas_lines = ["━━━━━━━━━━━━━━━━━━━━━━━━━━\n",
                     "💰 <b>【V7.0 VAS 动态仓位引擎】</b>  凯利公式优化\n"]
        for t in a_grade_tracks:
            vas = position_sizer(t["score"], shadow_stats)
            vas_lines.append(
                f"  📌 <b>{t['label']}</b>：{vas['label']}  "
                f"≈ <code>${vas['usdt_amount']:.0f} USDT</code>  "
                f"凯利系数 <code>{vas['kelly_fraction']:.2f}</code>\n"
            )
        vas_block = "".join(vas_lines)

    # ── V7.0 巨鲸扫描报告 ─────────────────────────────────
    whale_block = ""
    if whale_hits:
        wlines = ["━━━━━━━━━━━━━━━━━━━━━━━━━━\n",
                  f"🐳 <b>【V7.0 巨鲸脉冲】检测到 {len(whale_hits)} 条大单</b>\n"]
        for wh in whale_hits:
            wlines.append(
                f"  {'📗 鲸买' if wh['side']=='BUY' else '📕 鲸卖'} "
                f"<code>{wh['raw_sym']}</code>  "
                f"买{wh['buy_vol']:.0f}k / 卖{wh['sell_vol']:.0f}k USDT  "
                f"({wh['count']}笔)\n"
            )
        whale_block = "".join(wlines)

    # 构建 A 级信号板块
    a_grade_block = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🔴 <b>【A 级猎杀信号】高共振确认（{len(a_grade_tracks)} 赛道达标）</b>\n"
    )
    for t in a_grade_tracks:
        a_grade_block += (
            f"  ✅ <b>{t['label']}</b>  加权分 <code>{t['score']:.0f}%</code>  "
            f"因子 {t['factors_met']}/{t['factors_total']}\n"
            f"    {t['summary']}\n"
        )
    a_grade_block += vas_block + whale_block

    confluence_block = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📊 <b>【五轨胜率仪表盘】</b>\n"
        f"{build_confluence_summary(all_tracks)}"
    )

    # ── V7.0 自进化板块（00:00 / 08:30 巡检追加）─────────
    evo_block = ""
    now_bj_h = now_bj.hour
    now_bj_m = now_bj.minute
    if (now_bj_h == 0 and now_bj_m < 30) or (now_bj_h == 8 and 25 <= now_bj_m <= 35):
        print("  [V7] 注入系统自进化报告板块...")
        evo_block = build_self_evolution_report()

    # ── V10.0 机制状态板块 ──────────────────────────────────
    regime_block = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🧠 <b>【V10.0 市场机制】</b>  {regime['description']}\n"
    )
    if btc_oi.get("available"):
        regime_block += (
            f"  📊 BTC OI变化：<code>{btc_oi['oi_change_pct']:+.2f}%</code>  "
            f"资金费率：<code>{btc_fund.get('rate',0):+.4f}%</code>  "
            f"避险系数：<code>{risk_coef:.2f}</code>\n"
        )

    # ── V10.0 清算热力图板块 ──────────────────────────────────
    liq_block = ""
    danger_zones = [lr for lr in liq_results if lr["is_danger_zone"]]
    hunt_signals  = [lr for lr in liq_results if lr.get("hunt_signal")]
    if hunt_signals:
        liq_lines = ["━━━━━━━━━━━━━━━━━━━━━━━━━━\n",
                     f"💥 <b>【V10.0 清算热力图 — 反向狩猎信号】</b>\n"]
        for lr in hunt_signals:
            liq_lines.append(
                f"  🎯 <code>{lr['raw']}</code>  "
                f"爆仓区: <code>${lr['nearest_liq_zone']:,.2f}</code>  "
                f"密度: <code>{lr['liq_density_usdt']/1e3:.0f}k</code>USDT\n"
                f"    ⚡ <b>{lr['hunt_signal']}</b>\n"
            )
        liq_block = "".join(liq_lines)
    elif danger_zones:
        liq_block = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <b>【清算热力图】</b>  发现 {len(danger_zones)} 个密集爆仓区，保持观察\n"
        )

    report = build_patrol_report(
        proxy_ip, class1, class2, class3, gainers,
        macro_state, trends_6h, patrol_social,
        patrol_points, balance, next_bj_str,
        news_items=news_items,
        news_analysis=news_analysis,
        news_score=news_score,
        news_force_pick=news_force_pick,
        shadow_stats=shadow_stats,
        macro_mkt=macro_mkt,
        geo_analysis=geo_analysis,
        risk_recheck_block=risk_recheck_block,
        a_grade_block=a_grade_block,
        confluence_block=confluence_block,
        evo_block=evo_block,
        regime_block=regime_block,
        liq_block=liq_block,
    )
    send_telegram(report)
    print("  ✅ 巡检完成（A 级信号模式）")


# ══════════════════════════════════════════════════════════════
# 单次完整采集 + 推送（核心流程）
# ══════════════════════════════════════════════════════════════
def run_once(proxy_ip: str, exchange: ccxt.binance) -> None:
    markets = exchange.markets

    # ── 类1 ──────────────────────────────────────────────────
    print("\n[1] 类1 压舱石...")
    class1 = get_class1(exchange)

    # ── 类2 ──────────────────────────────────────────────────
    print("\n[2] 类2 美股科技代币...")
    class2 = get_class2(exchange, markets)

    # ── 类3 ──────────────────────────────────────────────────
    print("\n[3] 类3 贵金属（黄金）...")
    class3 = get_class3(exchange, markets)

    # ── 类4 ──────────────────────────────────────────────────
    print("\n[4] 类4 热点猎场（流动性过滤）...")
    gainers, losers = get_class4(exchange)
    if gainers:
        print("  涨幅 Top3:", [(g["symbol"], f"{g['pct']:.2f}%") for g in gainers[:3]])

    # ── 宏观共振 ──────────────────────────────────────────────
    print("\n[5] 宏观共振判断...")
    is_resonance, macro_state = check_macro_resonance(class1, class2, class3)

    # ── 社交 Alpha（只在共振时扫描，节省 API 配额）──────────
    social_items: list[dict] = []
    if is_resonance and gainers:
        print("\n[6] Social Alpha 扫描（共振激活）...")
        social_items = get_social_alpha(gainers[:3])
    else:
        print("\n[6] Social Alpha：跳过（宏观共振未激活）")

    alpha_coins = [x for x in social_items if x.get("is_alpha")]

    # ── Gemini 深度审计（满足完整共振条件才触发）────────────
    score       = 0
    gemini_text = ""
    trade_sig   = ""

    if is_resonance and alpha_coins:
        print("\n[7] Gemini 宏观深度审计...")
        score, gemini_text = gemini_macro_audit(macro_state, alpha_coins)

        if score >= SCORE_AUTO:
            print(f"\n[8] 评分 {score} ≥ {SCORE_AUTO}，生成自动交易信号...")
            trade_sig = auto_trade_signal(alpha_coins[0], score)
        elif score >= SCORE_ALERT:
            print(f"\n[8] 评分 {score}，高价值潜伏机会")
        else:
            print(f"\n[8] 评分 {score} < {SCORE_ALERT}，不发出信号")
    else:
        print("\n[7/8] Gemini 审计：跳过（条件未满足）")

    # ── 构建 + 推送 ───────────────────────────────────────────
    print("\n[9] 推送《猎场日报》...")
    report = build_daily_report(
        proxy_ip, class1, class2, class3,
        gainers, losers, macro_state,
        social_items, score, gemini_text, trade_sig,
    )
    send_telegram(report)

    print("\n✅ 本次播报完成")


# ══════════════════════════════════════════════════════════════
# 主入口（支持 --now 立即执行 / 默认调度模式）
# ══════════════════════════════════════════════════════════════
def _next_patrol_str(now_bj_hour: int) -> str:
    """返回下一个巡检时间点的字符串，例如 '18:00'。"""
    ordered = sorted(PATROL_HOURS)
    nxt     = next((h for h in ordered if h > now_bj_hour), ordered[0])
    return f"{nxt:02d}:00"


def main():
    parser = argparse.ArgumentParser(description="Sovereign Hunter V5.0: Iron Law Executor")
    parser.add_argument("--now",    action="store_true", help="立即执行一次日报")
    parser.add_argument("--patrol", action="store_true", help="立即执行一次巡检")
    parser.add_argument("--test-news", action="store_true", help="仅执行新闻雷达自检")
    args = parser.parse_args()

    print("═" * 62)
    print("  Sovereign Hunter V10.1: 集成战略版 Iron Law Executor")
    print("  EMA三线门控 · F&G情绪熔断 · 资金费率杀手 · 止损锁定 · 价格哨兵")
    print("  猎杀指令仅在评分≥90时弹出 · 5%亏损守卫自动休眠")
    print("═" * 62)

    # ── V5.0 健康检查服务器（Replit Deployment 必需，后台运行）──
    # 当 BOT_MODE=subprocess 时由宿主进程（Node.js）负责健康检查，跳过本地端口绑定
    if os.environ.get("BOT_MODE") != "subprocess":
        start_health_server()

    # ── 代理 + 交易所初始化（启动时做一次）───────────────────
    print("\n[A] 验证住宅代理...")
    proxy_ip = verify_proxy()

    print("\n[B] 初始化 ccxt Binance 合约（最多重试 5 次）...")
    exchange = make_exchange()
    for _attempt in range(1, 6):
        try:
            exchange.load_markets()
            print(f"  [OK] 市场加载完成，共 {len(exchange.markets)} 个交易对")
            break
        except Exception as e:
            print(f"  [WARN] 市场加载失败（第{_attempt}次）: {e}")
            if _attempt >= 5:
                print("  [FATAL] 连续 5 次市场加载失败，等待 120 秒后重试整个初始化...")
                time.sleep(120)
                # 重置 exchange 对象重试
                exchange = make_exchange()
                for _r in range(1, 6):
                    try:
                        exchange.load_markets()
                        print(f"  [OK] 二轮加载成功，共 {len(exchange.markets)} 个交易对")
                        break
                    except Exception as e2:
                        print(f"  [WARN] 二轮加载失败（第{_r}次）: {e2}")
                        if _r >= 5:
                            print("  [FATAL] 二轮仍失败，系统退出")
                            sys.exit(1)
                        time.sleep(30 * _r)
                break
            time.sleep(10 * _attempt)   # 10s / 20s / 30s / 40s 退避

    # ── 仅测试新闻雷达 ────────────────────────────────────────
    if args.test_news:
        print("\n[--test-news] 执行新闻雷达自检...")
        test_news_sensor()
        return

    # ── 立即执行模式 ──────────────────────────────────────────
    if args.now:
        print("\n[--now] 立即执行猎场日报...\n")
        run_once(proxy_ip, exchange)
        return

    if args.patrol:
        print("\n[--patrol] 立即执行 6h 巡检...\n")
        run_patrol(proxy_ip, exchange)
        return

    # ── 正式调度模式：启动前执行新闻雷达自检（静默）─────────────
    print("\n[C] 新闻雷达自检（CryptoPanic v2）...")
    test_news_sensor()

    # ── 调度信息 ──────────────────────────────────────────────
    patrol_hours_fmt = " / ".join(f"{h:02d}:00" for h in sorted(PATROL_HOURS))
    print(f"\n[调度] V5.0 铁律执行官已就绪：")
    print(f"  📊 【实战简报】→ {patrol_hours_fmt} 北京时间（6h巡检）")
    print(f"  🚨 【猎杀指令】→ 评分≥{HUNT_SCORE} + 复查通过 立即触发")
    print(f"  📈 【影子战绩】→ 每小时后台结算，每6h简报中展示")
    print(f"  ⛔ 【亏损守卫】→ 今日亏损≥{DAILY_LOSS_LIMIT}U 自动休眠")
    print(f"  提示：--patrol 立即简报 / --now 完整日报 / --test-news 雷达自检\n")

    last_patrol_key   = None
    last_daily_date   = None
    last_shadow_hour  = None   # (date, hour) 防重复影子结算 + 心跳
    last_hb_hour      = None   # (date, hour) 防重复心跳写入
    last_janitor_key  = None   # (date, hour, 30min_slot) 清道夫协议防重复

    # ── V10.1 战略心跳：哨兵状态 ─────────────────────────────
    _sentinel_prices  : dict  = {}    # {symbol: last_known_price}
    _last_price_ts    : float = 0.0   # 上次价格轮询时间戳
    _last_liq_ts      : float = 0.0   # 上次清算扫描时间戳
    _last_sentinel_ts : float = 0.0   # 上次哨兵触发时间戳（冷却用）

    now_bj = datetime.now(timezone.utc) + WITA
    print(f"  ⏰ 下次实战简报：{_next_patrol_str(now_bj.hour)} 北京时间")
    write_heartbeat("STARTUP", f"代理={proxy_ip}")

    _api_err_count = 0

    # ════════════════════════════════════════════
    # 主调度循环（Anti-Crash 外壳：任何异常均被捕获，系统不退出）
    # ════════════════════════════════════════════
    while True:
        try:
            now_utc   = datetime.now(timezone.utc)
            now_bj    = now_utc + WITA
            today_bj  = now_bj.date()
            h         = now_bj.hour
            m         = now_bj.minute

            # ── 每小时心跳写入 logs.txt（健康检测，不推 Telegram）──
            hb_key = (today_bj, h)
            if last_hb_hour != hb_key:
                try:
                    ss  = get_shadow_stats(hours=24)
                    write_heartbeat(
                        "RUNNING",
                        f"24h胜率={ss['win_rate']:.1f}% 开仓={ss['open_count']}",
                    )
                except Exception:
                    write_heartbeat("RUNNING")
                last_hb_hour = hb_key

            # ── 每小时影子战绩后台结算（静默，不推 Telegram）──────
            shadow_hour_key = (today_bj, h)
            if last_shadow_hour != shadow_hour_key:
                try:
                    settled = check_shadow_trades(exchange)
                    if settled:
                        print(f"  [影子] {now_bj.strftime('%H:%M')} BJ — 结算 {settled} 条虚拟订单")
                except Exception as e:
                    print(f"  [WARN] 影子结算失败: {e}")
                last_shadow_hour = shadow_hour_key

            # ── V7.0 清道夫协议：每 30 分钟持仓重测 ─────────────
            janitor_slot   = m // JANITOR_INTERVAL_MIN    # 0 或 1（每小时2次）
            janitor_key    = (today_bj, h, janitor_slot)
            if last_janitor_key != janitor_key:
                try:
                    run_janitor(exchange, proxy_ip)
                except Exception as je:
                    print(f"  [WARN] 清道夫协议异常: {je}")
                last_janitor_key = janitor_key

            # ── V10.1 战略心跳：价格哨兵（每 5 分钟）────────────
            _now_ts = time.time()
            if _now_ts - _last_price_ts >= PRICE_POLLING_INTERVAL:
                _last_price_ts = _now_ts
                try:
                    _sentinel_syms = ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"]
                    _sentinel_fired = False
                    for _ssym in _sentinel_syms:
                        try:
                            _stk    = exchange.fetch_ticker(_ssym)
                            _sprice = _stk.get("last") or 0.0
                            if _ssym in _sentinel_prices and _sprice > 0:
                                _move = abs(_sprice - _sentinel_prices[_ssym]) / _sentinel_prices[_ssym] * 100
                                if (_move >= SENTINEL_PRICE_MOVE
                                        and _now_ts - _last_sentinel_ts >= SENTINEL_COOLDOWN_S
                                        and not _sentinel_fired):
                                    print(f"  [⚡哨兵] {_ssym} 异动 {_move:+.1f}% "
                                          f"（>{SENTINEL_PRICE_MOVE}%） → 立即触发全量审计！")
                                    write_heartbeat("SENTINEL_PRICE", f"{_ssym} {_move:+.1f}%")
                                    _last_sentinel_ts = _now_ts
                                    _sentinel_fired   = True
                                    run_patrol(proxy_ip, exchange)
                            _sentinel_prices[_ssym] = _sprice
                        except Exception:
                            pass

                    # 巨鲸哨兵：检查最新 AggTrade 是否出现 > $200k 大单
                    if not _sentinel_fired:
                        _whale_check = scan_whale_pulse(["BTC/USDT:USDT"])
                        for _wh in _whale_check:
                            if (_wh.get("usdt_vol", 0) >= SENTINEL_WHALE_USDT
                                    and _now_ts - _last_sentinel_ts >= SENTINEL_COOLDOWN_S):
                                print(f"  [⚡哨兵] 巨鲸单 ${_wh['usdt_vol']:,.0f}"
                                      f"（>${SENTINEL_WHALE_USDT/1000:.0f}k）→ 立即触发全量审计！")
                                write_heartbeat("SENTINEL_WHALE", f"${_wh['usdt_vol']:,.0f}")
                                _last_sentinel_ts = _now_ts
                                run_patrol(proxy_ip, exchange)
                                break
                except Exception as _se:
                    print(f"  [WARN] 价格哨兵轮询异常: {_se}")

            # ── 今日亏损守卫──────────────────────────────────────
            is_safe, today_pnl = daily_loss_guard()
            if not is_safe:
                print(f"  [⛔守卫] {now_bj.strftime('%H:%M')} 今日亏损 {today_pnl:.1f}U ≥ {DAILY_LOSS_LIMIT}U，系统进入休眠")
                write_heartbeat("LOSS_GUARD", f"今日亏损={today_pnl:.1f}U")
                time.sleep(3600)
                continue

            # ── 6h 实战简报（唯一定时 Telegram 消息）─────────────
            patrol_key = (today_bj, h)
            if (h in PATROL_HOURS and m < 5 and last_patrol_key != patrol_key):
                print(f"\n[实战简报] {now_bj.strftime('%H:%M')} BJ — 触发6h实战简报")
                try:
                    run_patrol(proxy_ip, exchange)
                    _api_err_count = 0
                except requests.exceptions.ProxyError as e:
                    _api_err_count += 1
                    print(f"[ERROR] 代理错误 (第{_api_err_count}次): {e}")
                    write_heartbeat("PROXY_ERR", str(e)[:80])
                    if _api_err_count >= 3:
                        print("  [流量保护] 连续失败 3 次，休眠 10 分钟...")
                        time.sleep(600)
                        _api_err_count = 0
                except Exception as e:
                    print(f"[ERROR] 实战简报异常: {e}")
                    write_heartbeat("PATROL_ERR", str(e)[:80])
                last_patrol_key = patrol_key
                print(f"  ⏰ 下次实战简报：{_next_patrol_str(h)} 北京时间")

            # ── 16:00 若不在 PATROL_HOURS，单独触发一次简报 ──────
            if (h == DAILY_HOUR and m < 5
                    and last_daily_date != today_bj
                    and h not in PATROL_HOURS):
                print(f"\n[日报] {now_bj.strftime('%H:%M')} BJ — 16:00 独立简报")
                try:
                    run_patrol(proxy_ip, exchange)
                except Exception as e:
                    print(f"[ERROR] 日报异常: {e}")
                    write_heartbeat("DAILY_ERR", str(e)[:80])
                last_daily_date = today_bj

        except Exception as outer_e:
            # ── 最外层防崩壳：捕获一切未预料异常，记录后继续运行 ─
            print(f"[FATAL] 主循环捕获未处理异常: {outer_e}")
            write_heartbeat("LOOP_ERR", str(outer_e)[:120])
            time.sleep(30)    # 短暂等待后继续，不退出

        time.sleep(60)


if __name__ == "__main__":
    main()
