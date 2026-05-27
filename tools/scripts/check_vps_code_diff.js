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

  // Check python-ai Dockerfile on VPS
  console.log('=== 1. PYTHON-AI DOCKERFILE ===');
  let r = await exec(conn, 'cat /opt/trading-system/python-ai/Dockerfile');
  console.log(r.out + '\n');

  console.log('=== 2. PYTHON-AI: all source files ===');
  r = await exec(conn, 'find /opt/trading-system/python-ai/src -type f -name "*.py" 2>/dev/null');
  console.log(r.out + '\n');

  console.log('=== 3. PYTHON-AI: model_inference.py ===');
  r = await exec(conn, 'cat /opt/trading-system/python-ai/src/model_inference.py 2>/dev/null');
  console.log(r.out + '\n');

  console.log('=== 4. PYTHON-AI: feature_engine.py ===');
  r = await exec(conn, 'cat /opt/trading-system/python-ai/src/feature_engine.py 2>/dev/null');
  console.log(r.out + '\n');

  console.log('=== 5. PYTHON-AI: signal_client.py ===');
  r = await exec(conn, 'cat /opt/trading-system/python-ai/src/signal_client.py 2>/dev/null');
  console.log(r.out + '\n');

  console.log('=== 6. TS-ENGINE: source files on VPS ===');
  r = await exec(conn, 'ls -la /opt/trading-system/ts-engine/src/ 2>/dev/null');
  console.log(r.out + '\n');

  console.log('=== 7. TS-ENGINE: signal-router.js on VPS (check paperTrading logic) ===');
  r = await exec(conn, 'docker exec trading-system-ts-engine-1 grep -n "paperTrading\|PaperTrading" dist/signal-router.js 2>/dev/null | head -10');
  console.log(r.out + '\n');

  console.log('=== 8. TS-ENGINE: paper-trading adapter on VPS ===');
  r = await exec(conn, 'docker exec trading-system-ts-engine-1 grep -n "class PaperTrading\|registerDex.*paper\|PAPER_TRADING" dist/dex/paper-trading.js 2>/dev/null | head -10');
  console.log(r.out + '\n');

  console.log('=== 9. Check for any other strategy-related files/configs ===');
  r = await exec(conn, 'find /opt/trading-system -name "*.py" -path "*/strategies/*" 2>/dev/null; find /opt/trading-system -name "*.onnx" -o -name "*.pkl" -o -name "*.h5" 2>/dev/null');
  console.log(r.out + '\n');

  console.log('=== 10. Check full compose file for any other services ===');
  r = await exec(conn, 'cat /opt/trading-system/docker-compose.yml 2>/dev/null');
  console.log(r.out + '\n');

  conn.end();
}

main().catch(err => { console.error('❌ FAILED:', err.message); process.exit(1); });
