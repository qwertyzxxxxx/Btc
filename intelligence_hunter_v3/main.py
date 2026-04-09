"""
╔══════════════════════════════════════════════════════════════╗
║       Intelligence Hunter V3: Sovereign Edition              ║
║       Full-Auto Sniper + High-Grade Intel Briefing           ║
╚══════════════════════════════════════════════════════════════╝

模块清单
────────
  Config          全局参数与密钥管理
  PreflightCheck  启动前 API 联通性测试
  DataHub         Binance WebSocket 实时价格 / K 线 / 指标
  IntelPool       LunarCrush 情报 + 加密快讯（60s 刷新）
  Brain           Gemini AI 决策（评分 + 理由）
  SovereignCore   双轨执行逻辑（狙击 / 情报简报）
  RiskGuard       熔断风控
  Notifier        Telegram 通知
  Main            启动入口与主循环

启动方式
────────
  python main.py
"""

import os
import time
import json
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


# ──────────────────────────────────────────────────────────────
# 日志格式
# ──────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [%(levelname)-8s]  %(name)-18s │ %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("IHV3")


# ══════════════════════════════════════════════════════════════
# 1. CONFIG
# ══════════════════════════════════════════════════════════════
class Config:
    # ── 密钥（严格从环境变量读取，禁止硬编码）─────────────────
    BINANCE_KEY     = os.environ["BINANCE_KEY"]
    BINANCE_SECRET  = os.environ["BINANCE_SECRET"]
    LUNAR_KEY       = os.environ["LUNAR_KEY"]
    GEMINI_API_KEY  = os.environ["GEMINI_API_KEY"]
    TG_BOT_TOKEN    = os.environ["TELEGRAM_BOT_TOKEN"]
    TG_CHAT_ID      = os.environ["TELEGRAM_CHAT_ID"]

    # ── 监控标的 ───────────────────────────────────────────────
    SYMBOLS = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT",
        "TAOUSDT", "POLYXUSDT", "XAUTUSDT", "QQQUSDT",
    ]

    # ── 资金参数 ───────────────────────────────────────────────
    INITIAL_CAPITAL   = 5000.0    # USDT
    POSITION_RATIO    = 0.10      # 10% 仓位
    LEVERAGE          = 5
    STOP_LOSS_PCT     = 0.015     # 1.5% 止损
    CIRCUIT_BREAKER   = 4500.0    # 熔断阈值

    # ── AI 分数阈值 ────────────────────────────────────────────
    SNIPER_THRESHOLD  = 92        # 自动开仓
    INTEL_THRESHOLD   = 72        # 仅发情报简报

    # ── K 线 ───────────────────────────────────────────────────
    KLINE_INTERVAL    = Client.KLINE_INTERVAL_15MINUTE
    KLINE_LIMIT       = 100

    # ── 扫描节奏 ───────────────────────────────────────────────
    MAIN_SCAN_SEC     = 90        # 主循环每轮间隔（秒）
    INTEL_REFRESH_SEC = 60        # IntelPool 刷新间隔（秒）
    WS_RECONNECT_SEC  = 5


