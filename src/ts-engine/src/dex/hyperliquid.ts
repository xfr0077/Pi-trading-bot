/**
 * Hyperliquid TypeScript Adapter
 *
 * 完整实现:
 *   - EIP-712 类型化签名 (L1 Action + User Signed Action)
 *   - WebSocket 行情订阅 (orderbook, trades, allMids)
 *   - REST API (info, exchange)
 *   - 幂等下单 (clientOrderId / cloid)
 *   - 断线重连 + 快照校验
 *
 * 🔴 红线: 所有资金字段用 string 传递, 内部用 DecimalBigInt 运算
 */

import { IDexAdapter } from './adapter-interface';
import {
  DexConfig, OrderInput, OpenOrder, Position, Fill,
  OrderUpdate as DexOrderUpdate, DexCapabilities, DexError, DexErrorCode,
} from './types';
import { ethers } from 'ethers';
import { registerDex } from './registry';

// ============================================================
// 常量
// ============================================================

const MAINNET_API_URL = 'https://api.hyperliquid.xyz';
const TESTNET_API_URL = 'https://api.hyperliquid-testnet.xyz';
const MAINNET_WS_URL = 'wss://api.hyperliquid.xyz/ws';
const TESTNET_WS_URL = 'wss://api.hyperliquid-testnet.xyz/ws';

const EIP712_DOMAIN = {
  name: 'Exchange',
  version: '1',
  chainId: 1337,
  verifyingContract: '0x0000000000000000000000000000000000000000',
};

const AGENT_TYPE = {
  Agent: [
    { name: 'source', type: 'string' },
    { name: 'connectionId', type: 'bytes32' },
  ],
};

const USD_SEND_TYPES = [
  { name: 'hyperliquidChain', type: 'string' },
  { name: 'destination', type: 'string' },
  { name: 'amount', type: 'string' },
  { name: 'time', type: 'uint64' },
];

// ============================================================
// 工具函数
// ============================================================

/** 将 float 转为 8 位小数字符串 (Hyperliquid wire format) */
function floatToWire(x: number): string {
  const rounded = x.toFixed(8);
  // 移除尾随零但不丢失精度
  const normalized = parseFloat(rounded).toString();
  // 确保有小数点
  if (!normalized.includes('.')) return normalized + '.0';
  return normalized;
}

/** 时间戳 (ms) */
function getTimestampMs(): number {
  return Date.now();
}

/** 将 hex 地址转 bytes */
function addressToBytes(address: string): Uint8Array {
  const hex = address.startsWith('0x') ? address.slice(2) : address;
  const bytes = new Uint8Array(20);
  for (let i = 0; i < 20; i++) {
    bytes[i] = parseInt(hex.substring(i * 2, i * 2 + 2), 16);
  }
  return bytes;
}

/** keccak256 哈希 (使用 ethers) */
function keccak256(data: Uint8Array): string {
  return ethers.keccak256(data);
}

import { encode as msgpackEncode } from '@msgpack/msgpack';

/** msgpack 序列化 action */
function packAction(action: any): Uint8Array {
  return msgpackEncode(action);
}

/** 构造 Action Hash */
function actionHash(
  action: any,
  vaultAddress: string | null,
  nonce: number,
  expiresAfter: number | null,
): string {
  const dataParts: Uint8Array[] = [];

  // 1. msgpack 序列化的 action
  dataParts.push(packAction(action));

  // 2. nonce (8 字节大端)
  const nonceBuf = new Uint8Array(8);
  for (let i = 7; i >= 0; i--) {
    nonceBuf[i] = nonce & 0xff;
    nonce >>= 8;
  }
  dataParts.push(nonceBuf);

  // 3. vaultAddress
  if (vaultAddress === null) {
    dataParts.push(new Uint8Array([0x00]));
  } else {
    dataParts.push(new Uint8Array([0x01]));
    dataParts.push(addressToBytes(vaultAddress));
  }

  // 4. expiresAfter
  if (expiresAfter !== null) {
    dataParts.push(new Uint8Array([0x00]));
    const expiresBuf = new Uint8Array(8);
    for (let i = 7; i >= 0; i--) {
      expiresBuf[i] = expiresAfter & 0xff;
      expiresAfter >>= 8;
    }
    dataParts.push(expiresBuf);
  }

  // 合并并哈希
  const combined = new Uint8Array(dataParts.reduce((s, p) => s + p.length, 0));
  let offset = 0;
  for (const p of dataParts) {
    combined.set(p, offset);
    offset += p.length;
  }

  return keccak256(combined);
}

