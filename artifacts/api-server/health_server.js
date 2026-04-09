const http = require('http');
const PORT = process.env.PORT || 8080;

const server = http.createServer((req, res) => {
  res.writeHead(200, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify({ status: 'ok', service: 'sovereign-hunter-relay', port: PORT }));
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`[relay] health server listening on port ${PORT}`);
});