# ══════════════════════════════════════════════════════════════
# 2. PREFLIGHT CHECK — 启动前联通性测试
# ══════════════════════════════════════════════════════════════
class PreflightCheck:
    """
    测试四路 API 联通性。
    任意一路失败均视为严重错误，打印错误详情后继续（不中断启动）。
    全部通过后打印 'Radar System Online. Data Ingress confirmed.'
    """

    def __init__(self):
        self.results: dict[str, bool] = {}

    # ── Binance ───────────────────────────────────────────────
    def _check_binance(self, client: Client) -> bool:
        try:
            client.ping()
            log.info("[Preflight] Binance ✅  PONG received")
            return True
        except Exception as e:
            log.error(f"[Preflight] Binance ❌  {e}")
            return False

    # ── LunarCrush ────────────────────────────────────────────
    def _check_lunar(self) -> tuple[bool, int]:
        try:
            url  = "https://lunarcrush.com/api4/public/coins/BTC/v1"
            resp = requests.get(
                url,
                headers={"Authorization": f"Bearer {Config.LUNAR_KEY}"},
                timeout=10,
            )
            resp.raise_for_status()
            data     = resp.json().get("data", {})
            alt_rank = data.get("alt_rank", -1)
            log.info(f"[Preflight] LunarCrush ✅  BTC AltRank = {alt_rank}")
            return True, alt_rank
        except Exception as e:
            log.error(f"[Preflight] LunarCrush ❌  {e}")
            return False, -1

    # ── Gemini ────────────────────────────────────────────────
    def _check_gemini(self) -> bool:
        try:
            genai.configure(api_key=Config.GEMINI_API_KEY)
            model = genai.GenerativeModel("gemini-1.5-pro-latest")
            resp  = model.generate_content("Reply with the single word: ONLINE")
            if "ONLINE" in resp.text.upper():
                log.info("[Preflight] Gemini ✅  Model responsive")
                return True
            log.warning(f"[Preflight] Gemini ⚠️  Unexpected reply: {resp.text[:80]}")
            return True   # 能回复即视为联通
        except Exception as e:
            log.error(f"[Preflight] Gemini ❌  {e}")
            return False

    # ── Telegram ──────────────────────────────────────────────
    def _check_telegram(self, bot: Bot) -> bool:
        try:
            me = asyncio.run(bot.get_me())
            log.info(f"[Preflight] Telegram ✅  Bot = @{me.username}")
            return True
        except Exception as e:
            log.error(f"[Preflight] Telegram ❌  {e}")
            return False

    # ── 主入口 ─────────────────────────────────────────────────
    def run(self, client: Client, bot: Bot) -> int:
        """返回 BTC AltRank（-1 表示获取失败）"""
        log.info("=" * 60)
        log.info("  PRE-FLIGHT CHECK INITIATED")
        log.info("=" * 60)

        ok_binance          = self._check_binance(client)
        ok_lunar, alt_rank  = self._check_lunar()
        ok_gemini           = self._check_gemini()
        ok_telegram         = self._check_telegram(bot)

        all_ok = all([ok_binance, ok_lunar, ok_gemini, ok_telegram])

        log.info("=" * 60)
        if all_ok:
            log.info("  Radar System Online. Data Ingress confirmed.")
            log.info(f"  BTC AltRank (LunarCrush) = {alt_rank}")
        else:
            log.warning("  Pre-flight completed with partial failures. Proceeding with caution.")
        log.info("=" * 60)

        return alt_rank