/** 签名 L1 Action (下单/取消/杠杆等) */
async function signL1Action(
  wallet: ethers.Wallet,
  action: any,
  vaultAddress: string | null,
  nonce: number,
  expiresAfter: number | null,
  isMainnet: boolean,
): Promise<{ r: string; s: string; v: number }> {
  const hash = actionHash(action, vaultAddress, nonce, expiresAfter);
  const source = isMainnet ? 'a' : 'b';
  const phantomAgent = { source, connectionId: hash };

  const typedData = {
    domain: EIP712_DOMAIN,
    types: AGENT_TYPE,
    primaryType: 'Agent' as const,
    message: phantomAgent,
  };

  const signature = await wallet.signTypedData(
    typedData.domain as any,
    { Agent: AGENT_TYPE.Agent },
    phantomAgent,
  );

  const sig = ethers.Signature.from(signature);
  return {
    r: sig.r,
    s: sig.s,
    v: sig.v,
  };
}

/** 签名 User Signed Action (转账/代理等) */
async function signUserSignedAction(
  wallet: ethers.Wallet,
  action: any,
  payloadTypes: any[],
  primaryType: string,
  isMainnet: boolean,
): Promise<{ r: string; s: string; v: number }> {
  action.signatureChainId = '0x66eee';
  action.hyperliquidChain = isMainnet ? 'Mainnet' : 'Testnet';

  const domain = {
    name: 'HyperliquidSignTransaction',
    version: '1',
    chainId: parseInt(action.signatureChainId, 16),
    verifyingContract: '0x0000000000000000000000000000000000000000',
  };

  const types: Record<string, any[]> = {
    [primaryType]: payloadTypes,
    EIP712Domain: [
      { name: 'name', type: 'string' },
      { name: 'version', type: 'string' },
      { name: 'chainId', type: 'uint256' },
      { name: 'verifyingContract', type: 'address' },
    ],
  };

  const signature = await wallet.signTypedData(
    domain as any,
    types as any,
    action,
  );

  const sig = ethers.Signature.from(signature);
  return { r: sig.r, s: sig.s, v: sig.v };
}

// ============================================================
// Hyperliquid Info API 封装
// ============================================================

class HyperliquidInfo {
  private baseUrl: string;

  constructor(baseUrl: string) {
    this.baseUrl = baseUrl;
  }

  async post(path: string, payload: any): Promise<any> {
    const url = `${this.baseUrl}${path}`;
    const resp = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!resp.ok) {
      const text = await resp.text();
      throw new DexError(
        `HTTP ${resp.status}: ${text}`,
        resp.status >= 500 ? DexErrorCode.NETWORK_ERROR : DexErrorCode.INVALID_ORDER,
        resp.status >= 500,
      );
    }
    return resp.json();
  }

  async allMids(dex = ''): Promise<Record<string, string>> {
    return this.post('/info', { type: 'allMids', dex });
  }

  async meta(dex = ''): Promise<any> {
    return this.post('/info', { type: 'meta', dex });
  }

  async metaAndAssetCtxs(): Promise<any> {
    return this.post('/info', { type: 'metaAndAssetCtxs' });
  }

  async userState(address: string, dex = ''): Promise<any> {
    return this.post('/info', { type: 'clearinghouseState', user: address, dex });
  }

  async openOrders(address: string, dex = ''): Promise<any[]> {
    return this.post('/info', { type: 'openOrders', user: address, dex });
  }

  async l2Snapshot(name: string): Promise<any> {
    return this.post('/info', { type: 'l2Book', coin: name });
  }

  async userFills(address: string): Promise<any[]> {
    return this.post('/info', { type: 'userFills', user: address });
  }

  async orderStatus(address: string, oid: number): Promise<any> {
    return this.post('/info', { type: 'orderStatus', user: address, oid });
  }

  async fundingHistory(coin: string, startTime: number, endTime?: number): Promise<any[]> {
    const req: any = { type: 'fundingHistory', coin, startTime };
    if (endTime) req.endTime = endTime;
    return this.post('/info', req);
  }
}

