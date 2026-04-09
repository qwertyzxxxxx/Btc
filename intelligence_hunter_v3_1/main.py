"""
╔══════════════════════════════════════════════════════════════════╗
║      Intelligence Hunter V3.1 : Logic Master                    ║
║      Tiered Monitoring  ·  Reasoning Brain  ·  Sovereign Exec   ║
╚══════════════════════════════════════════════════════════════════╝

模块清单
────────
  Config            全局参数、密钥、市场锚点
  SentinelLayer     WebSocket 哨兵层（触发条件检测）
  IntelFetcher      情报层（LunarCrush + 新闻，按需拉取）
  ReasoningBrain    Gemini 思维链推演（看多理由 / 风险点 / 操作建议）
  SovereignExec     主权执行（全自动狙击 / 深度逻辑简报）
  RiskGuard         风控熔断
  Notifier          Telegram 通知
  Main              启动入口与事件驱动主循环

触发机制（分层）
────────────────
  Sentinel ─── 价格突破 24h 高点
            └─ 5 分钟内波动率 > 1%
                  ↓ 任一满足
             IntelFetcher 按需抓取情报
                  ↓
             ReasoningBrain 思维链评分
                  ↓
  score > 92  →  SovereignExec.sniper_fire()
  score > 75  →  SovereignExec.intel_report()

启动方式
────────
  python main.py
"""

import os
import time
import json
import queue
import logging
import threading
import asyncio
from collections import deque
from datetime import datetime, timezone

import requests
import pandas as pd
from ta.momentum import RSIIndicator

from binance.client import Client
from binance.exceptions import BinanceAPIException
import websocket

import google.generativeai as genai

from telegram import Bot


# ──────────────────────────────────────────────────────────────────
# 日志
# ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [%(levelname)-8s]  %(name)-22s │ %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("IHV3.1")


# ══════════════════════════════════════════════════════════════════
# 1. CONFIG — 全局参数 & 市场锚点
# ══════════════════════════════════════════════════════════════════
class Config:
    # ── 密钥（严格从环境变量读取）────────────────────────────────
    BINANCE_KEY    = os.environ["BINANCE_KEY"]
    BINANCE_SECRET = os.environ["BINANCE_SECRET"]
    LUNAR_KEY      = os.environ["LUNAR_KEY"]
    GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
    TG_BOT_TOKEN   = os.environ["TELEGRAM_BOT_TOKEN"]
    TG_CHAT_ID     = os.environ["TELEGRAM_CHAT_ID"]

    # ── 监控标的 ──────────────────────────────────────────────────
    SYMBOLS = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT",
        "TAOUSDT", "POLYXUSDT", "XAUTUSDT", "QQQUSDT",
    ]

    # ── 4月9日行情锚点 ────────────────────────────────────────────
    MARKET_ANCHORS = {
        "QQQUSDT" : {"resistance": 615.0,   "note": "QQQ 阻力位"},
        "BTCUSDT" : {"support":    72000.0,  "note": "BTC 支撑位"},
        "TAOUSDT" : {"breakout":   350.0,    "note": "TAO 突破位"},
    }
    QQQ_PRICE_KEY = "QQQUSDT"   # 用于联动风险分析

    # ── 资金参数 ──────────────────────────────────────────────────
    INITIAL_CAPITAL = 5000.0
    POSITION_RATIO  = 0.10       # 10% 权益作保证金
    LEVERAGE        = 5
    STOP_LOSS_PCT   = 0.015      # 1.5% 止损
    CIRCUIT_BREAKER = 4500.0

    # ── AI 阈值 ───────────────────────────────────────────────────
    AUTO_SCORE   = 92
    REPORT_SCORE = 75

    # ── 哨兵触发参数 ─────────────────────────────────────────────
    VOL_5MIN_TRIGGER = 1.0       # 5 分钟波动率阈值（%）
    PRICE_BUF_SEC    = 300       # 5 分钟价格缓存窗口（秒）

    # ── K 线参数 ──────────────────────────────────────────────────
    KLINE_INTERVAL = Client.KLINE_INTERVAL_15MINUTE
    KLINE_LIMIT    = 100

    # ── 冷却机制：同一标的两次触发间隔（秒）─────────────────────
    TRIGGER_COOLDOWN = 600       # 10 分钟内不重复触发同一标的

    WS_RECONNECT_SEC = 5


