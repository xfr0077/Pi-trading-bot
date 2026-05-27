const { Client } = require('ssh2');

async function exec(conn, cmd) {
  return new Promise((resolve, reject) => {
    conn.exec(cmd, (err, stream) => {
      if (err) return reject(err);
      let out = '';
      stream.on('close', (code) => {
        if (code !== 0) reject(new Error(`Exit ${code}: ${out}`));
        else resolve(out.trim());
      });
      stream.on('data', (d) => { out += d.toString(); });
      stream.stderr.on('data', (d) => { out += d.toString(); });
    });
  });
}

async function main() {
  const conn = new Client();
  await new Promise((resolve, reject) => {
    conn.on('ready', resolve).on('error', reject).connect({
      host: '43.247.132.103', port: 22, username: 'root', password: '1TvHidSDi4eKJSoi'
    });
  });

  try {
    console.log('Connected to VPS');

    // Check if we can run a simple command in the container
    const result = await exec(conn, 'docker compose exec -T ts-engine echo "Hello from container"');
    console.log('Test command result:', result);

    // Now create and run the gRPC test
    const testScript = `
      const grpc = require('@grpc/grpc-js');
      const protoLoader = require('@grpc/proto-loader');
      const path = require('path');

      const protoPath = '/app/proto/signal.proto';
      const packageDefinition = protoLoader.loadSync(protoPath, {
        keepCase: true,
        longs: String,
        enums: String,
        defaults: true,
        oneofs: true
      });
      const signalProto = grpc.loadPackageDefinition(packageDefinition).signal;

      const client = new signalProto.SignalService('localhost:50051', grpc.credentials.createInsecure());

      const signal = {
        signal_id: 'test-signal-' + Date.now(),
        symbol: 'BTC_USDT_Perp',
        action: 'long',
        stop_loss: 60000,
        take_profit: 75000,
        confidence: 85,
        position_size: 0.01,
        timestamp: Date.now(),
        signal_price: 66666,
        max_slippage_bps: 10,
        order_type: 'limit',
        order_ttl_ms: 5000
      };

      console.log('Sending signal:', JSON.stringify(signal, null, 2));

      return new Promise((resolve, reject) => {
        client.SendSignal(signal, (err, response) => {
          if (err) {
            console.error('RPC error:', err);
            reject(err);
          } else {
            console.log('Response:', response);
            resolve(response);
          }
          client.close();
        });
      });
    `;

    // Write the test script to a file in the container
    await exec(conn, `docker compose exec -T ts-engine sh -c 'echo \\\"${testScript.replace(/\\"/g, '\\\\\\"')}\\\" > /opt/test-signal.js'`);

    // Run the test script
    const testResult = await exec(conn, 'docker compose exec -T ts-engine node /opt/test-signal.js');
    console.log('Test result:', testResult);

  } finally {
    conn.end();
  }
}

main().catch(err => {
  console.error('FAILED:', err.message);
  process.exit(1);
});