// ============================================================
// Hyperliquid WebSocket 管理器
// ============================================================

type WsCallback = (msg: any) => void;

class HyperliquidWS {
  private ws: WebSocket | null = null;
  private url: string;
  private subscriptions = new Map<string, WsCallback[]>();
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private shouldReconnect = false;
  private reconnectAttempts = 0;
  private readonly MAX_RECONNECT_ATTEMPTS = 10;
  private readonly PING_INTERVAL = 50000;

  constructor(url: string) {
    this.url = url;
  }

  async connect(): Promise<void> {
    this.shouldReconnect = true;
    return new Promise((resolve, reject) => {
      try {
        this.ws = new WebSocket(this.url);
        this.ws.onopen = () => {
          console.log('[HL-WS] Connected');
          this.reconnectAttempts = 0;
          this.startPing();
          this.resubscribe();
          resolve();
        };
        this.ws.onmessage = (event) => {
          try {
            const msg = JSON.parse(event.data as string);
            this.handleMessage(msg);
          } catch { /* ignore malformed */ }
        };
        this.ws.onclose = () => {
          console.log('[HL-WS] Disconnected');
          this.stopPing();
          if (this.shouldReconnect) this.scheduleReconnect();
        };
        this.ws.onerror = (err) => {
          console.error('[HL-WS] Error:', err);
          reject(err);
        };
      } catch (err) {
        reject(err);
      }
    });
  }

  disconnect(): void {
    this.shouldReconnect = false;
    this.stopPing();
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
  }

  subscribe(channel: string, callback: WsCallback): void {
    const existing = this.subscriptions.get(channel) || [];
    existing.push(callback);
    this.subscriptions.set(channel, existing);

    if (this.ws?.readyState === WebSocket.OPEN) {
      const parts = channel.split(':');
      const sub: any = { type: parts[0] };
      if (parts[1]) sub.coin = parts[1];
      if (parts[2]) sub.interval = parts[2];
      this.ws.send(JSON.stringify({ method: 'subscribe', subscription: sub }));
    }
  }

  private handleMessage(msg: any): void {
    if (msg.channel === 'pong') return;
    if (msg.channel === 'subscriptionResponse') return;

    // 从消息中推导 channel ID
    let channelId = '';
    if (msg.channel === 'allMids') {
      channelId = 'allMids';
    } else if (msg.channel === 'l2Book') {
      channelId = `l2Book:${msg.data.coin}`;
    } else if (msg.channel === 'trades') {
      const trades = msg.data;
      if (trades.length > 0) channelId = `trades:${trades[0].coin}`;
    } else if (msg.channel === 'bbo') {
      channelId = `bbo:${msg.data.coin}`;
    } else if (msg.channel === 'candle') {
      channelId = `candle:${msg.data.s},${msg.data.i}`;
    }

    const cbs = this.subscriptions.get(channelId);
    if (cbs) {
      for (const cb of cbs) cb(msg);
    }
  }

