"""
Intelligence Hunter V2
=======================
高级量化交易与 AI 择时系统

模块说明：
  - Config          : 全局参数与密钥
  - DataHub         : Binance WebSocket 实时数据 + 指标计算
  - LunarCrush      : 社交情报抓取
  - Brain           : Gemini AI 评分决策
  - Executor        : 双轨执行（A 轨自动下单 / B 轨 Telegram 推荐）
  - RiskGuard       : 风控熔断
  - FlaskWebhook    : 接收 Telegram 按钮一键跟单
  - Main            : 启动入口

运行方式：
  python main.py
"""

import os
import time
import json
import math
import threading
import logging
import asyncio
from datetime import datetime, timezone
from collections import deque

import requests
import pandas as pd
import numpy as np
from ta.momentum import RSIIndicator

from binance.client import Client
from binance.exceptions import BinanceAPIException
import websocket

import google.generativeai as genai

from telegram import Bot, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import Application, CallbackQueryHandler, ContextTypes

from flask import Flask, request as flask_request, jsonify

# ─────────────────────────────────────────────
# 日志配置
# ─────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("IHV2")


# ═══════════════════════════════════════════════════════════════
# 1. CONFIG — 全局参数与密钥
# ═══════════════════════════════════════════════════════════════
class Config:
    # 密钥（从环境变量读取）
    BINANCE_KEY     = os.environ["BINANCE_KEY"]
    BINANCE_SECRET  = os.environ["BINANCE_SECRET"]
    LUNAR_KEY       = os.environ["LUNAR_KEY"]
    GEMINI_API_KEY  = os.environ["GEMINI_API_KEY"]
    TG_BOT_TOKEN    = os.environ["TELEGRAM_BOT_TOKEN"]
    TG_CHAT_ID      = os.environ["TELEGRAM_CHAT_ID"]

    # 监控标的
    SYMBOLS = ["BTCUSDT", "SOLUSDT", "TAOUSDT", "POLYXUSDT", "XAUTUSDT", "QQQUSDT"]

    # 资金参数
    INITIAL_CAPITAL = 5000.0   # USDT
    ORDER_MARGIN    = 500.0    # 单笔保证金
    LEVERAGE        = 5        # 杠杆倍数
    STOP_LOSS_PCT   = 0.015    # 硬止损 1.5%
    CIRCUIT_BREAKER = 4500.0   # 熔断阈值

    # AI 分数阈值
    AUTO_THRESHOLD  = 85       # A 轨：自动下单
    REC_THRESHOLD   = 70       # B 轨：推荐（70~85 之间）

    # K 线
    KLINE_INTERVAL  = Client.KLINE_INTERVAL_15MINUTE
    KLINE_LIMIT     = 100      # 用于计算指标的 K 线数量

    # Flask Webhook
    FLASK_PORT      = 5000
    FLASK_HOST      = "0.0.0.0"

    # 重连参数
    WS_RECONNECT_DELAY = 5     # 秒