# ══════════════════════════════════════════════════════════════
# 3. DATA HUB — WebSocket 实时行情 + 指标
# ══════════════════════════════════════════════════════════════
class DataHub:
    """
    维护每个标的的：
      - 实时价格 / 24h 高低点
      - 15m K 线收盘价缓存（deque）
      - RSI(14) / 24h 价格波动率
      - 成交量变化（用于放量判断）
    """

    def __init__(self, client: Client):
        self.client   = client
        self.prices   : dict[str, float] = {}
        self.high_24h : dict[str, float] = {}
        self.low_24h  : dict[str, float] = {}
        self.rsi      : dict[str, float] = {}
        self.vol_pct  : dict[str, float] = {}   # 24h 波动率（%）
        self.volume   : dict[str, float] = {}   # 当前 24h 成交量
        self.vol_avg  : dict[str, float] = {}   # 近 10 根 K 线平均量（放量基准）
        self.klines   : dict[str, deque] = {}
        self._ws      = None
        self._stop    = threading.Event()
        self._logger  = logging.getLogger("DataHub")

        for sym in Config.SYMBOLS:
            self._bootstrap(sym)

    # ── 初始拉取 REST K 线 ────────────────────────────────────
    def _bootstrap(self, symbol: str):
        try:
            raw    = self.client.get_klines(
                symbol=symbol,
                interval=Config.KLINE_INTERVAL,
                limit=Config.KLINE_LIMIT,
            )
            closes  = deque([float(k[4]) for k in raw], maxlen=Config.KLINE_LIMIT)
            volumes = [float(k[5]) for k in raw]
            self.klines[symbol]  = closes
            self.vol_avg[symbol] = sum(volumes[-10:]) / 10 if volumes else 1.0
            self._calc_indicators(symbol)
            self._logger.info(f"{symbol} 初始化完成，{len(closes)} 根 K 线")
        except Exception as e:
            self._logger.error(f"{symbol} 初始化失败: {e}")

    # ── 指标计算 ──────────────────────────────────────────────
    def _calc_indicators(self, symbol: str):
        data = list(self.klines.get(symbol, []))
        if len(data) < 15:
            return
        series = pd.Series(data)
        self.rsi[symbol]     = round(float(RSIIndicator(close=series, window=14).rsi().iloc[-1]), 2)
        returns              = series.pct_change().dropna()
        self.vol_pct[symbol] = round(float(returns.std()) * 100, 4)

    # ── WebSocket 回调 ────────────────────────────────────────
    def _on_message(self, ws, message):
        try:
            data    = json.loads(message)
            stream  = data.get("stream", "")
            payload = data.get("data", {})

            if "@ticker" in stream:
                sym = payload.get("s", "")
                if sym in Config.SYMBOLS:
                    self.prices[sym]   = float(payload.get("c", 0))
                    self.high_24h[sym] = float(payload.get("h", 0))
                    self.low_24h[sym]  = float(payload.get("l", 0))
                    self.volume[sym]   = float(payload.get("v", 0))

            elif "@kline" in stream:
                k   = payload.get("k", {})
                sym = k.get("s", "")
                if sym in Config.SYMBOLS and k.get("x"):
                    close = float(k["c"])
                    vol   = float(k["v"])
                    if sym not in self.klines:
                        self.klines[sym] = deque(maxlen=Config.KLINE_LIMIT)
                    self.klines[sym].append(close)
                    # 滚动更新平均量
                    self.vol_avg[sym] = (self.vol_avg.get(sym, vol) * 9 + vol) / 10
                    self._calc_indicators(sym)
                    self._logger.info(
                        f"{sym} K线收盘={close:.4f}  RSI={self.rsi.get(sym,'--')}  "
                        f"Vol%={self.vol_pct.get(sym,'--')}%"
                    )
        except Exception as e:
            self._logger.error(f"消息解析异常: {e}")

    def _on_error(self, ws, error):
        self._logger.error(f"WebSocket 错误: {error}")

    def _on_close(self, ws, code, msg):
        self._logger.warning(f"WebSocket 断开 ({code})，{Config.WS_RECONNECT_SEC}s 后重连")
        if not self._stop.is_set():
            time.sleep(Config.WS_RECONNECT_SEC)
            self._connect()

    def _on_open(self, ws):
        self._logger.info("WebSocket 连接成功")

    # ── 构建订阅流 ─────────────────────────────────────────────
    def _build_url(self) -> str:
        streams = []
        for sym in Config.SYMBOLS:
            s = sym.lower()
            streams.append(f"{s}@ticker")
            streams.append(f"{s}@kline_{Config.KLINE_INTERVAL}")
        return "wss://stream.binance.com:9443/stream?streams=" + "/".join(streams)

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
        t = threading.Thread(target=self._connect, daemon=True, name="DataHub-WS")
        t.start()
        self._logger.info("WebSocket 监控线程已启动")

    def stop(self):
        self._stop.set()
        if self._ws:
            self._ws.close()

    # ── 放量判断（成交量 > 平均 1.5 倍）─────────────────────
    def is_volume_surge(self, symbol: str) -> bool:
        cur_vol = self.volume.get(symbol, 0)
        avg_vol = self.vol_avg.get(symbol, 1)
        return cur_vol > avg_vol * 1.5

    # ── 突破 24h 高点 ──────────────────────────────────────────
    def is_breakout(self, symbol: str) -> bool:
        return self.prices.get(symbol, 0) >= self.high_24h.get(symbol, float("inf"))

    def snapshot(self, symbol: str) -> dict:
        return {
            "symbol"        : symbol,
            "price"         : self.prices.get(symbol, 0.0),
            "high_24h"      : self.high_24h.get(symbol, 0.0),
            "low_24h"       : self.low_24h.get(symbol, 0.0),
            "rsi"           : self.rsi.get(symbol, 50.0),
            "vol_pct"       : self.vol_pct.get(symbol, 0.0),
            "volume"        : self.volume.get(symbol, 0.0),
            "vol_avg"       : self.vol_avg.get(symbol, 0.0),
            "is_breakout"   : self.is_breakout(symbol),
            "is_vol_surge"  : self.is_volume_surge(symbol),
        }