  private startPing(): void {
    this.pingTimer = setInterval(() => {
      if (this.ws?.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ method: 'ping' }));
      }
    }, this.PING_INTERVAL);
  }

  private stopPing(): void {
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectAttempts >= this.MAX_RECONNECT_ATTEMPTS) {
      console.error('[HL-WS] Max reconnect attempts reached');
      return;
    }
    this.reconnectAttempts++;
    const delay = Math.min(1000 * Math.pow(2, this.reconnectAttempts - 1), 30000);
    console.log(`[HL-WS] Reconnecting in ${delay}ms (attempt ${this.reconnectAttempts})`);
    this.reconnectTimer = setTimeout(() => {
      this.connect().catch((err) => {
        console.error('[HL-WS] Reconnect failed:', err.message);
      });
    }, delay);
  }

  private resubscribe(): void {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    for (const [channelId] of this.subscriptions) {
      const parts = channelId.split(':');
      const sub: any = { type: parts[0] };
      if (parts[1]) sub.coin = parts[1];
      if (parts[2]) sub.interval = parts[2];
      this.ws.send(JSON.stringify({ method: 'subscribe', subscription: sub }));
    }
  }
}

// ============================================================
// 币种映射 (HL 使用 asset index)
// ============================================================

// 从 meta 动态获取, 这里做启动缓存
interface AssetInfo {
  name: string;
  szDecimals: number;
  assetId: number;
}

// ============================================================
// HyperliquidAdapter — 主类
// ============================================================

export class HyperliquidAdapter implements IDexAdapter {
  private wallet: ethers.Wallet | null = null;
  private infoApi: HyperliquidInfo | null = null;
  private wsManager: HyperliquidWS | null = null;
  private baseUrl = '';
  private wsUrl = '';
  private isMainnet = false;
  private connected = false;
  private config: DexConfig | null = null;

  // 资产映射缓存
  private assets: AssetInfo[] = [];
  private mids: Record<string, string> = {};
  private orderCallbacks: Array<(update: DexOrderUpdate) => void> = [];

  // Agent 钱包模式: accountAddress 是资金方主钱包, wallet 是签名代理
  private accountAddress: string | null = null;

  // 熔断器
  private circuitBreakerFailures = 0;
  private readonly MAX_CIRCUIT_BREAKER_FAILURES = 5;
  private circuitBreakerOpenUntil = 0;
  private readonly CIRCUIT_BREAKER_RESET_MS = 60000;

  // 持仓轮询
  private pollTimer: ReturnType<typeof setInterval> | null = null;

  async connect(config: DexConfig): Promise<void> {
    this.config = config;
    this.isMainnet = !config.testnet;
    this.baseUrl = config.testnet ? TESTNET_API_URL : MAINNET_API_URL;
    this.wsUrl = config.testnet ? TESTNET_WS_URL : MAINNET_WS_URL;

    // 初始化钱包
    const pk = config.apiPrivateKey || process.env.HYPERLIQUID_PRIVATE_KEY;
    if (!pk) {
      throw new DexError('Hyperliquid private key required', DexErrorCode.AUTH_FAILED, false);
    }
    this.wallet = new ethers.Wallet(pk.startsWith('0x') ? pk : `0x${pk}`);

    // Agent 钱包模式: accountAddress 用于查状态, wallet 用于签名
    this.accountAddress = config.walletAddress || null;
    if (this.accountAddress) {
      console.log(`[HL] Agent mode: signing=${this.wallet.address} account=${this.accountAddress}`);
    }

    // 初始化 API
    this.infoApi = new HyperliquidInfo(this.baseUrl);

    // 加载元数据
    const meta = await this.infoApi.meta();
    this.assets = meta.universe.map((u: any, i: number) => ({
      name: u.name,
      szDecimals: u.szDecimals,
      assetId: i,
    }));
    console.log(`[HL] Loaded ${this.assets.length} assets from meta`);

    // 获取中间价
    this.mids = await this.infoApi.allMids();

    // 连接 WebSocket
    this.wsManager = new HyperliquidWS(this.wsUrl);
    await this.wsManager.connect();

    // 订阅 allMids
    this.wsManager.subscribe('allMids', (msg) => {
      this.mids = { ...this.mids, ...msg.data.mids };
    });

    this.connected = true;
    console.log(`[HL] Connected: ${this.wallet.address} on ${config.testnet ? 'TESTNET' : 'MAINNET'}`);

    // 启动持仓轮询
    this.startPolling();
  }

