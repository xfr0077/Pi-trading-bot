const { Client } = require('../../src/ts-engine/node_modules/ssh2');

async function exec(conn, cmd) {
  return new Promise((resolve, reject) => {
    conn.exec(cmd, (err, stream) => {
      if (err) return reject(err);
      let out = '';
      stream.on('close', (code) => resolve({ out: out.trim(), code }));
      stream.on('data', d => out += d.toString());
      stream.stderr.on('data', d => out += d.toString());
    });
  });
}

async function main() {
  const conn = new Client();
  await new Promise((resolve, reject) => {
    conn.on('ready', resolve).on('error', reject)
      .connect({ host: '43.247.132.103', port: 22, username: 'root', password: '1TvHidSDi4eKJSoi' });
  });

  console.log('✅ SSH Connected to VPS\n');

  // System info
  let r = await exec(conn, 'echo "=== UPTIME ===" && uptime && echo "=== DISK ===" && df -h / && echo "=== MEM ===" && free -h');
  console.log(r.out);

  // Docker status
  r = await exec(conn, 'echo "=== DOCKER PS ===" && docker ps -a 2>/dev/null || echo "Docker not running"');
  console.log(r.out);

  // Services / processes
  r = await exec(conn, 'echo "=== KEY PROCESSES ===" && ps aux | grep -iE "(node|python|ts-engine|trading)" | grep -v grep');
  console.log(r.out);

  // Docker compose status
  r = await exec(conn, 'echo "=== COMPOSE STATUS ===" && cd /opt/trading-system && docker compose ps 2>/dev/null || echo "No compose"');
  console.log(r.out);

  // env config
  r = await exec(conn, 'echo "=== ENV CONFIG ===" && grep -E "DEX_PROVIDER|PAPER_TRADING|DEX_ENV|SYMBOLS" /opt/trading-system/.env 2>/dev/null || echo "No .env found"');
  console.log(r.out);

  // dashboard status
  r = await exec(conn, 'echo "=== DASHBOARD STATUS ===" && curl -sf http://localhost:3000/api/status 2>/dev/null || echo "Dashboard not responding"');
  console.log(r.out);

  // gRPC port
  r = await exec(conn, 'echo "=== gRPC PORT ===" && ss -tlnp | grep 50051 2>/dev/null || netstat -tlnp 2>/dev/null | grep 50051 || echo "gRPC port not listening"');
  console.log(r.out);

  // Check paper-trading or real
  r = await exec(conn, 'echo "=== TRADING MODE ===" && grep PAPER_TRADING /opt/trading-system/.env 2>/dev/null || grep DEX_PROVIDER /opt/trading-system/.env 2>/dev/null || echo "Unknown mode"');
  console.log(r.out);

  conn.end();
}

main().catch(err => { console.error('❌ FAILED:', err.message); process.exit(1); });