# ══════════════════════════════════════════════════════════════
# 4. INTEL POOL — 60s 刷新情报
# ══════════════════════════════════════════════════════════════
class IntelPool:
    """
    每 60 秒在后台线程中刷新：
      - LunarCrush Pro 指标（AltRank, 社交占比, Galaxy Score）
      - 加密快讯摘要（3 条标题）
    结果缓存在内存，供 Brain 直接读取。
    """

    LUNAR_SYMBOL_MAP = {
        "BTCUSDT"  : "BTC",
        "ETHUSDT"  : "ETH",
        "SOLUSDT"  : "SOL",
        "TAOUSDT"  : "TAO",
        "POLYXUSDT": "POLYX",
        "XAUTUSDT" : "XAUT",
        "QQQUSDT"  : "QQQ",
    }

    def __init__(self):
        self._session = requests.Session()
        self._session.headers.update({"Authorization": f"Bearer {Config.LUNAR_KEY}"})
        self._data   : dict[str, dict] = {}    # symbol -> lunar data
        self._news   : str             = ""    # 最新快讯摘要
        self._prev_rank: dict[str, int] = {}
        self._stop   = threading.Event()
        self._logger = logging.getLogger("IntelPool")

    # ── LunarCrush 单币 ───────────────────────────────────────
    def _fetch_lunar(self, symbol: str) -> dict:
        coin = self.LUNAR_SYMBOL_MAP.get(symbol, "")
        if not coin:
            return {}
        url = f"https://lunarcrush.com/api4/public/coins/{coin}/v1"
        for attempt in range(3):
            try:
                resp = self._session.get(url, timeout=10)
                resp.raise_for_status()
                return resp.json().get("data", {})
            except Exception as e:
                self._logger.warning(f"{symbol} LunarCrush 第{attempt+1}次失败: {e}")
                time.sleep(2)
        return {}

    # ── 加密快讯（CryptoNews DEMO 端点）──────────────────────
    def _fetch_news(self) -> str:
        try:
            url  = "https://cryptonews-api.com/api/v1?tickers=BTC,ETH&items=3&token=DEMO"
            resp = requests.get(url, timeout=8)
            articles = resp.json().get("data", [])
            return " | ".join(a.get("title", "") for a in articles[:3]) or "暂无快讯"
        except Exception:
            return "快讯获取失败"

    # ── 刷新循环 ──────────────────────────────────────────────
    def _refresh_loop(self):
        while not self._stop.is_set():
            for sym in Config.SYMBOLS:
                if self._stop.is_set():
                    break
                raw = self._fetch_lunar(sym)
                if raw:
                    prev = self._prev_rank.get(sym, raw.get("alt_rank", 999))
                    curr = raw.get("alt_rank", 999)
                    if prev != curr:
                        direction = "↑ 上升" if curr < prev else "↓ 下降"
                        self._logger.info(f"{sym} AltRank: {prev} → {curr} {direction}")
                    self._prev_rank[sym] = curr
                    self._data[sym] = {
                        "alt_rank"            : curr,
                        "social_volume_global": raw.get("social_volume_global", 0.0),
                        "galaxy_score"        : raw.get("galaxy_score", 0.0),
                        "sentiment"           : raw.get("sentiment", 0.0),
                    }
                time.sleep(1)   # 避免频率限制

            self._news = self._fetch_news()
            self._logger.info(f"情报池已刷新，快讯: {self._news[:60]}...")
            self._stop.wait(Config.INTEL_REFRESH_SEC)

    def start(self):
        t = threading.Thread(target=self._refresh_loop, daemon=True, name="IntelPool")
        t.start()
        self._logger.info("情报池刷新线程已启动")

    def stop(self):
        self._stop.set()

    def get(self, symbol: str) -> dict:
        return self._data.get(symbol, {
            "alt_rank"            : 999,
            "social_volume_global": 0.0,
            "galaxy_score"        : 0.0,
            "sentiment"           : 0.0,
        })

    @property
    def news(self) -> str:
        return self._news or "情报池尚未就绪"

    def prev_rank(self, symbol: str) -> int:
        return self._prev_rank.get(symbol, 999)