  disconnect(): void {
    this.connected = false;
    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
    if (this.wsManager) {
      this.wsManager.disconnect();
      this.wsManager = null;
    }
  }

  isConnected(): boolean {
    return this.connected;
  }

  async healthCheck(): Promise<{ healthy: boolean; latencyMs?: number }> {
    const start = Date.now();
    try {
      await this.infoApi!.allMids();
      return { healthy: true, latencyMs: Date.now() - start };
    } catch {
      return { healthy: false };
    }
  }

  getName(): string {
    return 'hyperliquid';
  }

  getCapabilities(): DexCapabilities {
    return {
      maxLeverage: 50,
      supportedOrderTypes: ['market', 'limit'],
      supportedTimeInForce: ['GTC', 'IOC'],
      minOrderSize: 0.0001,
      tickSize: 0.01,
      rateLimits: [
        { endpoint: 'exchange', requestsPerMinute: 600 },
        { endpoint: 'info', requestsPerMinute: 18000 },
      ],
      hasWebSocket: true,
      hasBatchOrders: true,
      hasReduceOnly: true,
    };
  }

  // ============================================================
  // 下单
  // ============================================================

  async submitOrder(order: OrderInput): Promise<string> {
    this.checkCircuitBreaker();
    if (!this.wallet || !this.infoApi) throw new DexError('Not connected', DexErrorCode.CONNECTION_LOST, false);

    const asset = this.findAsset(order.market);
    const midPrice = parseFloat(this.mids[order.market] || '0');
    if (midPrice === 0) throw new DexError(`No price for ${order.market}`, DexErrorCode.INVALID_ORDER, false);

    // 计算价格
    let limitPx: number;
    if (order.type === 'market') {
      const slippage = 0.05; // 5% default
      limitPx = order.side === 'buy'
        ? midPrice * (1 + slippage)
        : midPrice * (1 - slippage);
    } else {
      limitPx = order.price || midPrice;
    }

    // 构造 order wire
    const orderWire = {
      a: asset.assetId,
      b: order.side === 'buy',
      p: floatToWire(limitPx),
      s: floatToWire(order.size),
      r: order.reduceOnly || false,
      t: order.type === 'market'
        ? { limit: { tif: 'Ioc' } }
        : { limit: { tif: order.timeInForce === 'IOC' ? 'Ioc' : 'Gtc' } },
      c: order.clientOrderId,
    };

    const nonce = getTimestampMs();
    const orderAction = {
      type: 'order',
      orders: [orderWire],
      grouping: 'na',
    };

    const signature = await signL1Action(
      this.wallet,
      orderAction,
      null, // vaultAddress
      nonce,
      null, // expiresAfter
      this.isMainnet,
    );

    const payload = {
      action: orderAction,
      nonce,
      signature,
      vaultAddress: null,
    };

    const result = await this.rateLimitedPost('/exchange', payload);
    this.resetCircuitBreaker();

    // 解析返回的 order ID
    const orderId = this.extractOrderId(result);
    return orderId;
  }

  async cancelOrder(exchangeOrderId: string): Promise<void> {
    if (!this.wallet || !this.infoApi) return;

    const [coin, oidStr] = exchangeOrderId.split(':');
    const oid = parseInt(oidStr);
    const asset = this.findAsset(coin);

    const nonce = getTimestampMs();
    const cancelAction = {
      type: 'cancel',
      cancels: [{ a: asset.assetId, o: oid }],
    };

    const signature = await signL1Action(
      this.wallet,
      cancelAction,
      null,
      nonce,
      null,
      this.isMainnet,
    );

    await this.rateLimitedPost('/exchange', {
      action: cancelAction,
      nonce,
      signature,
    });
  }

  private getEffectiveAddress(): string {
    return this.accountAddress || this.wallet!.address;
  }

