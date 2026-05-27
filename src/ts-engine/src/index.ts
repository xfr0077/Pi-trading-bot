import dotenv from 'dotenv';
import { SignalRouter } from './signal-router';
import { loadConfig } from './config';

// 注册所有 DEX Adapter
import './dex/hyperliquid';
import './dex/lighter';
import './dex/paper-trading';

dotenv.config();

// Polyfill WebSocket for Node 20
if (typeof globalThis.WebSocket === 'undefined') {
  const { WebSocket } = require('ws');
  (globalThis as { WebSocket: typeof WebSocket }).WebSocket = WebSocket;
}

async function main() {
  const config = loadConfig();
  // 根据配置自动选择 DEX
  const router = new SignalRouter(config);

  // Redis 可选: 用于行情归档和历史回退, 没有也能正常运�?
  let redis: any = null;
  if (config.redisUrl) {
    const Redis = require('ioredis');
    redis = new Redis(config.redisUrl);
    redis.on('error', (err: Error) => {
      console.error('[Redis] Connection error (non-fatal):', err.message);
    });
  }

  try {
    await router.initializeMarketData(redis);
  } catch (err) {
    console.error('[Main] Market data init failed (non-fatal):', err);
  }

  const server = await router.startServer(config.grpcPort, config.grpcTlsEnabled);
  console.log(`TS Engine started on port ${config.grpcPort} (dex: ${config.dexProvider}, env: ${config.env})`);

  const { startDashboard } = await import('./dashboard');
  startDashboard(router, config.dashboardPort, config);

  // Background init with exponential backoff retry
  (async function retryInit() {
    let attempt = 1;
    // eslint-disable-next-line no-constant-condition
    while (true) {
      try {
        await router.initialize();
        console.log('[Main] DEX adapter init succeeded');
        return;
      } catch (err) {
        const delay = Math.min(10000 * Math.pow(2, attempt - 1), 120000);
        console.error(`[Main] init attempt ${attempt} failed, retrying in ${delay / 1000}s:`, (err as Error).message);
        await new Promise(r => setTimeout(r, delay));
        attempt++;
      }
    }
  })();

  process.on('unhandledRejection', (reason, promise) => {
    console.error('[Main] Unhandled Rejection at:', promise, 'reason:', reason);
  });
  process.on('uncaughtException', (err) => {
    console.error('[Main] Uncaught Exception:', err.message);
    console.error(err.stack);
  });

  process.on('SIGTERM', () => {
    console.log('SIGTERM received, shutting down...');
    router.stop();
    if (redis) redis.disconnect();
    server.forceShutdown();
  });

  process.on('SIGINT', () => {
    console.log('SIGINT received, shutting down...');
    router.stop();
    if (redis) redis.disconnect();
    server.forceShutdown();
  });
}

main();