# ══════════════════════════════════════════════════════════════
# 5. BRAIN — Gemini AI 决策
# ══════════════════════════════════════════════════════════════
class Brain:
    def __init__(self):
        genai.configure(api_key=Config.GEMINI_API_KEY)
        self._model  = genai.GenerativeModel("gemini-1.5-pro-latest")
        self._logger = logging.getLogger("Brain")

    def score(self, snap: dict, intel: dict, news: str) -> dict:
        """
        返回 {"score": int(0-100), "reason": str, "tech_analysis": str}
        """
        sym = snap["symbol"]

        prompt = f"""
你是一名顶级量化交易 AI，专注加密资产短期（1-4 小时）方向判断。
请根据以下实时数据，对 {sym} 的【做多机会】打分（0-100 整数），并给出：
  ① 技术指标分析（≤ 80 字，中文）
  ② 综合判断理由（≤ 60 字，中文）

═══ 市场数据 ═══
价格            : {snap['price']:.4f} USDT
24h 最高        : {snap['high_24h']:.4f}
24h 最低        : {snap['low_24h']:.4f}
RSI(14)         : {snap['rsi']:.1f}
15m 波动率      : {snap['vol_pct']:.3f}%
放量突破 24h高  : {"是" if snap['is_breakout'] and snap['is_vol_surge'] else "否"}

═══ LunarCrush 情报 ═══
AltRank         : {intel['alt_rank']} （越小越热）
社交占比        : {intel['social_volume_global']:.2f}%
Galaxy Score    : {intel['galaxy_score']:.1f}
市场情绪        : {intel['sentiment']:.1f}

═══ 最新快讯 ═══
{news}

═══ 评分指引 ═══
92-100 : 强烈做多（技术 + 情报 + 消息三重共振，放量突破）
72-91  : 潜在机会（部分条件满足，值得关注）
50-71  : 中性观望
0-49   : 规避或做空信号

请严格输出以下 JSON，不附加任何其他文字：
{{
  "score": <整数>,
  "tech_analysis": "<≤80字技术分析>",
  "reason": "<≤60字综合理由>"
}}
""".strip()

        for attempt in range(3):
            try:
                resp   = self._model.generate_content(prompt)
                text   = resp.text.strip()
                start  = text.find("{")
                end    = text.rfind("}") + 1
                result = json.loads(text[start:end])
                score  = max(0, min(100, int(result["score"])))
                out    = {
                    "score"        : score,
                    "tech_analysis": result.get("tech_analysis", "无"),
                    "reason"       : result.get("reason", "无"),
                }
                self._logger.info(
                    f"{sym}  评分={score}  {out['reason']}"
                )
                return out
            except Exception as e:
                self._logger.warning(f"{sym} Gemini 第{attempt+1}次调用失败: {e}")
                time.sleep(3)

        return {"score": 0, "tech_analysis": "AI 调用失败", "reason": "跳过"}