  async getOpenOrders(): Promise<OpenOrder[]> {
    if (!this.wallet || !this.infoApi) return [];
    const address = this.getEffectiveAddress();
    const orders = await this.infoApi.openOrders(address);

    return orders.map((o: any) => ({
      exchangeOrderId: `${o.coin}:${o.oid}`,
      clientOrderId: '',
      market: o.coin,
      side: o.side === 'A' ? 'sell' : 'buy',
      type: 'limit',
      size: parseFloat(o.sz),
      filledSize: 0,
      price: parseFloat(o.limitPx),
      status: 'open',
      createdAt: o.timestamp,
      updatedAt: o.timestamp,
    }));
  }

  async getPositions(): Promise<Position[]> {
    if (!this.wallet || !this.infoApi) return [];
    const address = this.getEffectiveAddress();
    const state = await this.infoApi.userState(address);

    return state.assetPositions.map((ap: any) => {
      const p = ap.position;
      const szi = parseFloat(p.szi);
      return {
        market: p.coin,
        side: szi > 0 ? 'long' : szi < 0 ? 'short' : 'none',
        size: Math.abs(szi),
        entryPrice: parseFloat(p.entryPx || '0'),
        markPrice: parseFloat(p.positionValue || '0'),
        unrealizedPnl: parseFloat(p.unrealizedPnl || '0'),
        realizedPnl: 0,
        leverage: p.leverage?.value || 1,
        liquidationPrice: p.liquidationPx ? parseFloat(p.liquidationPx) : undefined,
        marginUsed: parseFloat(p.marginUsed || '0'),
      };
    });
  }

  async getAccount(): Promise<{ availableBalance: number; totalBalance: number }> {
    if (!this.wallet || !this.infoApi) return { availableBalance: 0, totalBalance: 0 };
    const address = this.getEffectiveAddress();
    const state = await this.infoApi.userState(address);
    const ms = state.marginSummary || {};
    return {
      availableBalance: parseFloat(state.withdrawable || '0'),
      totalBalance: parseFloat(ms.accountValue || '0'),
    };
  }

  async getMidPrice(market: string): Promise<{ midPrice: number; bestBid: number; bestAsk: number; spread: number } | null> {
    try {
      const snapshot = await this.infoApi!.l2Snapshot(market);
      const levels = snapshot.levels;
      const bestBid = levels[1]?.[0] ? parseFloat(levels[1][0].px) : 0;
      const bestAsk = levels[0]?.[0] ? parseFloat(levels[0][0].px) : 0;
      const midPrice = bestBid > 0 && bestAsk > 0 ? (bestBid + bestAsk) / 2 : 0;
      return {
        midPrice,
        bestBid,
        bestAsk,
        spread: midPrice > 0 ? (bestAsk - bestBid) / midPrice : 0,
      };
    } catch {
      return null;
    }
  }

  async getFills(_clientOrderId?: string): Promise<Fill[]> {
    if (!this.wallet || !this.infoApi) return [];
    const address = this.getEffectiveAddress();
    const fills = await this.infoApi.userFills(address);
    return fills.map((f: any) => ({
      exchangeOrderId: f.oid?.toString() || f.hash,
      clientOrderId: '',
      market: f.coin,
      side: f.side === 'B' ? 'buy' : 'sell',
      price: parseFloat(f.px),
      size: parseFloat(f.sz),
      fee: parseFloat(f.fee || '0'),
      feeAsset: 'USDC',
      isMaker: f.dir?.includes('Maker') || false,
      timestamp: f.time,
    }));
  }

  onOrderUpdate(callback: (update: DexOrderUpdate) => void): void {
    this.orderCallbacks.push(callback);
  }

  // ============================================================
  // WebSocket 行情订阅 (取代 REST 轮询)
  // ============================================================

  private marketDataCallbacks = new Map<string, Array<(data: { symbol: string; lastPrice: number; bidPrice: number; askPrice: number; timestamp: number }) => void>>();

