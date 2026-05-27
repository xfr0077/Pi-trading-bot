import { IDexAdapter } from './dex';

export interface MarketData {
  symbol: string;
  lastPrice: number;
  bidPrice: number;
  askPrice: number;
  volume24h: number;
  timestamp: number;
}

export interface MarketDataConfig {
  symbols: string[];
}

export class MarketDataStream {
  private redis: any;
  private config: MarketDataConfig;
  private latestPrices = new Map<string, MarketData>();
  private pollingInterval: NodeJS.Timeout | null = null;
  private priceCallbacks: Array<(data: MarketData) => void> = [];
  private _lastSuccessfulPoll: number = 0;
  private dexAdapter: IDexAdapter | null = null;
  private wsSubscribed = false;

  constructor(config: MarketDataConfig, redis: any, dexAdapter?: IDexAdapter) {
    this.config = config;
    this.redis = redis;
    this.dexAdapter = dexAdapter || null;
  }

  async connect(): Promise<void> {
    // 1. 优先使用 WebSocket 订阅 (低延迟, 推模式)
    if (this.dexAdapter?.subscribeToMarketData) {
      this.tryWebSocketSubscribe();
    }

    // 2. REST 轮询作为备用 (每 3 秒)
    await this.pollAllMids();
    this.pollingInterval = setInterval(() => this.pollAllMids(), 3000);
    this.pollingInterval.unref();

    console.log(`[MarketData] Started: ${this.config.symbols.join(', ')} (WS: ${this.wsSubscribed ? 'yes' : 'no'}, poll fallback: yes)`);
  }

  private tryWebSocketSubscribe(): void {
    if (!this.dexAdapter?.subscribeToMarketData) return;

    for (const symbol of this.config.symbols) {
      this.dexAdapter.subscribeToMarketData(symbol, (data) => {
        const marketData: MarketData = {
          symbol: data.symbol,
          lastPrice: data.lastPrice,
          bidPrice: data.bidPrice,
          askPrice: data.askPrice,
          volume24h: 0,
          timestamp: data.timestamp,
        };

        this.latestPrices.set(symbol, marketData);
        this.writeToRedis(marketData);
        for (const cb of this.priceCallbacks) {
          cb(marketData);
        }
      });
    }

    this.wsSubscribed = true;
  }

  private async pollAllMids(): Promise<void> {
    for (const symbol of this.config.symbols) {
      try {
        const marketData = await this.fetchPrice(symbol);
        if (!marketData) continue;

        // WebSocket 已有最新数据, 跳过轮询更新 (避免覆盖 WS 的更低延迟数据)
        const existing = this.latestPrices.get(symbol);
        if (existing && this.wsSubscribed && existing.timestamp > marketData.timestamp - 100) {
          continue;
        }

        this.latestPrices.set(symbol, marketData);
        this.writeToRedis(marketData);
        for (const cb of this.priceCallbacks) {
          cb(marketData);
        }
      } catch (err) {
        console.error(`[MarketData] Poll failed for ${symbol}:`, err);
      }
    }
    this._lastSuccessfulPoll = Date.now();
  }

  private async fetchPrice(symbol: string): Promise<MarketData | null> {
    if (!this.dexAdapter || !this.dexAdapter.getMidPrice) return null;
    try {
      const priceData = await this.dexAdapter.getMidPrice(symbol);
      if (priceData && priceData.midPrice > 0) {
        return {
          symbol,
          lastPrice: priceData.midPrice,
          bidPrice: priceData.bestBid,
          askPrice: priceData.bestAsk,
          volume24h: 0,
          timestamp: Date.now(),
        };
      }
    } catch (err) {
      console.warn(`[MarketData] Price fetch failed for ${symbol}:`, (err as Error).message);
    }
    return null;
  }

  onPriceUpdate(callback: (data: MarketData) => void): void {
    this.priceCallbacks.push(callback);
  }

  private async writeToRedis(data: MarketData): Promise<void> {
    if (!this.redis) return;  // Redis 为可选, 没有时不写
    try {
      await this.redis.xadd(
        `market:${data.symbol}`,
        'MAXLEN', '~', '10000', '*',
        'symbol', data.symbol,
        'lastPrice', String(data.lastPrice),
        'bidPrice', String(data.bidPrice),
        'askPrice', String(data.askPrice),
        'volume24h', String(data.volume24h),
        'timestamp', String(data.timestamp)
      );
    } catch (err) {
      console.error(`[MarketData] Failed to write to Redis for ${data.symbol}:`, err);
    }
  }

  async getLatestPrice(symbol: string): Promise<MarketData | null> {
    return this.latestPrices.get(symbol) || null;
  }

  getLatestPriceInMemory(symbol: string): MarketData | null {
    return this.latestPrices.get(symbol) || null;
  }

  public getConnectionStatus(): string {
    const elapsed = Date.now() - this._lastSuccessfulPoll;
    if (elapsed < 15000) return 'connected';
    if (this.wsSubscribed) return 'ws_active';  // WebSocket 活跃
    return 'disconnected';
  }

  async disconnect(): Promise<void> {
    if (this.pollingInterval) {
      clearInterval(this.pollingInterval);
      this.pollingInterval = null;
    }

    if (this.dexAdapter?.unsubscribeFromMarketData && this.wsSubscribed) {
      for (const symbol of this.config.symbols) {
        this.dexAdapter.unsubscribeFromMarketData(symbol);
      }
    }

    if (this.redis) {
      this.redis.disconnect();
    }
  }
}