# ══════════════════════════════════════════════════════════════════
# 2. SENTINEL LAYER — WebSocket 哨兵层
# ══════════════════════════════════════════════════════════════════
class SentinelLayer:
    """
    实时监听全部标的的价格 ticker。
    检测两种触发条件：
      A. 价格 >= 24h 最高价（突破高点）
      B. 5 分钟内价格波动率 > 1%

    满足任一条件 → 将 (symbol, reason) 写入 trigger_queue 供主循环消费。
    内置冷却计时器，避免同一标的连续重复触发。
    """

    def __init__(self, trigger_queue: queue.Queue):
        self._q          = trigger_queue
        self.prices      : dict[str, float]          = {}
        self.high_24h    : dict[str, float]          = {}
        self.low_24h     : dict[str, float]          = {}
        self.volume_24h  : dict[str, float]          = {}
        # 5 分钟滑动窗口：deque of (timestamp, price)
        self._price_buf  : dict[str, deque]          = {
            s: deque() for s in Config.SYMBOLS
        }
        # 冷却表：symbol → 上次触发时间戳
        self._cooldown   : dict[str, float]          = {}
        self._ws         = None
        self._stop       = threading.Event()
        self._logger     = logging.getLogger("Sentinel")

    # ── 波动率计算（5 分钟窗口）──────────────────────────────────
    def _vol_5min(self, symbol: str) -> float:
        now = time.time()
        buf = self._price_buf[symbol]
        # 清理 5 分钟外数据
        while buf and now - buf[0][0] > Config.PRICE_BUF_SEC:
            buf.popleft()
        if len(buf) < 2:
            return 0.0
        prices = [p for _, p in buf]
        lo, hi = min(prices), max(prices)
        return ((hi - lo) / lo * 100) if lo > 0 else 0.0

    # ── 冷却检查 ──────────────────────────────────────────────────
    def _can_trigger(self, symbol: str) -> bool:
        last = self._cooldown.get(symbol, 0)
        return time.time() - last >= Config.TRIGGER_COOLDOWN

    def _record_trigger(self, symbol: str):
        self._cooldown[symbol] = time.time()

    # ── WebSocket 消息处理 ────────────────────────────────────────
    def _on_message(self, ws, message):
        try:
            data    = json.loads(message)
            stream  = data.get("stream", "")
            payload = data.get("data", {})

            if "@ticker" not in stream:
                return

            sym = payload.get("s", "")
            if sym not in Config.SYMBOLS:
                return

            price = float(payload.get("c", 0))
            h24   = float(payload.get("h", 0))
            l24   = float(payload.get("l", 0))
            vol   = float(payload.get("v", 0))

            self.prices[sym]     = price
            self.high_24h[sym]   = h24
            self.low_24h[sym]    = l24
            self.volume_24h[sym] = vol

            # 更新 5 分钟价格缓存
            self._price_buf[sym].append((time.time(), price))

            if not self._can_trigger(sym):
                return

            # ── 触发条件 A：突破 24h 高点 ─────────────────────
            if h24 > 0 and price >= h24:
                reason = (
                    f"价格 {price:.4f} 突破 24h 高点 {h24:.4f}"
                )
                self._fire(sym, "breakout", reason)
                return

            # ── 触发条件 B：5 分钟波动率 > 1% ─────────────────
            vol5 = self._vol_5min(sym)
            if vol5 >= Config.VOL_5MIN_TRIGGER:
                reason = (
                    f"5分钟波动率 {vol5:.2f}% 超过阈值 {Config.VOL_5MIN_TRIGGER}%"
                )
                self._fire(sym, "vol_surge", reason)

        except Exception as e:
            self._logger.error(f"消息处理异常: {e}")

    def _fire(self, symbol: str, trigger_type: str, reason: str):
        self._record_trigger(symbol)
        self._logger.info(f"🔔 触发 [{trigger_type}]  {symbol}  {reason}")
        self._q.put({
            "symbol"      : symbol,
            "trigger_type": trigger_type,
            "reason"      : reason,
            "price"       : self.prices.get(symbol, 0),
            "high_24h"    : self.high_24h.get(symbol, 0),
            "low_24h"     : self.low_24h.get(symbol, 0),
            "volume_24h"  : self.volume_24h.get(symbol, 0),
            "vol_5min"    : self._vol_5min(symbol),
            "ts"          : datetime.now(timezone.utc).isoformat(),
        })

    def _on_error(self, ws, error):
        self._logger.error(f"WebSocket 错误: {error}")

    def _on_close(self, ws, code, msg):
        self._logger.warning(f"WebSocket 断开 ({code})，{Config.WS_RECONNECT_SEC}s 后重连")
        if not self._stop.is_set():
            time.sleep(Config.WS_RECONNECT_SEC)
            self._connect()

    def _on_open(self, ws):
        self._logger.info("WebSocket 已连接，哨兵就位")

    def _build_url(self) -> str:
        streams = "/".join(f"{s.lower()}@ticker" for s in Config.SYMBOLS)
        return f"wss://stream.binance.com:9443/stream?streams={streams}"

    def _connect(self):
        self._ws = websocket.WebSocketApp(
            self._build_url(),
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
            on_open=self._on_open,
        )
        self._ws.run_forever(ping_interval=30, ping_timeout=10)

    def start(self):
        t = threading.Thread(target=self._connect, daemon=True, name="Sentinel-WS")
        t.start()
        self._logger.info("哨兵层已启动")

    def stop(self):
        self._stop.set()
        if self._ws:
            self._ws.close()

    # ── 供 ReasoningBrain 查询 QQQ 当前价 ──────────────────────
    def qqq_price(self) -> float:
        return self.prices.get(Config.QQQ_PRICE_KEY, 0.0)