# ═══════════════════════════════════════════════════════════════
# 2. DATA HUB — 实时数据 + 指标
# ═══════════════════════════════════════════════════════════════
class DataHub:
    """
    使用 Binance WebSocket 监控所有标的 24h ticker + 维护内存内 K 线缓存，
    并在收到新 K 线时自动更新 RSI 和 24h 波动率。
    """

    def __init__(self, client: Client):
        self.client   = client
        self.prices   = {}          # symbol -> float
        self.high_24h = {}          # symbol -> float
        self.low_24h  = {}          # symbol -> float
        self.vol_24h  = {}          # symbol -> float (volatility %)
        self.rsi      = {}          # symbol -> float
        self.klines   = {}          # symbol -> deque of close prices
        self._ws      = None
        self._stop    = threading.Event()

        # 初始拉取 REST 历史 K 线
        for sym in Config.SYMBOLS:
            self._bootstrap_klines(sym)

    # ── 初始化 K 线缓存 ─────────────────────────────────────────
    def _bootstrap_klines(self, symbol: str):
        try:
            raw = self.client.get_klines(
                symbol=symbol,
                interval=Config.KLINE_INTERVAL,
                limit=Config.KLINE_LIMIT
            )
            closes = deque([float(k[4]) for k in raw], maxlen=Config.KLINE_LIMIT)
            self.klines[symbol] = closes
            self._update_indicators(symbol)
            logger.info(f"[DataHub] {symbol} K 线初始化完成，共 {len(closes)} 根")
        except Exception as e:
            logger.error(f"[DataHub] {symbol} K 线初始化失败: {e}")

    # ── RSI + 波动率计算 ─────────────────────────────────────────
    def _update_indicators(self, symbol: str):
        closes = list(self.klines.get(symbol, []))
        if len(closes) < 15:
            return
        series = pd.Series(closes)
        rsi_val = RSIIndicator(close=series, window=14).rsi().iloc[-1]
        self.rsi[symbol] = round(float(rsi_val), 2)

        # 波动率 = 最近 96 根 15m K 线（约 24h）的收益率标准差
        returns = series.pct_change().dropna()
        self.vol_24h[symbol] = round(float(returns.std()) * 100, 4)

    # ── WebSocket 消息处理 ───────────────────────────────────────
    def _on_message(self, ws, message):
        try:
            data = json.loads(message)
            stream = data.get("stream", "")
            payload = data.get("data", {})

            if "@ticker" in stream:
                sym = payload.get("s", "")
                if sym in Config.SYMBOLS:
                    self.prices[sym]   = float(payload.get("c", 0))
                    self.high_24h[sym] = float(payload.get("h", 0))
                    self.low_24h[sym]  = float(payload.get("l", 0))

            elif "@kline" in stream:
                k   = payload.get("k", {})
                sym = k.get("s", "")
                if sym in Config.SYMBOLS and k.get("x"):   # 已收盘 K 线
                    close = float(k["c"])
                    if sym not in self.klines:
                        self.klines[sym] = deque(maxlen=Config.KLINE_LIMIT)
                    self.klines[sym].append(close)
                    self._update_indicators(sym)
                    logger.info(
                        f"[DataHub] {sym} 新K线收盘={close:.4f} "
                        f"RSI={self.rsi.get(sym, 'N/A')} "
                        f"Vol={self.vol_24h.get(sym, 'N/A')}%"
                    )
        except Exception as e:
            logger.error(f"[DataHub] WebSocket 消息解析错误: {e}")

    def _on_error(self, ws, error):
        logger.error(f"[DataHub] WebSocket 错误: {error}")

    def _on_close(self, ws, close_status_code, close_msg):
        logger.warning(f"[DataHub] WebSocket 已断开 ({close_status_code})")
        if not self._stop.is_set():
            time.sleep(Config.WS_RECONNECT_DELAY)
            self._connect()

    def _on_open(self, ws):
        logger.info("[DataHub] WebSocket 已连接")

    # ── 构建订阅流 ───────────────────────────────────────────────
    def _build_streams(self) -> str:
        streams = []
        for sym in Config.SYMBOLS:
            s = sym.lower()
            streams.append(f"{s}@ticker")
            streams.append(f"{s}@kline_{Config.KLINE_INTERVAL}")
        return "/".join(streams)

    def _connect(self):
        streams = self._build_streams()
        url = f"wss://stream.binance.com:9443/stream?streams={streams}"
        self._ws = websocket.WebSocketApp(
            url,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
            on_open=self._on_open,
        )
        self._ws.run_forever(ping_interval=30, ping_timeout=10)

    def start(self):
        t = threading.Thread(target=self._connect, daemon=True, name="DataHub-WS")
        t.start()
        logger.info("[DataHub] WebSocket 监控线程已启动")

    def stop(self):
        self._stop.set()
        if self._ws:
            self._ws.close()

    def snapshot(self, symbol: str) -> dict:
        return {
            "symbol"  : symbol,
            "price"   : self.prices.get(symbol, 0.0),
            "high_24h": self.high_24h.get(symbol, 0.0),
            "low_24h" : self.low_24h.get(symbol, 0.0),
            "rsi"     : self.rsi.get(symbol, 50.0),
            "vol_24h" : self.vol_24h.get(symbol, 0.0),
        }


