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

  // Docker env vars inside the container
  let r = await exec(conn, `echo "=== TS-ENGINE ENV ===" && docker inspect trading-system-ts-engine-1 --format='{{range .Config.Env}}{{println .}}{{end}}' | grep -E "PAPER|DEX|PROVIDER"`);
  console.log(r.out + '\n');

  r = await exec(conn, `echo "=== COMPOSE FILE ===" && cat /opt/trading-system/docker-compose.yml 2>/dev/null | head -80`);
  console.log(r.out + '\n');

  // Check the actual .env content used by the container
  r = await exec(conn, `echo "=== DOCKER EXEC ENV ===" && docker exec trading-system-ts-engine-1 env | grep -E "PAPER|DEX|PROVIDER"`);
  console.log(r.out + '\n');

  // Lighter API: check actual positions
  r = await exec(conn, `echo "=== LIGHTER POSITIONS (via curl) ===" && curl -sf "https://mainnet.zklighter.elliot.ai/v1/position?account_index=725539" -H "Content-Type: application/json" 2>/dev/null | head -500`);
  console.log(r.out + '\n');

  // Trade history from sqlite
  r = await exec(conn, `echo "=== TRADES DB ===" && ls -la /opt/trading-system/data/ 2>/dev/null; docker exec trading-system-ts-engine-1 ls -la /data/ 2>/dev/null`);
  console.log(r.out + '\n');

  // Check the check-vps2.js (might have more info)
  r = await exec(conn, `echo "=== CHECK-VPS2 ===" && node /opt/trading-system/deploy-scripts/check-vps2.js 2>&1 || echo "Script not found"`);
  console.log(r.out + '\n');

  conn.end();
}

main().catch(err => { console.error('❌ FAILED:', err.message); process.exit(1); });
