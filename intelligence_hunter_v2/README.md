# Intelligence Hunter V2 — 运行指南

## 目录结构

```
intelligence_hunter_v2/
├── requirements.txt   # Python 依赖
├── main.py            # 主程序（全部逻辑）
└── README.md          # 本文档
```

## 密钥配置（已在 Replit Secrets 设置）

| Secret 名称        | 说明                        |
|--------------------|-----------------------------|
| BINANCE_KEY        | 币安合约 API Key             |
| BINANCE_SECRET     | 币安合约 API Secret          |
| LUNAR_KEY          | LunarCrush v4 Bearer Token  |
| GEMINI_API_KEY     | Google Gemini Pro API Key   |
| TELEGRAM_BOT_TOKEN | Telegram Bot Token          |
| TELEGRAM_CHAT_ID   | 接收消息的 Chat ID           |

> ⚠️ 币安账户需开启合约交易权限，且 API Key 需开启合约读写权限。

## 安装依赖

```bash
pip install -r requirements.txt
```

## 启动系统

```bash
python main.py
```

## 系统架构说明

### 数据流

```
Binance WebSocket → DataHub (价格/RSI/波动率)
                         ↓
LunarCrush API   → 社交情报 (AltRank/社交占比)
                         ↓
                     Brain (Gemini AI 评分)
                         ↓
         ┌───────────────┴───────────────┐
     score ≥ 85                   70 < score < 85
  价格突破24h高点
         ↓                              ↓
   A 轨 自动下单               B 轨 Telegram 推荐报告
  500U 保证金 5x 杠杆           + 一键跟单按钮
  挂载 1.5% 止损单
```

### 风控熔断

账户总权益 < 4500 USDT 时自动：
1. 市价强平所有合约仓位
2. 停止主扫描循环

### Flask Webhook 服务

Flask 服务运行在端口 `5000`，提供两个接口：

**一键跟单接口（Telegram 按钮回调）**
```
POST /webhook/trade
Content-Type: application/json
{"key": "<ts_key>"}
```

**健康检查**
```
GET /health
```

### Telegram 按钮跟单流程

1. B 轨推荐报告发出，消息底部附带【⚡ 一键跟单】按钮
2. 点击按钮后，系统自动触发与 A 轨相同的下单逻辑
3. 成交后 Telegram 发送成交确认通知

## 监控标的

| 标的       | 说明         |
|------------|--------------|
| BTCUSDT    | 比特币       |
| SOLUSDT    | Solana       |
| TAOUSDT    | Bittensor    |
| POLYXUSDT  | Polymesh     |
| XAUTUSDT   | 黄金代币     |
| QQQUSDT    | 纳指锚定物   |

## 日志示例

```
2024-01-01 12:00:00 [INFO]  IHV2 — Intelligence Hunter V2 启动中...
2024-01-01 12:00:05 [INFO]  DataHub — BTCUSDT K 线初始化完成，共 100 根
2024-01-01 12:00:10 [INFO]  DataHub — WebSocket 已连接
2024-01-01 12:00:15 [INFO]  LunarCrush — BTCUSDT AltRank 变化: 5 → 3 ↑ 上升
2024-01-01 12:00:20 [INFO]  Brain — BTCUSDT AI 评分=88 | RSI适中，价格逼近高点，社交热度上升
2024-01-01 12:00:20 [INFO]  Main — BTCUSDT 触发 A 轨 (score=88)
2024-01-01 12:00:21 [INFO]  Executor-A — ✅ 已自动开单 BTCUSDT 数量=0.012 入场=43250.00
```