# ═══════════════════════════════════════════════════════════════
# 3. LUNAR CRUSH — 社交情报
# ═══════════════════════════════════════════════════════════════
class LunarCrush:
    BASE_URL = "https://lunarcrush.com/api4/public"
    SYMBOL_MAP = {
        "BTCUSDT" : "BTC",
        "SOLUSDT" : "SOL",
        "TAOUSDT" : "TAO",
        "POLYXUSDT": "POLYX",
        "XAUTUSDT": "XAUT",
        "QQQUSDT" : "QQQ",
    }
    PREV_ALTRANK = {}

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {Config.LUNAR_KEY}",
            "Content-Type": "application/json",
        })

    def _get_coin_data(self, coin_symbol: str) -> dict:
        """拉取单币社交数据，自动重试"""
        url = f"{self.BASE_URL}/coins/{coin_symbol}/v1"
        for attempt in range(3):
            try:
                resp = self.session.get(url, timeout=10)
                resp.raise_for_status()
                return resp.json().get("data", {})
            except Exception as e:
                logger.warning(f"[LunarCrush] {coin_symbol} 第{attempt+1}次请求失败: {e}")
                time.sleep(2)
        return {}

    def fetch(self, symbol: str) -> dict:
        coin = self.SYMBOL_MAP.get(symbol)
        if not coin:
            return {"alt_rank": 999, "social_volume_global": 0.0}

        data = self._get_coin_data(coin)
        alt_rank = data.get("alt_rank", 999)
        social_pct = data.get("social_volume_global", 0.0)

        # 日志：AltRank 变化追踪
        prev = self.PREV_ALTRANK.get(symbol)
        if prev is not None and prev != alt_rank:
            direction = "↑ 上升" if alt_rank < prev else "↓ 下降"
            logger.info(
                f"[LunarCrush] {symbol} AltRank 变化: {prev} → {alt_rank} {direction}"
            )
        self.PREV_ALTRANK[symbol] = alt_rank

        return {
            "alt_rank"            : alt_rank,
            "social_volume_global": social_pct,
        }


# ═══════════════════════════════════════════════════════════════
# 4. BRAIN — Gemini AI 评分
# ═══════════════════════════════════════════════════════════════
class Brain:
    def __init__(self):
        genai.configure(api_key=Config.GEMINI_API_KEY)
        self.model = genai.GenerativeModel("gemini-1.5-pro-latest")
        self._news_cache = {}

    def _fetch_news(self, symbol: str) -> str:
        """从 Binance 新闻或备用源获取简要摘要（缓存 5 分钟）"""
        now = time.time()
        if symbol in self._news_cache:
            ts, text = self._news_cache[symbol]
            if now - ts < 300:
                return text

        coin = symbol.replace("USDT", "")
        try:
            url = (
                f"https://cryptonews-api.com/api/v1"
                f"?tickers={coin}&items=3&token=DEMO"
            )
            resp = requests.get(url, timeout=8)
            articles = resp.json().get("data", [])
            summary = " | ".join(a.get("title", "") for a in articles[:3]) or "无最新新闻"
        except Exception:
            summary = "新闻获取失败，忽略此项"

        self._news_cache[symbol] = (now, summary)
        return summary

    def get_ai_score(self, market: dict, lunar: dict) -> dict:
        """
        调用 Gemini Pro，返回 {"score": int, "reason": str}
        market: snapshot dict from DataHub
        lunar:  dict from LunarCrush
        """
        symbol  = market["symbol"]
        news    = self._fetch_news(symbol)

        prompt = f"""
你是一名顶级量化交易 AI 助手，请根据以下实时数据，对 {symbol} 的短期（1~4小时）做多机会打分（0-100 整数分），
并用中文给出不超过 50 字的理由。

【市场数据】
- 当前价格: {market['price']:.4f} USDT
- 24h 最高: {market['high_24h']:.4f}
- 24h 最低: {market['low_24h']:.4f}
- RSI(14): {market['rsi']:.1f}
- 24h 波动率: {market['vol_24h']:.3f}%

【社交情报 (LunarCrush)】
- AltRank: {lunar['alt_rank']}（越小越热）
- 社交占比: {lunar['social_volume_global']:.2f}%

【最新新闻摘要】
{news}

【评分规则参考】
- 85-100: 强烈做多信号（RSI 适中、价格接近 24h 高点突破、社交热度上升、利多消息）
- 70-84: 存在做多机会，但需确认（部分条件满足）
- 50-69: 中性，观望为主
- 0-49: 看空或规避

请严格按以下 JSON 格式输出，不要有其他文字：
{{"score": <整数>, "reason": "<不超过50字的中文理由>"}}
""".strip()

        for attempt in range(3):
            try:
                response = self.model.generate_content(prompt)
                text = response.text.strip()
                # 提取 JSON
                start = text.find("{")
                end   = text.rfind("}") + 1
                result = json.loads(text[start:end])
                score  = max(0, min(100, int(result["score"])))
                reason = result.get("reason", "AI 无详细理由")
                logger.info(f"[Brain] {symbol} AI 评分={score} | {reason}")
                return {"score": score, "reason": reason}
            except Exception as e:
                logger.warning(f"[Brain] {symbol} Gemini 调用第{attempt+1}次失败: {e}")
                time.sleep(3)

        return {"score": 0, "reason": "AI 评分失败，跳过"}