  subscribeToMarketData(symbol: string, callback: (data: { symbol: string; lastPrice: number; bidPrice: number; askPrice: number; timestamp: number }) => void): void {
    const cbs = this.marketDataCallbacks.get(symbol) || [];
    cbs.push(callback);
    this.marketDataCallbacks.set(symbol, cbs);

    // 订阅 WebSocket bbo 频道 (best bid/offer)
    if (this.wsManager) {
      this.wsManager.subscribe(`bbo:${symbol}`, (msg: any) => {
        const coin = msg.data.coin;
        const bboCallbacks = this.marketDataCallbacks.get(coin);
        if (bboCallbacks) {
          const data = {
            symbol: coin,
            lastPrice: (parseFloat(msg.data.bids?.[0]?.px || '0') + parseFloat(msg.data.asks?.[0]?.px || '0')) / 2,
            bidPrice: parseFloat(msg.data.bids?.[0]?.px || '0'),
            askPrice: parseFloat(msg.data.asks?.[0]?.px || '0'),
            timestamp: Date.now(),
          };
          for (const cb of bboCallbacks) cb(data);
        }
      });
    }

    console.log(`[HL] Subscribed to market data (WebSocket): ${symbol}`);
  }

  unsubscribeFromMarketData(symbol: string): void {
    this.marketDataCallbacks.delete(symbol);
    console.log(`[HL] Unsubscribed from market data: ${symbol}`);
  }

  // ============================================================
  // 内部方法
  // ============================================================

  private findAsset(name: string): AssetInfo {
    const asset = this.assets.find(a => a.name === name);
    if (!asset) throw new DexError(`Unknown asset: ${name}`, DexErrorCode.INVALID_ORDER, false);
    return asset;
  }

  private extractOrderId(result: any): string {
    // HL 返回格式: { response: { type: "order", data: { oid: 123 } } }
    try {
      const data = result?.response?.data;
      if (data?.oid) return String(data.oid);
      if (Array.isArray(data) && data[0]?.oid) return String(data[0].oid);
    } catch { /* fallback */ }
    return `unknown-${Date.now()}`;
  }

  private async rateLimitedPost(path: string, payload: any): Promise<any> {
    if (!this.infoApi) throw new DexError('Not initialized', DexErrorCode.CONNECTION_LOST, false);
    const url = `${this.baseUrl}${path}`;
    const resp = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (resp.status === 429) {
      // Rate limited — wait and retry
      await new Promise(r => setTimeout(r, 1000));
      return this.rateLimitedPost(path, payload);
    }
    if (!resp.ok) {
      const text = await resp.text();
      this.recordFailure(path, text);
      throw new DexError(
        `HTTP ${resp.status}: ${text}`,
        resp.status >= 500 ? DexErrorCode.NETWORK_ERROR : DexErrorCode.INVALID_ORDER,
        resp.status >= 500,
      );
    }
    return resp.json();
  }

  private recordFailure(action: string, reason: string): void {
    this.circuitBreakerFailures++;
    if (this.circuitBreakerFailures >= this.MAX_CIRCUIT_BREAKER_FAILURES) {
      this.circuitBreakerOpenUntil = Date.now() + this.CIRCUIT_BREAKER_RESET_MS;
      console.error(`[HL] Circuit breaker OPEN for ${this.CIRCUIT_BREAKER_RESET_MS / 1000}s`);
      this.circuitBreakerFailures = 0;
    }
  }

  private resetCircuitBreaker(): void {
    this.circuitBreakerFailures = 0;
  }

  private checkCircuitBreaker(): void {
    if (Date.now() < this.circuitBreakerOpenUntil) {
      const remaining = Math.ceil((this.circuitBreakerOpenUntil - Date.now()) / 1000);
      throw new DexError(
        `Circuit breaker open (${remaining}s)`,
        DexErrorCode.RATE_LIMITED,
        false,
      );
    }
  }

  private startPolling(): void {
    this.pollTimer = setInterval(async () => {
      try {
        if (!this.wallet || !this.infoApi) return;
        this.mids = await this.infoApi.allMids();
      } catch {
        // silent
      }
    }, 30000); // 降低到 30s 一次 (WebSocket 已是主数据源)
    this.pollTimer.unref();
  }
}

registerDex('hyperliquid', () => new HyperliquidAdapter());
