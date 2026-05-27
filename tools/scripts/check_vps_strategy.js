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

  console.log('=== 1. ALL RUNNING CONTAINERS ===');
  let r = await exec(conn, 'docker ps -a --format "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"');
  console.log(r.out + '\n');

  console.log('=== 2. ALL PROCESSES (non-system) ===');
  r = await exec(conn, 'ps aux --sort=-%mem | grep -v -E "\\[|sd-pam|unattended|hermes" | head -20');
  console.log(r.out + '\n');

  console.log('=== 3. PYTHON-AI CONTAINER: what code is running ===');
  r = await exec(conn, 'docker exec trading-system-python-ai-1 ls -la /app/ 2>/dev/null');
  console.log(r.out + '\n');

  console.log('=== 4. PYTHON-AI: main.py source ===');
  r = await exec(conn, 'docker exec trading-system-python-ai-1 cat /app/src/main.py 2>/dev/null | head -60');
  console.log(r.out + '\n');

  console.log('=== 5. PYTHON-AI: config ===');
  r = await exec(conn, 'docker exec trading-system-python-ai-1 cat /app/src/config.py 2>/dev/null');
  console.log(r.out + '\n');

  console.log('=== 6. PYTHON-AI: model files ===');
  r = await exec(conn, 'docker exec trading-system-python-ai-1 ls -la /app/models/ 2>/dev/null || echo "No models dir"');
  console.log(r.out + '\n');

  console.log('=== 7. PYTHON-AI: strategy files ===');
  r = await exec(conn, 'docker exec trading-system-python-ai-1 ls -la /app/src/strategies/ 2>/dev/null || echo "No strategies dir"');
  console.log(r.out + '\n');

  console.log('=== 8. PYTHON-AI: full process info ===');
  r = await exec(conn, 'docker top trading-system-python-ai-1 2>/dev/null | head -5');
  console.log(r.out + '\n');

  console.log('=== 9. TS-ENGINE: .env inside ===');
  r = await exec(conn, 'docker exec trading-system-ts-engine-1 env 2>/dev/null | sort');
  console.log(r.out + '\n');

  console.log('=== 10. CHECK ts-test container ===');
  r = await exec(conn, 'docker logs ts-test --tail 30 2>&1');
  console.log(r.out + '\n');

  conn.end();
}

main().catch(err => { console.error('❌ FAILED:', err.message); process.exit(1); });