# ═══════════════════════════════════════════════════════════════
# 5. RISK GUARD — 风控熔断
# ═══════════════════════════════════════════════════════════════
class RiskGuard:
    def __init__(self, client: Client):
        self.client = client
        self.tripped = False

    def check_circuit_breaker(self) -> bool:
        """检查账户权益，低于 4500U 则熔断"""
        if self.tripped:
            return True
        try:
            account = self.client.futures_account()
            equity  = float(account["totalWalletBalance"])
            logger.info(f"[RiskGuard] 账户权益: {equity:.2f} USDT")
            if equity < Config.CIRCUIT_BREAKER:
                logger.critical(
                    f"[RiskGuard] ⚠️ 触发熔断！权益 {equity:.2f}U < {Config.CIRCUIT_BREAKER}U，执行强平并停机"
                )
                self._close_all_positions()
                self.tripped = True
                return True
        except Exception as e:
            logger.error(f"[RiskGuard] 账户查询失败: {e}")
        return False

    def _close_all_positions(self):
        """市价强平所有合约仓位"""
        try:
            positions = self.client.futures_position_information()
            for pos in positions:
                amt = float(pos.get("positionAmt", 0))
                if amt == 0:
                    continue
                sym  = pos["symbol"]
                side = "SELL" if amt > 0 else "BUY"
                qty  = abs(amt)
                self.client.futures_create_order(
                    symbol=sym,
                    side=side,
                    type="MARKET",
                    quantity=qty,
                    reduceOnly=True
                )
                logger.info(f"[RiskGuard] 已强平 {sym} 数量={qty}")
        except Exception as e:
            logger.error(f"[RiskGuard] 强平失败: {e}")

    def get_account_equity(self) -> float:
        try:
            account = self.client.futures_account()
            return float(account["totalWalletBalance"])
        except Exception:
            return Config.INITIAL_CAPITAL


