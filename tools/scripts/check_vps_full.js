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

  console.log('✅ Connected\n');

  // Full .env
  let r = await exec(conn, 'cat /opt/trading-system/.env 2>/dev/null || echo "NO ENV"');
  console.log('=== VPS .env ===\n' + r.out + '\n');

  // Container logs (last 20 lines each)
  r = await exec(conn, 'echo "=== TS-ENGINE LOGS (last 20) ===" && docker logs trading-system-ts-engine-1 --tail 20 2>&1');
  console.log(r.out + '\n');

  r = await exec(conn, 'echo "=== PYTHON-AI LOGS (last 20) ===" && docker logs trading-system-python-ai-1 --tail 20 2>&1');
  console.log(r.out + '\n');

  // Check what dashboard port
  r = await exec(conn, 'echo "=== PORTS ===" && ss -tlnp | grep -E "3000|50051|80|8920"');
  console.log(r.out + '\n');

  // Check if any positions exist
  r = await exec(conn, 'echo "=== check lighter connection ===" && curl -sf http://localhost:80/api/status 2>/dev/null || echo "No internal API response"');
  console.log(r.out + '\n');

  conn.end();
}

main().catch(err => { console.error('❌ FAILED:', err.message); process.exit(1); });