# ══════════════════════════════════════════════════════════════════
# 3. INTEL FETCHER — 按需抓取情报
# ══════════════════════════════════════════════════════════════════
class IntelFetcher:
    """
    仅在哨兵层触发时调用，拉取：
      - LunarCrush: AltRank, 社交占比, Galaxy Score, Sentiment
      - 最近 10 条相关新闻标题（CryptoNews API）

    内置 3 次重试 + 指数退避。
    """

    LUNAR_MAP = {
        "BTCUSDT"  : "BTC",  "ETHUSDT"  : "ETH",
        "SOLUSDT"  : "SOL",  "TAOUSDT"  : "TAO",
        "POLYXUSDT": "POLYX","XAUTUSDT" : "XAUT",
        "QQQUSDT"  : "QQQ",
    }
    NEWS_TICKER_MAP = {
        "BTCUSDT": "BTC", "ETHUSDT": "ETH", "SOLUSDT": "SOL",
        "TAOUSDT": "TAO", "POLYXUSDT": "POLYX", "XAUTUSDT": "XAU",
        "QQQUSDT": "QQQ",
    }

    def __init__(self):
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {Config.LUNAR_KEY}"
        })
        self._prev_rank: dict[str, int] = {}
        self._logger = logging.getLogger("IntelFetcher")

    # ── LunarCrush ────────────────────────────────────────────────
    def _fetch_lunar(self, symbol: str) -> dict:
        coin = self.LUNAR_MAP.get(symbol, "")
        if not coin:
            return {}
        url = f"https://lunarcrush.com/api4/public/coins/{coin}/v1"
        delay = 2
        for attempt in range(3):
            try:
                resp = self._session.get(url, timeout=12)
                resp.raise_for_status()
                data = resp.json().get("data", {})
                rank = data.get("alt_rank", 999)
                prev = self._prev_rank.get(symbol, rank)
                direction = ""
                if prev != rank:
                    direction = "↑ 上升" if rank < prev else "↓ 下降"
                    self._logger.info(
                        f"{symbol} AltRank: {prev} → {rank} {direction}"
                    )
                self._prev_rank[symbol] = rank
                return {
                    "alt_rank"            : rank,
                    "alt_rank_prev"       : prev,
                    "alt_rank_direction"  : direction,
                    "social_volume_global": data.get("social_volume_global", 0.0),
                    "galaxy_score"        : data.get("galaxy_score", 0.0),
                    "sentiment"           : data.get("sentiment", 0.0),
                }
            except Exception as e:
                self._logger.warning(
                    f"{symbol} LunarCrush 第{attempt+1}次失败: {e}，{delay}s 后重试"
                )
                time.sleep(delay)
                delay *= 2
        return {
            "alt_rank": 999, "alt_rank_prev": 999,
            "alt_rank_direction": "", "social_volume_global": 0.0,
            "galaxy_score": 0.0, "sentiment": 0.0,
        }

    # ── 新闻（最近 10 条标题）────────────────────────────────────
    def _fetch_news(self, symbol: str) -> list[str]:
        ticker = self.NEWS_TICKER_MAP.get(symbol, "BTC")
        delay  = 2
        for attempt in range(3):
            try:
                url  = (
                    f"https://cryptonews-api.com/api/v1"
                    f"?tickers={ticker}&items=10&token=DEMO"
                )
                resp     = requests.get(url, timeout=10)
                articles = resp.json().get("data", [])
                titles   = [
                    a.get("title", "").strip()
                    for a in articles[:10]
                    if a.get("title")
                ]
                return titles or ["暂无相关新闻"]
            except Exception as e:
                self._logger.warning(
                    f"{symbol} 新闻 第{attempt+1}次失败: {e}，{delay}s 后重试"
                )
                time.sleep(delay)
                delay *= 2
        return ["新闻获取失败"]

    # ── RSI 计算（REST K 线辅助）──────────────────────────────────
    def _fetch_rsi(self, client: Client, symbol: str) -> float:
        try:
            raw    = client.get_klines(
                symbol=symbol,
                interval=Config.KLINE_INTERVAL,
                limit=Config.KLINE_LIMIT,
            )
            closes = pd.Series([float(k[4]) for k in raw])
            return round(float(RSIIndicator(close=closes, window=14).rsi().iloc[-1]), 2)
        except Exception:
            return 50.0

    # ── 主入口 ────────────────────────────────────────────────────
    def fetch(self, symbol: str, client: Client) -> dict:
        """返回完整情报包"""
        self._logger.info(f"抓取情报: {symbol}")
        lunar = self._fetch_lunar(symbol)
        news  = self._fetch_news(symbol)
        rsi   = self._fetch_rsi(client, symbol)
        return {
            "symbol" : symbol,
            "lunar"  : lunar,
            "news"   : news,
            "rsi"    : rsi,
        }