# ═══════════════════════════════════════════════════════════════
# 6. EXECUTOR — 双轨执行
# ═══════════════════════════════════════════════════════════════
class Executor:
    def __init__(self, client: Client, telegram_bot: Bot):
        self.client = client
        self.bot    = telegram_bot
        # 存储待确认订单 {callback_data_key: order_params}
        self.pending_orders: dict[str, dict] = {}

    # ── A 轨：自动下单 ───────────────────────────────────────────
    def auto_trade(self, market: dict, ai_result: dict):
        symbol = market["symbol"]
        price  = market["price"]

        # 检查价格突破 24h 高点
        if price < market["high_24h"]:
            logger.info(
                f"[Executor-A] {symbol} 价格 {price:.4f} 未突破24h高点 {market['high_24h']:.4f}，跳过"
            )
            return

        try:
            # 设置杠杆
            self.client.futures_change_leverage(symbol=symbol, leverage=Config.LEVERAGE)

            # 计算下单数量（保证金 / 价格，精度保留 3 位）
            quantity = round(
                (Config.ORDER_MARGIN * Config.LEVERAGE) / price, 3
            )

            # 市价开多
            order = self.client.futures_create_order(
                symbol=symbol,
                side="BUY",
                type="MARKET",
                quantity=quantity
            )
            entry_price = float(order.get("avgPrice") or price)
            logger.info(
                f"[Executor-A] ✅ 已自动开单 {symbol} 数量={quantity} 入场={entry_price:.4f}"
            )

            # 挂硬止损单（1.5% 止损）
            stop_price = round(entry_price * (1 - Config.STOP_LOSS_PCT), 4)
            self.client.futures_create_order(
                symbol=symbol,
                side="SELL",
                type="STOP_MARKET",
                stopPrice=stop_price,
                closePosition=True
            )
            logger.info(f"[Executor-A] 止损单已挂载 止损价={stop_price:.4f}")

            # Telegram 成交通知
            msg = (
                f"🤖 <b>[A 轨 自动成交]</b>\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"标的：<code>{symbol}</code>\n"
                f"方向：做多 ▲\n"
                f"入场价：<code>{entry_price:.4f}</code>\n"
                f"数量：<code>{quantity}</code>\n"
                f"杠杆：<code>{Config.LEVERAGE}x</code>\n"
                f"止损价：<code>{stop_price:.4f}</code>（-1.5%）\n"
                f"AI评分：<code>{ai_result['score']}</code>\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"💡 {ai_result['reason']}"
            )
            asyncio.run(
                self.bot.send_message(
                    chat_id=Config.TG_CHAT_ID,
                    text=msg,
                    parse_mode="HTML"
                )
            )
        except BinanceAPIException as e:
            logger.error(f"[Executor-A] 下单失败: {e}")

    # ── B 轨：Telegram 推荐 + 一键跟单按钮 ─────────────────────
    def send_recommendation(self, market: dict, ai_result: dict, lunar: dict):
        symbol = market["symbol"]
        price  = market["price"]
        score  = ai_result["score"]
        reason = ai_result["reason"]

        # 生成唯一回调键
        ts_key = f"{symbol}_{int(time.time())}"
        self.pending_orders[ts_key] = {
            "symbol"  : symbol,
            "price"   : price,
            "score"   : score,
            "ai_reason": reason,
        }

        stop_price = round(price * (1 - Config.STOP_LOSS_PCT), 4)

        msg = (
            f"📊 <b>[B 轨 交易报告]</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"标的：<code>{symbol}</code>\n"
            f"当前价：<code>{price:.4f}</code>\n"
            f"24h 最高：<code>{market['high_24h']:.4f}</code>\n"
            f"RSI(14)：<code>{market['rsi']:.1f}</code>\n"
            f"波动率：<code>{market['vol_24h']:.3f}%</code>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🌐 AltRank：<code>{lunar['alt_rank']}</code>\n"
            f"📣 社交占比：<code>{lunar['social_volume_global']:.2f}%</code>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🧠 AI 评分：<b>{score} / 100</b>\n"
            f"💡 {reason}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📐 拟开仓参数\n"
            f"  保证金：{Config.ORDER_MARGIN} U\n"
            f"  杠杆：{Config.LEVERAGE}x\n"
            f"  止损价：{stop_price:.4f}（-1.5%）\n"
            f"  时间：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC"
        )

        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                text="⚡ 一键跟单",
                callback_data=f"trade:{ts_key}"
            )
        ]])

        asyncio.run(
            self.bot.send_message(
                chat_id=Config.TG_CHAT_ID,
                text=msg,
                parse_mode="HTML",
                reply_markup=keyboard
            )
        )
        logger.info(f"[Executor-B] {symbol} 推荐报告已发送，等待用户确认")

    # ── 处理一键跟单（Flask 回调 / Telegram 按钮回调 共用）────────
    def execute_pending(self, ts_key: str) -> str:
        params = self.pending_orders.pop(ts_key, None)
        if not params:
            return "订单已过期或不存在"
        market = {
            "symbol"  : params["symbol"],
            "price"   : params["price"],
            "high_24h": params["price"] + 1,  # 按当时价格直接执行
            "low_24h" : 0.0,
            "rsi"     : 0.0,
            "vol_24h" : 0.0,
        }
        ai_result = {"score": params["score"], "reason": params["ai_reason"]}
        self.auto_trade(market, ai_result)
        return f"已执行跟单：{params['symbol']}"


# ═══════════════════════════════════════════════════════════════
# 7. FLASK WEBHOOK SERVER — 接收按钮回调
# ═══════════════════════════════════════════════════════════════
class WebhookServer:
    def __init__(self, executor: Executor):
        self.executor = executor
        self.app = Flask(__name__)
        self._setup_routes()

    def _setup_routes(self):
        executor = self.executor

        @self.app.route("/webhook/trade", methods=["POST"])
        def handle_trade():
            data   = flask_request.get_json(force=True, silent=True) or {}
            ts_key = data.get("key", "")
            if not ts_key:
                return jsonify({"status": "error", "msg": "缺少 key"}), 400
            result = executor.execute_pending(ts_key)
            return jsonify({"status": "ok", "msg": result})

        @self.app.route("/health", methods=["GET"])
        def health():
            return jsonify({"status": "running", "system": "Intelligence Hunter V2"})

    def start(self):
        t = threading.Thread(
            target=lambda: self.app.run(
                host=Config.FLASK_HOST,
                port=Config.FLASK_PORT,
                debug=False,
                use_reloader=False
            ),
            daemon=True,
            name="FlaskWebhook"
        )
        t.start()
        logger.info(f"[Webhook] Flask 服务已启动，端口={Config.FLASK_PORT}")