# ══════════════════════════════════════════════════════════════
# 6. RISK GUARD — 熔断风控
# ══════════════════════════════════════════════════════════════
class RiskGuard:
    def __init__(self, client: Client):
        self.client  = client
        self.tripped = False
        self._logger = logging.getLogger("RiskGuard")

    def equity(self) -> float:
        try:
            acc = self.client.futures_account()
            return float(acc["totalWalletBalance"])
        except Exception as e:
            self._logger.error(f"权益查询失败: {e}")
            return Config.INITIAL_CAPITAL

    def check(self) -> bool:
        """True = 触发熔断，外层应停机"""
        if self.tripped:
            return True
        eq = self.equity()
        self._logger.info(f"账户权益 = {eq:.2f} USDT")
        if eq < Config.CIRCUIT_BREAKER:
            self._logger.critical(
                f"⚠️  熔断触发！权益 {eq:.2f}U < {Config.CIRCUIT_BREAKER}U，执行强制平仓"
            )
            self._close_all()
            self.tripped = True
            return True
        return False

    def _close_all(self):
        try:
            positions = self.client.futures_position_information()
            for pos in positions:
                amt = float(pos.get("positionAmt", 0))
                if amt == 0:
                    continue
                sym  = pos["symbol"]
                side = "SELL" if amt > 0 else "BUY"
                self.client.futures_create_order(
                    symbol=sym, side=side,
                    type="MARKET", quantity=abs(amt), reduceOnly=True,
                )
                self._logger.info(f"强平 {sym}  qty={abs(amt)}")
        except Exception as e:
            self._logger.error(f"强平失败: {e}")


# ══════════════════════════════════════════════════════════════
# 7. NOTIFIER — Telegram 通知
# ══════════════════════════════════════════════════════════════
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

    # ── 系统上线通知 ───────────────────────────────────────────
    def online(self, btc_alt_rank: int):
        msg = (
            "🛰  <b>Intelligence Hunter V3: Sovereign Edition</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"监控标的  : {', '.join(Config.SYMBOLS)}\n"
            f"初始资金  : {Config.INITIAL_CAPITAL:,.0f} USDT\n"
            f"狙击阈值  : AI ≥ {Config.SNIPER_THRESHOLD}\n"
            f"情报阈值  : AI ≥ {Config.INTEL_THRESHOLD}\n"
            f"BTC AltRank : {btc_alt_rank}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "✅  Radar System Online. Data Ingress confirmed."
        )
        self._send(msg)

    # ── 狙击成交通知 ──────────────────────────────────────────
    def sniper_filled(self, snap: dict, ai: dict, entry: float, stop: float, qty: float):
        msg = (
            "🎯  <b>[狙击 · 已成交]</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"标的     : <code>{snap['symbol']}</code>\n"
            f"方向     : 做多 ▲\n"
            f"入场价   : <code>{entry:.4f}</code>\n"
            f"数量     : <code>{qty}</code>\n"
            f"杠杆     : <code>{Config.LEVERAGE}x</code>\n"
            f"止损价   : <code>{stop:.4f}</code>  (-1.5%)\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"AI 评分  : <b>{ai['score']} / 100</b>\n"
            f"技术分析 : {ai['tech_analysis']}\n"
            f"综合理由 : {ai['reason']}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏱ {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC"
        )
        self._send(msg)

    # ── 情报简报（无任何按钮）───────────────────────────────
    def intel_brief(self, snap: dict, intel: dict, ai: dict, prev_rank: int):
        rank_curr = intel["alt_rank"]
        rank_chg  = f"{prev_rank} → {rank_curr}"
        if rank_curr < prev_rank:
            rank_chg += "  ↑ 热度上升"
        elif rank_curr > prev_rank:
            rank_chg += "  ↓ 热度下降"

        msg = (
            "📡  <b>[情报简报]</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"标的          : <code>{snap['symbol']}</code>\n"
            f"当前价格      : <code>{snap['price']:.4f}</code>\n"
            f"24h 最高      : <code>{snap['high_24h']:.4f}</code>\n"
            f"24h 最低      : <code>{snap['low_24h']:.4f}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"AltRank 变化  : {rank_chg}\n"
            f"Galaxy Score  : <code>{intel['galaxy_score']:.1f}</code>\n"
            f"社交占比      : <code>{intel['social_volume_global']:.2f}%</code>\n"
            f"市场情绪      : <code>{intel['sentiment']:.1f}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"RSI(14)       : <code>{snap['rsi']:.1f}</code>\n"
            f"15m 波动率    : <code>{snap['vol_pct']:.3f}%</code>\n"
            f"放量突破高点  : {'是 ✅' if snap['is_breakout'] and snap['is_vol_surge'] else '否'}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🧠 AI 评分    : <b>{ai['score']} / 100</b>\n"
            f"技术分析      : {ai['tech_analysis']}\n"
            f"综合理由      : {ai['reason']}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "ℹ️  <i>所有手动操作请在币安 App 独立完成</i>\n"
            f"⏱ {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC"
        )
        self._send(msg)

    # ── 熔断警报 ──────────────────────────────────────────────
    def circuit_breaker_alert(self, equity: float):
        msg = (
            "🚨  <b>[熔断警报]</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"当前权益 : <code>{equity:.2f} USDT</code>\n"
            f"熔断阈值 : <code>{Config.CIRCUIT_BREAKER} USDT</code>\n"
            "已执行   : 全仓强制平仓\n"
            "系统状态 : 🔴 已停机"
        )
        self._send(msg)


