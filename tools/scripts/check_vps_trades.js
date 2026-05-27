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

  // Dashboard full status
  let r = await exec(conn, 'curl -s http://localhost:80/api/status | python3 -m json.tool 2>/dev/null || curl -s http://localhost:80/api/status');
  console.log('=== DASHBOARD STATUS ===\n' + r.out + '\n');

  // Dashboard positions
  r = await exec(conn, 'curl -s http://localhost:80/api/positions 2>/dev/null | python3 -m json.tool 2>/dev/null || curl -s http://localhost:80/api/positions || echo "no /api/positions"');
  console.log('=== POSITIONS ===\n' + r.out + '\n');

  // Dashboard fills
  r = await exec(conn, 'curl -s http://localhost:80/api/fills 2>/dev/null | python3 -m json.tool 2>/dev/null || curl -s http://localhost:80/api/fills || echo "no /api/fills"');
  console.log('=== FILLS ===\n' + r.out + '\n');

  // Dashboard orders
  r = await exec(conn, 'curl -s http://localhost:80/api/orders 2>/dev/null | python3 -m json.tool 2>/dev/null || curl -s http://localhost:80/api/orders || echo "no /api/orders"');
  console.log('=== ORDERS ===\n' + r.out + '\n');

  // Dashboard metrics
  r = await exec(conn, 'curl -s http://localhost:80/api/metrics 2>/dev/null | python3 -m json.tool 2>/dev/null || curl -s http://localhost:80/api/metrics || echo "no /api/metrics"');
  console.log('=== METRICS ===\n' + r.out + '\n');

  // Dashboard signals
  r = await exec(conn, 'curl -s http://localhost:80/api/signals 2>/dev/null | python3 -m json.tool 2>/dev/null || curl -s http://localhost:80/api/signals || echo "no /api/signals"');
  console.log('=== SIGNALS ===\n' + r.out + '\n');

  conn.end();
}

main().catch(err => { console.error('❌ FAILED:', err.message); process.exit(1); });
