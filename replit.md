# Workspace

## Overview

pnpm workspace monorepo using TypeScript. Each package manages its own dependencies.

## Stack

- **Monorepo tool**: pnpm workspaces
- **Node.js version**: 24
- **Package manager**: pnpm
- **TypeScript version**: 5.9
- **API framework**: Express 5
- **Database**: PostgreSQL + Drizzle ORM
- **Validation**: Zod (`zod/v4`), `drizzle-zod`
- **API codegen**: Orval (from OpenAPI spec)
- **Build**: esbuild (CJS bundle)

## Key Commands

- `pnpm run typecheck` — full typecheck across all packages
- `pnpm run build` — typecheck + build all packages
- `pnpm --filter @workspace/api-spec run codegen` — regenerate API hooks and Zod schemas from OpenAPI spec
- `pnpm --filter @workspace/db run push` — push DB schema changes (dev only)
- `pnpm --filter @workspace/api-server run dev` — run API server locally

See the `pnpm-workspace` skill for workspace structure, TypeScript setup, and package details.

## Sovereign Hunter V4.1: Macro Pulse ⭐ LATEST

四猎场宏观共振量化系统，主文件 `radar_probe.py`。

- **工作流**: `Sovereign Hunter V4.1`（控制台模式，`autoStart: false`）
- **运行方式**: `python3.11 radar_probe.py`（调度守护进程）；加 `--now` 立即执行一次
- **调度**: 每天 16:00 WITA（巴厘岛时间 = UTC+8）自动推送《猎场日报》

### 四猎场架构
| 类 | 标的 | 作用 |
|---|---|---|
| 类1 压舱石 | BTC / ETH / SOL | 加密市场大盘强弱 |
| 类2 美股科技 | SNDK / QQQ（MUU 未上市） | 宏观风险偏好 |
| 类3 贵金属 | XAUT（黄金） | 避险信号 |
| 类4 热点猎场 | 合约涨幅榜 Vol>$50M 过滤 | Alpha 候选 |

### 宏观共振触发条件（全部满足才激活）
1. 类3 黄金涨幅 > +0.3%
2. 类1 BTC 涨幅 > +0.3%
3. 类2 美股最弱标的跌幅 > -3%（未暴跌）
4. 类4 热点中存在 AltRank<10 且 Sentiment>0 的社交 Alpha 币

### 评分制输出
- Gemini 深度审计：0-100 分
- ≥ 95 分 → 自动交易信号（5x 杠杆，10% 仓位 = 500 USDT）
- 85-94 分 → Telegram"高价值潜伏机会"提醒
- < 85 分 → 观望，记录日志

### 关键配置
- 初始资金: 5000 USDT
- 自动下单开关: `AUTO_TRADE=true`（Replit Secret）+ `BINANCE_KEY`/`BINANCE_SECRET`
- 休眠文案（共振未激活时）: "系统正在休眠，正在过滤当前市场噪音"
- 代理: iProyal 住宅轮换代理，德国出口（`_country-de`）

## Intelligence Hunter V3.1: Logic Master

事件驱动分层触发系统，位于 `intelligence_hunter_v3_1/` 目录。

- **主文件**: `intelligence_hunter_v3_1/main.py`（957 行，7 个类，37 个函数）
- **工作流**: `Intelligence Hunter V3.1`（控制台模式）
- **触发机制**: 事件驱动（价格突破24h高点 OR 5分钟波动率>1% 才进入情报层）
- **AI 推演**: Gemini 三步思维链（突破真实性 / 社交热度性质 / QQQ 联动风险）
- **输出**: 看多理由 + 风险点列表 + 操作建议（观望/关注/轻仓布局/重仓狙击）
- **行情锚点**: QQQ $615 阻力 / BTC $72000 支撑 / TAO $350 突破位

## Intelligence Hunter V3: Sovereign Edition

Python 量化交易与 AI 狙击系统，位于 `intelligence_hunter_v3/` 目录。

- **语言**: Python 3.11
- **主文件**: `intelligence_hunter_v3/main.py`（844 行，9 模块）
- **依赖**: `intelligence_hunter_v3/requirements.txt`
- **工作流**: `Intelligence Hunter V3`（控制台模式）
- **监控标的**: BTCUSDT, ETHUSDT, SOLUSDT, TAOUSDT, POLYXUSDT, XAUTUSDT, QQQUSDT
- **狙击阈值**: AI ≥ 92 + 放量突破 24h 高点（10% 仓位 5x 杠杆）
- **情报阈值**: AI ≥ 72（仅发 Telegram 简报，无跟单按钮）
- **熔断阈值**: 4500 USDT

## Intelligence Hunter V2

Python 量化交易与 AI 择时系统，位于 `intelligence_hunter_v2/` 目录。

- **语言**: Python 3.11
- **主文件**: `intelligence_hunter_v2/main.py`
- **依赖**: `intelligence_hunter_v2/requirements.txt`
- **工作流**: `Intelligence Hunter V2`（控制台模式）
- **Flask 端口**: 5000（接收 Telegram 按钮回调）
- **所需密钥**: BINANCE_KEY, BINANCE_SECRET, LUNAR_KEY, GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
- **监控标的**: BTCUSDT, SOLUSDT, TAOUSDT, POLYXUSDT, XAUTUSDT, QQQUSDT
