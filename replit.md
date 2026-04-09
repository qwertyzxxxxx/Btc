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
