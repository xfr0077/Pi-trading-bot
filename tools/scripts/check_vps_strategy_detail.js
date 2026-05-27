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

  // Check strategies __init__.py on VPS (is it importing runner.py? Is it using StrategyRunner?)
  console.log('=== 1. STRATEGIES __init__.py ===');
  let r = await exec(conn, 'cat /opt/trading-system/python-ai/src/strategies/__init__.py');
  console.log(r.out + '\n');

  // Check if StrategyRunner is being used anywhere in the VPS code
  console.log('=== 2. Check if runner.py is used ===');
  r = await exec(conn, 'grep -rn "StrategyRunner\|runner" /opt/trading-system/python-ai/src/main.py 2>/dev/null');
  console.log(r.out || '(not used)\n');

  // Confirm what main.py actually imports
  console.log('=== 3. Main.py imports ===');
  r = await exec(conn, 'grep "^from\|^import" /opt/trading-system/python-ai/src/main.py');
  console.log(r.out + '\n');

  // Check model.onnx details - what was it trained for
  console.log('=== 4. Model file info ===');
  r = await exec(conn, 'docker exec trading-system-python-ai-1 python3 -c "import onnxruntime as ort; s=ort.InferenceSession(\'/app/models/model.onnx\',providers=[\'CPUExecutionProvider\']); print(\'Inputs:\',[(i.name,i.shape,i.type) for i in s.get_inputs()]); print(\'Outputs:\',[(o.name,o.shape,o.type) for o in s.get_outputs()]); print(\'Providers:\',s.get_providers())" 2>/dev/null');
  console.log(r.out + '\n');

  // Check if there were previously different services/containers
  console.log('=== 5. Docker history ===');
  r = await exec(conn, 'docker ps -a --format "table {{.Names}}\t{{.Image}}\t{{.CreatedAt}}\t{{.Status}}"');
  console.log(r.out + '\n');

  // Check redis data (what's being fed to the AI)
  console.log('=== 6. Redis keys ===');
  r = await exec(conn, 'docker exec trading-system-redis-1 redis-cli keys "*" 2>/dev/null | head -30');
  console.log(r.out + '\n');

  // Check what market data structure looks like
  console.log('=== 7. Sample market data from Redis ===');
  r = await exec(conn, 'docker exec trading-system-redis-1 redis-cli LRANGE "ETH_USDT_Perp:market_data" 0 1 2>/dev/null | head -20 || docker exec trading-system-redis-1 redis-cli GET "ETH_USDT_Perp" 2>/dev/null | head -20');
  console.log(r.out + '\n');

  // Check git log or deployment history
  console.log('=== 8. Check git or deploy history ===');
  r = await exec(conn, 'cd /opt/trading-system && git log --oneline -20 2>/dev/null || echo "No git history"');
  console.log(r.out + '\n');

  // Check docker image history
  console.log('=== 9. Python AI image build history ===');
  r = await exec(conn, 'docker images --format "table {{.Repository}}\t{{.Tag}}\t{{.CreatedAt}}\t{{.Size}}"');
  console.log(r.out + '\n');

  conn.end();
}

main().catch(err => { console.error('❌ FAILED:', err.message); process.exit(1); });