# ══════════════════════════════════════════════════════════════
# 8. SOVEREIGN CORE — 双轨执行逻辑
# ══════════════════════════════════════════════════════════════
class SovereignCore:
    """
    狙击轨 (score ≥ 92 + 放量突破 24h 高点) → 自动开单
    情报轨 (score ≥ 72)                      → Telegram 情报简报（无按钮）
    """

    def __init__(self, client: Client, notifier: Notifier, guard: RiskGuard):
        self.client   = client
        self.notifier = notifier
        self.guard    = guard
        self._logger  = logging.getLogger("SovereignCore")

    # ── 狙击：自动下单 ────────────────────────────────────────
    def sniper_fire(self, snap: dict, ai: dict):
        symbol = snap["symbol"]
        price  = snap["price"]

        # 二次确认：放量且突破高点
        if not (snap["is_breakout"] and snap["is_vol_surge"]):
            self._logger.info(
                f"[狙击] {symbol} 条件未全满足（突破={snap['is_breakout']} 放量={snap['is_vol_surge']}），跳过"
            )
            return

        equity = self.guard.equity()
        margin = round(equity * Config.POSITION_RATIO, 2)    # 10% 权益作为保证金

        try:
            # 设置杠杆
            self.client.futures_change_leverage(symbol=symbol, leverage=Config.LEVERAGE)

            # 计算数量（保留 3 位小数）
            qty = round((margin * Config.LEVERAGE) / price, 3)

            # 市价开多
            order = self.client.futures_create_order(
                symbol=symbol, side="BUY",
                type="MARKET", quantity=qty,
            )
            entry = float(order.get("avgPrice") or price)

            # 止损单
            stop = round(entry * (1 - Config.STOP_LOSS_PCT), 4)
            self.client.futures_create_order(
                symbol=symbol, side="SELL",
                type="STOP_MARKET", stopPrice=stop, closePosition=True,
            )

            self._logger.info(
                f"[狙击] ✅ {symbol}  入场={entry:.4f}  qty={qty}  止损={stop:.4f}"
            )
            self.notifier.sniper_filled(snap, ai, entry, stop, qty)

        except BinanceAPIException as e:
            self._logger.error(f"[狙击] {symbol} 下单失败: {e}")

    # ── 情报简报 ──────────────────────────────────────────────
    def intel_broadcast(self, snap: dict, intel: dict, ai: dict, prev_rank: int):
        self._logger.info(
            f"[情报] {snap['symbol']}  评分={ai['score']}  发送情报简报"
        )
        self.notifier.intel_brief(snap, intel, ai, prev_rank)


