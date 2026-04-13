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

app.listen(port, (err) => {
  if (err) {
    logger.error({ err }, "Error listening on port");
    process.exit(1);
  }

  logger.info({ port }, "Server listening");

  // 启动信号猎手机器人（作为子进程随服务器一起运行）
  startSignalHunter();
});

// ─────────────────────────────────────────────
// 信号猎手自动启动 + 崩溃自动重启
// ─────────────────────────────────────────────
const PROJECT_ROOT = path.resolve(import.meta.dirname, "../../..");
const HUNTER_SCRIPT = path.join(PROJECT_ROOT, "hunter", "main.py");

function startSignalHunter(): void {
  // 检查脚本是否存在
  if (!fs.existsSync(HUNTER_SCRIPT)) {
    logger.warn({ path: HUNTER_SCRIPT }, "[Signal Hunter] 脚本不存在，跳过启动");
    return;
  }

  logger.info("[Signal Hunter] 启动中...");

  let bot: ChildProcess | null = null;
  let restartCount = 0;

  const launch = () => {
    bot = spawn("python3.11", [HUNTER_SCRIPT], {
      cwd:   PROJECT_ROOT,
      // stdout → 继承到 API 服务器控制台（Python 自己写 bot.log）
      // stderr → 管道接收错误，转发给 API 服务器日志
      stdio: ["ignore", "inherit", "pipe"],
    });

    // 把 Python 的 stderr 转给 API 服务器的错误日志
    bot.stderr?.on("data", (chunk: Buffer) => {
      process.stderr.write(chunk);
    });

    bot.on("spawn", () => {
      logger.info({ pid: bot?.pid }, "[Signal Hunter] 已启动");
    });

    bot.on("exit", (code, signal) => {
      // 非正常退出时自动重启（最多重启10次）
      if (code !== 0 && restartCount < 10) {
        restartCount++;
        const delay = Math.min(10_000 * restartCount, 60_000); // 递增延迟，最多60s
        logger.warn(
          { code, signal, restartCount, delayMs: delay },
          "[Signal Hunter] 异常退出，将自动重启"
        );
        setTimeout(launch, delay);
      } else if (code === 0) {
        logger.info("[Signal Hunter] 正常退出");
      } else {
        logger.error({ restartCount }, "[Signal Hunter] 重启次数超限，停止重启");
      }
    });

    bot.on("error", (err) => {
      logger.error({ err }, "[Signal Hunter] 启动失败");
    });
  };

  launch();
}
