import http from 'http';
import { spawn } from 'child_process';
import { fileURLToPath } from 'url';
import path from 'path';

const PORT = process.env.PORT || 8080;
const IS_PROD = process.env.REPLIT_DEPLOYMENT === '1';
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '..', '..');

// ── 启动 Python 机器人（仅生产环境）──────────────────────
let botProcess = null;

function startBot() {
  console.log('[bot] 启动 hunter/main.py ...');
  botProcess = spawn('python3.11', ['hunter/main.py'], {
    cwd: ROOT,
    stdio: 'inherit',
    env: { ...process.env },
  });

  botProcess.on('exit', (code, signal) => {
    console.log(`[bot] 进程退出 code=${code} signal=${signal}，5秒后重启...`);
    botProcess = null;
    setTimeout(startBot, 5000);
  });

  botProcess.on('error', (err) => {
    console.error('[bot] 启动失败:', err.message);
    botProcess = null;
    setTimeout(startBot, 5000);
  });
}

if (IS_PROD) {
  startBot();
} else {
  console.log('[bot] 开发环境：不自动启动机器人，避免与 dev workflow 双开重复推送');
}

// ── 健康检查 HTTP 服务 ──────────────────────────────────
const server = http.createServer((req, res) => {
  res.writeHead(200, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify({
    status: 'ok',
    service: 'sovereign-hunter',
    env: IS_PROD ? 'production' : 'development',
    bot: IS_PROD ? (botProcess ? 'running' : 'restarting') : 'managed-by-dev-workflow',
    pid: botProcess ? botProcess.pid : null,
  }));
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`[relay] health server listening on port ${PORT} (${IS_PROD ? 'production' : 'development'})`);
});