# ═══════════════════════════════════════════════════════════════
# 8. TELEGRAM BUTTON HANDLER — 直接处理 inline 按钮
# ═══════════════════════════════════════════════════════════════
class TelegramHandler:
    def __init__(self, executor: Executor):
        self.executor = executor
        self.app = Application.builder().token(Config.TG_BOT_TOKEN).build()
        self.app.add_handler(CallbackQueryHandler(self._handle_callback))

    async def _handle_callback(self, update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        data = query.data or ""
        if data.startswith("trade:"):
            ts_key = data[6:]
            result = self.executor.execute_pending(ts_key)
            await query.edit_message_reply_markup(reply_markup=None)
            await context.bot.send_message(
                chat_id=Config.TG_CHAT_ID,
                text=f"✅ {result}",
                parse_mode="HTML"
            )

    def start(self):
        t = threading.Thread(
            target=self.app.run_polling,
            daemon=True,
            name="TelegramPolling"
        )
        t.start()
        logger.info("[Telegram] Bot Polling 已启动")


# ═══════════════════════════════════════════════════════════════
# 9. MAIN LOOP — 主扫描循环
# ═══════════════════════════════════════════════════════════════
SCAN_INTERVAL = 60  # 每 60 秒扫描一轮


def main():
    logger.info("=" * 60)
    logger.info("  Intelligence Hunter V2 启动中...")
    logger.info("=" * 60)

    # 初始化各模块
    client  = Client(Config.BINANCE_KEY, Config.BINANCE_SECRET)
    bot     = Bot(token=Config.TG_BOT_TOKEN)

    data_hub  = DataHub(client)
    lunar_api = LunarCrush()
    brain     = Brain()
    guard     = RiskGuard(client)
    executor  = Executor(client, bot)
    webhook   = WebhookServer(executor)
    tg_handler = TelegramHandler(executor)

    # 启动后台服务
    data_hub.start()
    webhook.start()
    tg_handler.start()

    # 等待 WebSocket 连接稳定
    logger.info("[Main] 等待 WebSocket 稳定（10s）...")
    time.sleep(10)

    # 启动通知
    try:
        asyncio.run(bot.send_message(
            chat_id=Config.TG_CHAT_ID,
            text=(
                "🚀 <b>Intelligence Hunter V2 已上线</b>\n"
                f"监控标的：{', '.join(Config.SYMBOLS)}\n"
                f"初始资金：{Config.INITIAL_CAPITAL} USDT\n"
                f"熔断阈值：{Config.CIRCUIT_BREAKER} USDT\n"
                f"Flask 端口：{Config.FLASK_PORT}"
            ),
            parse_mode="HTML"
        ))
    except Exception as e:
        logger.warning(f"[Main] 启动通知发送失败: {e}")

    logger.info("[Main] 主扫描循环启动，间隔={SCAN_INTERVAL}s")

    while True:
        try:
            # 风控熔断检查
            if guard.check_circuit_breaker():
                logger.critical("[Main] 系统已熔断，停止扫描")
                break

            for symbol in Config.SYMBOLS:
                try:
                    market = data_hub.snapshot(symbol)
                    price  = market["price"]
                    if price == 0.0:
                        logger.warning(f"[Main] {symbol} 价格为 0，跳过本轮")
                        continue

                    # 拉取社交情报
                    lunar = lunar_api.fetch(symbol)

                    # AI 评分
                    ai_result = brain.get_ai_score(market, lunar)
                    score     = ai_result["score"]

                    # 双轨逻辑
                    if score >= Config.AUTO_THRESHOLD:
                        logger.info(f"[Main] {symbol} 触发 A 轨 (score={score})")
                        executor.auto_trade(market, ai_result)

                    elif Config.REC_THRESHOLD < score < Config.AUTO_THRESHOLD:
                        logger.info(f"[Main] {symbol} 触发 B 轨 (score={score})")
                        executor.send_recommendation(market, ai_result, lunar)

                    else:
                        logger.info(
                            f"[Main] {symbol} 评分={score} 低于阈值，观望"
                        )

                    # 每个标的之间间隔 2 秒，避免 API 频率限制
                    time.sleep(2)

                except Exception as sym_err:
                    logger.error(f"[Main] {symbol} 处理异常: {sym_err}")

            logger.info(f"[Main] 本轮扫描完成，休眠 {SCAN_INTERVAL}s")
            time.sleep(SCAN_INTERVAL)

        except KeyboardInterrupt:
            logger.info("[Main] 用户中断，正在退出...")
            data_hub.stop()
            break
        except Exception as e:
            logger.error(f"[Main] 主循环异常: {e}，5s 后重试")
            time.sleep(5)


if __name__ == "__main__":
    main()