# ══════════════════════════════════════════════════════════════
# 9. MAIN — 启动入口与主循环
# ══════════════════════════════════════════════════════════════
def main():
    log.info("╔══════════════════════════════════════════╗")
    log.info("║  Intelligence Hunter V3: Sovereign Ed.  ║")
    log.info("╚══════════════════════════════════════════╝")

    # ── 初始化核心组件 ────────────────────────────────────────
    client   = Client(Config.BINANCE_KEY, Config.BINANCE_SECRET)
    bot      = Bot(token=Config.TG_BOT_TOKEN)
    notifier = Notifier(bot)
    guard    = RiskGuard(client)
    brain    = Brain()

    # ── Pre-flight Check ──────────────────────────────────────
    preflight    = PreflightCheck()
    btc_alt_rank = preflight.run(client, bot)

    # ── 启动后台数据服务 ──────────────────────────────────────
    data_hub   = DataHub(client)
    intel_pool = IntelPool()
    sovereign  = SovereignCore(client, notifier, guard)

    data_hub.start()
    intel_pool.start()

    # 等待 WebSocket 稳定
    log.info("等待 WebSocket 稳定（12s）...")
    time.sleep(12)

    # 上线通知
    notifier.online(btc_alt_rank)

    log.info(f"主扫描循环启动，每轮间隔 {Config.MAIN_SCAN_SEC}s")
    log.info("─" * 60)

    while True:
        try:
            # ── 风控熔断检查 ──────────────────────────────────
            if guard.check():
                equity = guard.equity()
                notifier.circuit_breaker_alert(equity)
                log.critical("系统已熔断，主循环终止")
                data_hub.stop()
                intel_pool.stop()
                break

            # ── 逐标的扫描 ────────────────────────────────────
            for symbol in Config.SYMBOLS:
                try:
                    snap  = data_hub.snapshot(symbol)
                    price = snap["price"]

                    if price == 0.0:
                        log.warning(f"{symbol} 价格为 0，跳过")
                        continue

                    intel = intel_pool.get(symbol)
                    news  = intel_pool.news
                    prev  = intel_pool.prev_rank(symbol)

                    # AI 评分
                    ai = brain.score(snap, intel, news)
                    s  = ai["score"]

                    # ── 双轨判断 ──────────────────────────────
                    if s >= Config.SNIPER_THRESHOLD:
                        log.info(f"🎯 {symbol}  score={s}  → 狙击轨触发")
                        sovereign.sniper_fire(snap, ai)

                    elif s >= Config.INTEL_THRESHOLD:
                        log.info(f"📡 {symbol}  score={s}  → 情报轨触发")
                        sovereign.intel_broadcast(snap, intel, ai, prev)

                    else:
                        log.info(f"   {symbol}  score={s}  → 低于阈值，观望")

                    time.sleep(2)   # 避免 API 频率超限

                except Exception as sym_err:
                    log.error(f"{symbol} 处理异常: {sym_err}")

            log.info(f"本轮扫描完成，休眠 {Config.MAIN_SCAN_SEC}s")
            log.info("─" * 60)
            time.sleep(Config.MAIN_SCAN_SEC)

        except KeyboardInterrupt:
            log.info("用户中断，正在退出...")
            data_hub.stop()
            intel_pool.stop()
            break

        except Exception as loop_err:
            log.error(f"主循环异常: {loop_err}，5s 后重试")
            time.sleep(5)


if __name__ == "__main__":
    main()