# ══════════════════════════════════════════════════════════════════
# 4. REASONING BRAIN — 思维链推演
# ══════════════════════════════════════════════════════════════════
class ReasoningBrain:
    """
    调用 Gemini 1.5 Pro 执行结构化思维链分析。

    输出字段：
      score          : int  (0-100)
      bullish_case   : str  看多理由
      risk_points    : list[str]  风险点列表
      action_level   : str  操作建议（观望 / 关注 / 轻仓布局 / 重仓狙击）
      cot_summary    : str  思维链摘要
    """

    ACTION_LEVELS = ["观望", "关注", "轻仓布局", "重仓狙击"]

    def __init__(self):
        genai.configure(api_key=Config.GEMINI_API_KEY)
        self._model  = genai.GenerativeModel("gemini-1.5-pro-latest")
        self._logger = logging.getLogger("ReasoningBrain")

    # ── 构造 Prompt ───────────────────────────────────────────────
    def _build_prompt(
        self,
        signal : dict,      # SentinelLayer 触发包
        intel  : dict,      # IntelFetcher 情报包
        qqq_px : float,     # QQQ 当前价格
    ) -> str:
        sym    = signal["symbol"]
        anchor = Config.MARKET_ANCHORS.get(sym, {})
        lunar  = intel["lunar"]
        news   = intel["news"]

        anchor_lines = ""
        if anchor:
            for k, v in anchor.items():
                if k != "note":
                    anchor_lines += f"\n  {anchor['note']}: {v}"

        news_block = "\n".join(
            f"  {i+1}. {t}" for i, t in enumerate(news[:10])
        )

        return f"""
你是一名顶级量化对冲基金分析师。请对 **{sym}** 执行严格的多空博弈分析。
禁止只输出分数，必须完整完成以下三步思维链推演后再给出结论。

━━━━━━━━━━━━ 实时数据 ━━━━━━━━━━━━

【触发信号】
  触发类型 : {signal['trigger_type']}
  触发原因 : {signal['reason']}
  当前价格 : {signal['price']:.4f} USDT
  24h 最高 : {signal['high_24h']:.4f}
  24h 最低 : {signal['low_24h']:.4f}
  24h 成交量: {signal['volume_24h']:.2f}
  5分钟波动: {signal['vol_5min']:.2f}%

【技术指标】
  RSI(14)  : {intel['rsi']:.1f}
{anchor_lines if anchor_lines else "  无预设锚点"}

【市场联动】
  QQQ 当前价 : {qqq_px:.2f}  |  QQQ 阻力位 : {Config.MARKET_ANCHORS.get('QQQUSDT', {}).get('resistance', 'N/A')}

【LunarCrush 社交情报】
  AltRank        : {lunar['alt_rank']} （上次 {lunar['alt_rank_prev']}，{lunar['alt_rank_direction'] or '无变化'}）
  社交占比       : {lunar['social_volume_global']:.2f}%
  Galaxy Score   : {lunar['galaxy_score']:.1f}
  市场情绪       : {lunar['sentiment']:.1f}

【最近 10 条新闻标题】
{news_block}

━━━━━━━━━━━━ 三步思维链推演 ━━━━━━━━━━━━

【Step 1】突破真实性分析
  ▸ 成交量是否配合放大？是否存在假突破特征（成交量萎缩 / RSI 背离）？
  ▸ 5 分钟波动是来自大单驱动还是散单累积？

【Step 2】社交热度性质分析
  ▸ AltRank 变化方向及幅度：是否为短期情绪驱动（散户跟风）或有机构叙事（项目进展 / 大资金布局）？
  ▸ 新闻标题是否有实质性利多（合作 / 升级 / 机构入场）或仅为价格追踪文章？

【Step 3】QQQ 联动风险评估
  ▸ QQQ 当前处于阻力位（$615）附近时，风险资产的 Beta 溢价是否过高？
  ▸ 若 QQQ 下跌，该标的历史联动强度如何？是否需要降低仓位权重？

━━━━━━━━━━━━ 输出要求 ━━━━━━━━━━━━

完成以上三步分析后，输出以下 JSON，不附加任何其他文字：
{{
  "score": <0-100 整数，代表做多确信度>,
  "bullish_case": "<看多核心理由，≤100字中文，需涵盖技术+情报+宏观三维度>",
  "risk_points": [
    "<风险点1，≤40字>",
    "<风险点2，≤40字>",
    "<风险点3，≤40字>"
  ],
  "action_level": "<从以下四级中选一个: 观望 | 关注 | 轻仓布局 | 重仓狙击>",
  "cot_summary": "<三步思维链的精简摘要，≤150字，中文>"
}}
""".strip()

    # ── 主入口 ────────────────────────────────────────────────────
    def analyze(self, signal: dict, intel: dict, qqq_px: float) -> dict:
        sym    = signal["symbol"]
        prompt = self._build_prompt(signal, intel, qqq_px)

        for attempt in range(3):
            try:
                resp   = self._model.generate_content(prompt)
                text   = resp.text.strip()
                start  = text.find("{")
                end    = text.rfind("}") + 1
                result = json.loads(text[start:end])

                score  = max(0, min(100, int(result["score"])))
                risks  = result.get("risk_points", [])
                if isinstance(risks, str):
                    risks = [risks]
                risks = risks[:3]

                action = result.get("action_level", "观望")
                if action not in self.ACTION_LEVELS:
                    action = "观望"

                out = {
                    "score"       : score,
                    "bullish_case": result.get("bullish_case", "无"),
                    "risk_points" : risks,
                    "action_level": action,
                    "cot_summary" : result.get("cot_summary", "无"),
                }
                self._logger.info(
                    f"{sym}  评分={score}  建议={action}  {out['bullish_case'][:40]}..."
                )
                return out

            except Exception as e:
                self._logger.warning(
                    f"{sym} Gemini 第{attempt+1}次失败: {e}，重试..."
                )
                time.sleep(3 * (attempt + 1))

        return {
            "score": 0, "bullish_case": "AI 推演失败",
            "risk_points": ["AI 调用失败"], "action_level": "观望",
            "cot_summary": "推演失败，数据被跳过",
        }


