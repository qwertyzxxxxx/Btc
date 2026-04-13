import app from "./app";
import { logger } from "./lib/logger";
import { spawn, type ChildProcess } from "child_process";
import path from "path";
import fs from "fs";

const rawPort = process.env["PORT"];

if (!rawPort) {
  throw new Error(
    "PORT environment variable is required but was not provided.",
  );
}

const port = Number(rawPort);

if (Number.isNaN(port) || port <= 0) {
  throw new Error(`Invalid PORT value: "${rawPort}"`);
}

// ─────────────────────────────────────────────
// 信号猎手子进程管理（模块级变量，确保唯一引用）
// ─────────────────────────────────────────────
const PROJECT_ROOT  = path.resolve(import.meta.dirname, "../../..");
const HUNTER_SCRIPT = path.join(PROJECT_ROOT, "hunter", "main.py");

let _bot:          ChildProcess | null = null;
let _restartCount: number = 0;
let _shuttingDown: boolean = false;

// Node.js 退出时主动杀掉 Python 子进程
// 确保 Python 有机会释放 /tmp/signal_hunter.lock
function _shutdown(signal: string) {
  if (_shuttingDown) return;
  _shuttingDown = true;
  logger.info({ signal }, "[Signal Hunter] 收到终止信号，正在关闭子进程...");
  if (_bot && !_bot.killed) {
    _bot.kill("SIGTERM");
  }
  // 给 Python 最多 3s 清理，然后强制退出
  setTimeout(() => process.exit(0), 3000);
}

process.on("SIGTERM", () => _shutdown("SIGTERM"));
process.on("SIGINT",  () => _shutdown("SIGINT"));

function _launch(): void {
  if (_shuttingDown) return;

  _bot = spawn("python3.11", [HUNTER_SCRIPT], {
    cwd:   PROJECT_ROOT,
    // stdout → 继承到控制台（Python 自己写 bot.log）
    // stderr → 管道转发给 Node 错误日志
    stdio: ["ignore", "inherit", "pipe"],
  });

  _bot.stderr?.on("data", (chunk: Buffer) => {
    process.stderr.write(chunk);
  });

  _bot.on("spawn", () => {
    logger.info({ pid: _bot?.pid }, "[Signal Hunter] 已启动");
  });

  _bot.on("exit", (code, signal) => {
    if (_shuttingDown) return;  // 正常关机，不重启

    if (code !== 0 && _restartCount < 10) {
      _restartCount++;
      const delay = Math.min(10_000 * _restartCount, 60_000);
      logger.warn(
        { code, signal, restartCount: _restartCount, delayMs: delay },
        "[Signal Hunter] 异常退出，将自动重启"
      );
      setTimeout(_launch, delay);
    } else if (code === 0) {
      logger.info("[Signal Hunter] 正常退出");
    } else {
      logger.error({ restartCount: _restartCount }, "[Signal Hunter] 重启次数超限，停止重启");
    }
  });

  _bot.on("error", (err) => {
    logger.error({ err }, "[Signal Hunter] 启动失败");
  });
}

function startSignalHunter(): void {
  if (!fs.existsSync(HUNTER_SCRIPT)) {
    logger.warn({ path: HUNTER_SCRIPT }, "[Signal Hunter] 脚本不存在，跳过启动");
    return;
  }
  logger.info("[Signal Hunter] 启动中...");
  _launch();
}

// ─────────────────────────────────────────────
// HTTP 服务器启动
// ─────────────────────────────────────────────
app.listen(port, (err) => {
  if (err) {
    logger.error({ err }, "Error listening on port");
    process.exit(1);
  }

  logger.info({ port }, "Server listening");
  startSignalHunter();
});
