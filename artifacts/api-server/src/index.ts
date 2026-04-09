import app from "./app";
import { logger } from "./lib/logger";
import { spawn } from "child_process";
import path from "path";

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

  if (process.env["NODE_ENV"] === "production") {
    const workspaceRoot = path.resolve(__dirname, "../../../../");
    const botEnv = { ...process.env, BOT_MODE: "subprocess" };
    logger.info("Production mode: spawning Sovereign Hunter Python bot...");
    const bot = spawn("python3.11", ["radar_probe.py"], {
      cwd: workspaceRoot,
      env: botEnv,
      stdio: "inherit",
    });
    bot.on("error", (err) => {
      logger.error({ err }, "Python bot failed to start");
    });
    bot.on("exit", (code, signal) => {
      logger.warn({ code, signal }, "Python bot exited — restarting in 10s");
      setTimeout(() => {
        const restart = spawn("python3.11", ["radar_probe.py"], {
          cwd: workspaceRoot,
          env: botEnv,
          stdio: "inherit",
        });
        restart.on("error", (e) => logger.error({ e }, "Bot restart error"));
      }, 10000);
    });
  }
});