# ══════════════════════════════════════════════════════════════════
# 5. RISK GUARD — 熔断风控
# ══════════════════════════════════════════════════════════════════
class RiskGuard:
    def __init__(self, client: Client):
        self.client  = client
        self.tripped = False
        self._logger = logging.getLogger("RiskGuard")

    def equity(self) -> float:
        try:
            return float(self.client.futures_account()["totalWalletBalance"])
        except Exception as e:
            self._logger.error(f"权益查询失败: {e}")
            return Config.INITIAL_CAPITAL

    def check(self) -> bool:
        if self.tripped:
            return True
        eq = self.equity()
        self._logger.info(f"账户权益 = {eq:.2f} USDT")
        if eq < Config.CIRCUIT_BREAKER:
            self._logger.critical(
                f"⚠️  熔断！权益 {eq:.2f}U < {Config.CIRCUIT_BREAKER}U"
            )
            self._close_all()
            self.tripped = True
            return True
        return False

    def _close_all(self):
        try:
            for pos in self.client.futures_position_information():
                amt = float(pos.get("positionAmt", 0))
                if amt == 0:
                    continue
                side = "SELL" if amt > 0 else "BUY"
                self.client.futures_create_order(
                    symbol=pos["symbol"], side=side,
                    type="MARKET", quantity=abs(amt), reduceOnly=True,
                )
                self._logger.info(f"强平 {pos['symbol']}  qty={abs(amt)}")
        except Exception as e:
            self._logger.error(f"强平失败: {e}")


# ══════════════════════════════════════════════════════════════════
# 6. NOTIFIER — Telegram 通知
# ══════════════════════════════════════════════════════════════════
class Notifier:
    def __init__(self, bot: Bot):
        self._bot    = bot
        self._logger = logging.getLogger("Notifier")

    def _send(self, text: str):
        try:
            asyncio.run(
                self._bot.send_message(
                    chat_id=Config.TG_CHAT_ID,
                    text=text,
                    parse_mode="HTML",
                )
            )
        except Exception as e:
            self._logger.error(f"Telegram 发送失败: {e}")

    # ── 上线通知 ──────────────────────────────────────────────────
    def online(self):
        anchors = "\n".join(
            f"  {v['note']} : {list(v.values())[0]}"
            for v in Config.MARKET_ANCHORS.values()
        )
        self._send(
            "🛰  <b>Intelligence Hunter V3.1: Logic Master</b> 已上线\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"监控标的  : {', '.join(Config.SYMBOLS)}\n"
            f"初始资金  : {Config.INITIAL_CAPITAL:,.0f} USDT\n"
            f"狙击阈值  : AI ≥ {Config.AUTO_SCORE}\n"
            f"情报阈值  : AI ≥ {Config.REPORT_SCORE}\n"
            f"触发条件  : 突破24h高点 | 5分钟波动率>{Config.VOL_5MIN_TRIGGER}%\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📐 4月9日行情锚点\n{anchors}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "✅  Radar System Online. Data Ingress confirmed."
        )

    # ── 狙击成交通知 ──────────────────────────────────────────────
    def sniper_filled(
        self, symbol: str, entry: float, stop: float,
        qty: float, margin: float, ai: dict,
    ):
        risks = "\n".join(
            f"  ⚠️  {r}" for r in ai.get("risk_points", [])
        )
        self._send(
            "🎯  <b>[狙击 · 全自动成交]</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"标的      : <code>{symbol}</code>\n"
            f"方向      : 做多 ▲\n"
            f"入场价    : <code>{entry:.4f}</code>\n"
            f"数量      : <code>{qty}</code>\n"
            f"保证金    : <code>{margin:.2f} USDT</code>\n"
            f"杠杆      : <code>{Config.LEVERAGE}x</code>\n"
            f"止损价    : <code>{stop:.4f}</code>  (-1.5%)\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🧠 AI 评分 : <b>{ai['score']} / 100</b>\n"
            f"操作建议  : <b>{ai['action_level']}</b>\n"
            f"看多理由  : {ai['bullish_case']}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"已知风险点\n{risks}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏱  {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC"
        )

    # ── 深度逻辑简报（无按钮）────────────────────────────────────
    def intel_report(
        self, signal: dict, intel: dict, ai: dict, qqq_px: float,
    ):
        sym   = signal["symbol"]
        lunar = intel["lunar"]
        news  = intel["news"]

        rank_line = (
            f"{lunar['alt_rank_prev']} → {lunar['alt_rank']} "
            f"{lunar['alt_rank_direction']}"
            if lunar.get("alt_rank_direction")
            else str(lunar["alt_rank"])
        )

        news_block = "\n".join(
            f"  {i+1}. {t}" for i, t in enumerate(news[:5])
        )

        risks_block = "\n".join(
            f"  ⚠️  {r}" for r in ai.get("risk_points", [])
        )

        anchor = Config.MARKET_ANCHORS.get(sym, {})
        anchor_line = (
            f"⚓ {anchor['note']}: {list(anchor.values())[0]}"
            if anchor else ""
        )

        qqq_resistance = Config.MARKET_ANCHORS.get("QQQUSDT", {}).get("resistance", "N/A")

        self._send(
            "📡  <b>[深度逻辑简报]</b>  ─  供手动决策参考\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"标的         : <code>{sym}</code>\n"
            f"触发原因     : {signal['reason']}\n"
            f"当前价格     : <code>{signal['price']:.4f}</code>\n"
            f"24h 高/低    : <code>{signal['high_24h']:.4f}</code> / <code>{signal['low_24h']:.4f}</code>\n"
            f"5分钟波动    : <code>{signal['vol_5min']:.2f}%</code>\n"
            f"RSI(14)      : <code>{intel['rsi']:.1f}</code>\n"
            + (f"{anchor_line}\n" if anchor_line else "") +
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"AltRank 变化 : {rank_line}\n"
            f"Galaxy Score : <code>{lunar['galaxy_score']:.1f}</code>\n"
            f"社交占比     : <code>{lunar['social_volume_global']:.2f}%</code>\n"
            f"市场情绪     : <code>{lunar['sentiment']:.1f}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"QQQ 当前价   : <code>{qqq_px:.2f}</code>  |  阻力位 <code>{qqq_resistance}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📰 近期新闻（Top 5）\n{news_block}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🧠 AI 评分    : <b>{ai['score']} / 100</b>  ·  建议 <b>{ai['action_level']}</b>\n\n"
            f"✅ 看多理由\n  {ai['bullish_case']}\n\n"
            f"❌ 风险点\n{risks_block}\n\n"
            f"🔗 思维链摘要\n  {ai['cot_summary']}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "ℹ️  <i>本简报仅供参考，所有操作请在币安 App 独立完成</i>\n"
            f"⏱  {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC"
        )

    # ── 熔断警报 ──────────────────────────────────────────────────
    def circuit_breaker(self, equity: float):
        self._send(
            "🚨  <b>[熔断警报]</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"当前权益 : <code>{equity:.2f} USDT</code>\n"
            f"熔断阈值 : <code>{Config.CIRCUIT_BREAKER} USDT</code>\n"
            "操作     : 全仓市价强平\n"
            "系统状态 : 🔴 已关机"
        )


# ══════════════════════════════════════════════════════════════════
# 7. SOVEREIGN EXEC — 主权执行层
# ══════════════════════════════════════════════════════════════════
class SovereignExec:
    """
    score ≥ 92 + action_level == '重仓狙击'  →  全自动开仓
    score ≥ 75                               →  发送深度逻辑简报
    """

    def __init__(self, client: Client, guard: RiskGuard, notifier: Notifier):
        self.client   = client
        self.guard    = guard
        self.notifier = notifier
        self._logger  = logging.getLogger("SovereignExec")

    # ── 全自动狙击 ────────────────────────────────────────────────
    def sniper_fire(self, signal: dict, ai: dict):
        symbol = signal["symbol"]
        price  = signal["price"]

        # 双重门槛：评分 ≥ 92 且 AI 建议为重仓狙击
        if ai["action_level"] != "重仓狙击":
            self._logger.info(
                f"[狙击] {symbol} 评分={ai['score']} 但 AI 建议='{ai['action_level']}'，"
                f"未达'重仓狙击'级别，降为情报简报"
            )
            return False   # 调用方改发简报

        equity = self.guard.equity()
        margin = round(equity * Config.POSITION_RATIO, 2)

        try:
            self.client.futures_change_leverage(
                symbol=symbol, leverage=Config.LEVERAGE
            )
            qty = round((margin * Config.LEVERAGE) / price, 3)

            order = self.client.futures_create_order(
                symbol=symbol, side="BUY",
                type="MARKET", quantity=qty,
            )
            entry = float(order.get("avgPrice") or price)
            stop  = round(entry * (1 - Config.STOP_LOSS_PCT), 4)

            self.client.futures_create_order(
                symbol=symbol, side="SELL",
                type="STOP_MARKET", stopPrice=stop, closePosition=True,
            )
            self._logger.info(
                f"✅ 狙击成功  {symbol}  入场={entry:.4f}  "
                f"qty={qty}  止损={stop:.4f}  保证金={margin:.2f}U"
            )
            self.notifier.sniper_filled(symbol, entry, stop, qty, margin, ai)
            return True

        except BinanceAPIException as e:
            self._logger.error(f"[狙击] {symbol} 下单失败: {e}")
            return False

    # ── 深度简报 ──────────────────────────────────────────────────
    def send_report(self, signal: dict, intel: dict, ai: dict, qqq_px: float):
        self._logger.info(
            f"📡 简报  {signal['symbol']}  评分={ai['score']}  建议={ai['action_level']}"
        )
        self.notifier.intel_report(signal, intel, ai, qqq_px)


# ══════════════════════════════════════════════════════════════════
# 8. MAIN — 启动入口与事件驱动主循环
# ══════════════════════════════════════════════════════════════════
def preflight(client: Client, bot: Bot) -> bool:
    """Pre-flight API 联通性检查，全部通过返回 True"""
    log.info("═" * 60)
    log.info("  PRE-FLIGHT CHECK")
    log.info("═" * 60)
    ok = True

    # Binance
    try:
        client.ping()
        log.info("[Preflight] Binance     ✅")
    except Exception as e:
        log.error(f"[Preflight] Binance     ❌  {e}")
        ok = False

    # LunarCrush
    try:
        resp = requests.get(
            "https://lunarcrush.com/api4/public/coins/BTC/v1",
            headers={"Authorization": f"Bearer {Config.LUNAR_KEY}"},
            timeout=10,
        )
        resp.raise_for_status()
        alt_rank = resp.json().get("data", {}).get("alt_rank", "N/A")
        log.info(f"[Preflight] LunarCrush  ✅  BTC AltRank = {alt_rank}")
    except Exception as e:
        log.error(f"[Preflight] LunarCrush  ❌  {e}")
        ok = False

    # Gemini
    try:
        genai.configure(api_key=Config.GEMINI_API_KEY)
        model = genai.GenerativeModel("gemini-1.5-pro-latest")
        model.generate_content("Reply with single word: ONLINE")
        log.info("[Preflight] Gemini      ✅")
    except Exception as e:
        log.error(f"[Preflight] Gemini      ❌  {e}")
        ok = False

    # Telegram
    try:
        me = asyncio.run(bot.get_me())
        log.info(f"[Preflight] Telegram    ✅  @{me.username}")
    except Exception as e:
        log.error(f"[Preflight] Telegram    ❌  {e}")
        ok = False

    log.info("═" * 60)
    if ok:
        log.info("  Radar System Online. Data Ingress confirmed.")
    else:
        log.warning("  Pre-flight 部分失败，继续启动（部分功能可能受限）")
    log.info("═" * 60)
    return ok


def main():
    log.info("╔══════════════════════════════════════════════╗")
    log.info("║  Intelligence Hunter V3.1 : Logic Master    ║")
    log.info("╚══════════════════════════════════════════════╝")

    # ── 初始化组件 ────────────────────────────────────────────────
    client   = Client(Config.BINANCE_KEY, Config.BINANCE_SECRET)
    bot      = Bot(token=Config.TG_BOT_TOKEN)
    guard    = RiskGuard(client)
    notifier = Notifier(bot)
    brain    = ReasoningBrain()
    fetcher  = IntelFetcher()

    # ── Pre-flight ────────────────────────────────────────────────
    preflight(client, bot)

    # ── 启动哨兵层 ────────────────────────────────────────────────
    trigger_q = queue.Queue()
    sentinel  = SentinelLayer(trigger_q)
    sentinel.start()

    # ── 启动主权执行层 ────────────────────────────────────────────
    executor = SovereignExec(client, guard, notifier)

    log.info("等待 WebSocket 稳定（10s）...")
    time.sleep(10)

    notifier.online()
    log.info("─" * 60)
    log.info("事件驱动监听循环已启动，等待哨兵触发...")
    log.info("─" * 60)

    while True:
        try:
            # ── 熔断检查（每次从队列取出后先做）─────────────────
            if guard.check():
                notifier.circuit_breaker(guard.equity())
                log.critical("系统熔断，主循环终止")
                sentinel.stop()
                break

            # ── 阻塞等待哨兵触发（超时 30s 检查一次熔断）────────
            try:
                signal = trigger_q.get(timeout=30)
            except queue.Empty:
                continue   # 超时继续循环（触发熔断检查）

            sym = signal["symbol"]
            log.info(
                f"▶ 处理触发事件  {sym}  [{signal['trigger_type']}]  {signal['reason']}"
            )

            # ── 按需抓取情报 ──────────────────────────────────────
            intel  = fetcher.fetch(sym, client)
            qqq_px = sentinel.qqq_price()

            # ── AI 思维链推演 ─────────────────────────────────────
            ai = brain.analyze(signal, intel, qqq_px)
            s  = ai["score"]

            # ── 双轨判断 ──────────────────────────────────────────
            if s >= Config.AUTO_SCORE:
                log.info(f"🎯 {sym}  score={s} ≥ {Config.AUTO_SCORE}  → 狙击判断")
                fired = executor.sniper_fire(signal, ai)
                if not fired:
                    # AI 建议不符合'重仓狙击'，降级为简报
                    log.info(f"   {sym} 降级为深度简报")
                    executor.send_report(signal, intel, ai, qqq_px)

            elif s >= Config.REPORT_SCORE:
                log.info(f"📡 {sym}  score={s} ≥ {Config.REPORT_SCORE}  → 深度简报")
                executor.send_report(signal, intel, ai, qqq_px)

            else:
                log.info(f"   {sym}  score={s} < {Config.REPORT_SCORE}  → 低于阈值，丢弃")

            log.info("─" * 60)

        except KeyboardInterrupt:
            log.info("用户中断，正在退出...")
            sentinel.stop()
            break

        except Exception as err:
            log.error(f"主循环异常: {err}，5s 后继续")
            time.sleep(5)


if __name__ == "__main__":
    main()
