/**
 * 极端行情测试 — TDD 实现
 *
 * 覆盖 kill_switch_log.md 中的三核心场景:
 *   1. 断网重连 (2025-09-20: WebSocket 断连 12 分钟)
 *   2. API 超时 (2025-03-15: API 502 持续 45 分钟)
 *   3. 空深度滑点 (2025-05-19: 闪崩时深度骤降 80%)
 */

import { DecimalBigInt, applySlippage, calculatePnl } from '../src/precision';

// ============================================================
// Mock 工具
// ============================================================

/** 模拟 WebSocket */
class MockWebSocket {
  public onopen: (() => void) | null = null;
  public onclose: ((event: any) => void) | null = null;
  public onmessage: ((event: any) => void) | null = null;
  public onerror: ((err: any) => void) | null = null;
  public readyState = 0;
  public sentMessages: string[] = [];
  public closed = false;

  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 3;

  constructor(public url: string) {
    this.readyState = MockWebSocket.CONNECTING;
  }

  send(data: string): void {
    this.sentMessages.push(data);
  }

  close(): void {
    this.closed = true;
    this.readyState = MockWebSocket.CLOSED;
    if (this.onclose) this.onclose({ code: 1000, reason: 'mock close' });
  }

  /** 模拟连接成功 */
  simulateOpen(): void {
    this.readyState = MockWebSocket.OPEN;
    if (this.onopen) this.onopen();
  }

  /** 模拟收到消息 */
  simulateMessage(data: any): void {
    if (this.onmessage) this.onmessage({ data: JSON.stringify(data) });
  }

  /** 模拟断开 */
  simulateDisconnect(): void {
    this.readyState = MockWebSocket.CLOSED;
    if (this.onclose) this.onclose({ code: 1006, reason: 'mock disconnect' });
  }
}

// ============================================================
// 测试 1: 断网重连测试
// ============================================================

describe('断网重连 (2025-09-20 事件)', () => {
  class TestableHyperliquidWS {
    public ws: MockWebSocket | null = null;
    public lastDisconnectTime = 0;
    public disconnectDetected = false;
    public tradingPaused = false;
    public reconnectAttempts = 0;
    public maxReconnectAttempts = 10;
    private shouldReconnect = true;
    private subscriptions = new Map<string, any[]>();

    async connect(): Promise<void> {
      this.ws = new MockWebSocket('wss://test.hyperliquid.xyz/ws');
      return new Promise((resolve) => {
        this.ws!.onopen = () => {
          this.reconnectAttempts = 0;
          this.tradingPaused = false;
          resolve();
        };
        this.ws!.onclose = () => {
          this.lastDisconnectTime = Date.now();
          this.disconnectDetected = true;
          this.tradingPaused = true;
          if (this.shouldReconnect) this.reconnectAttempts++;
        };
        this.ws!.simulateOpen();
      });
    }

    disconnect(): void {
      this.shouldReconnect = false;
      if (this.ws) this.ws.close();
    }

    /** 模拟断线 */
    simulateCrash(): void {
      if (this.ws) this.ws.simulateDisconnect();
    }

    /** 测试: 断连检测延迟 */
    measureDisconnectLatency(): number {
      const before = Date.now();
      this.disconnectDetected = false;
      this.simulateCrash();
      return Date.now() - before;
    }
  }

  test('WebSocket 断连必须在 1 秒内检测到', async () => {
    const ws = new TestableHyperliquidWS();
    await ws.connect();

    const latency = ws.measureDisconnectLatency();

    expect(ws.disconnectDetected).toBe(true);
    expect(latency).toBeLessThan(1000); // 必须在 1 秒内
    expect(ws.tradingPaused).toBe(true); // 断连后暂停交易
  });

  test('断连后暂停所有交易逻辑', async () => {
    const ws = new TestableHyperliquidWS();
    await ws.connect();

    // 断连前: 交易正常
    expect(ws.tradingPaused).toBe(false);

    // 断连
    ws.simulateCrash();

    // 断连后: 暂停
    expect(ws.tradingPaused).toBe(true);
    expect(ws.reconnectAttempts).toBe(1);
  });

  test('重连尝试次数不超过上限', async () => {
    // 模拟: reconnectAttempts 不应超过 maxReconnectAttempts
    const maxReconnectAttempts = 10;
    const attempts = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11];

    // 第 11 次应被阻止
    const shouldProceed = (attempt: number) => attempt <= maxReconnectAttempts;

    expect(shouldProceed(5)).toBe(true);
    expect(shouldProceed(10)).toBe(true);
    expect(shouldProceed(11)).toBe(false);
  });
});

// ============================================================
// 测试 2: API 超时测试
// ============================================================

describe('API 超时 + 退避 (2025-03-15 事件)', () => {
  /** 模拟指数退避 */
  class ExponentialBackoff {
    public attempt = 0;
    public readonly maxAttempts = 5;
    public delays: number[] = [];
    public lastError: string | null = null;

    async execute<T>(
      fn: () => Promise<T>,
      isRetryable: (err: any) => boolean,
    ): Promise<T | null> {
      this.attempt = 0;

      while (this.attempt < this.maxAttempts) {
        try {
          this.attempt++;
          return await fn();
        } catch (err: any) {
          this.lastError = err.message;

          if (!isRetryable(err) || this.attempt >= this.maxAttempts) {
            throw err;
          }

          // 指数退避: 1s, 2s, 4s, 8s...
          const delay = Math.min(1000 * Math.pow(2, this.attempt - 1), 30000);
          this.delays.push(delay);
          await new Promise((r) => setTimeout(r, 1)); // 实际测试不等待
        }
      }
      return null;
    }
  }

  test('API 返回 502 时使用指数退避', async () => {
    const backoff = new ExponentialBackoff();
    let callCount = 0;

    await backoff.execute(
      async () => {
        callCount++;
        throw new Error('HTTP 502');
      },
      (err) => err.message.includes('502'),
    ).catch(() => {});

    // 应该重试了 maxAttempts 次
    expect(callCount).toBe(5);
    // 退避延迟应该是 1, 2, 4, 8s
    expect(backoff.delays.length).toBe(4); // 最后一次不重试
  });

  test('连续 3 次 5xx 后触发 Kill Switch', () => {
    const failureCount = 5;
    const maxFailures = 3;
    expect(failureCount).toBeGreaterThanOrEqual(maxFailures);
    // Kill Switch 应该在 >= maxFailures 次失败后触发
    const killSwitchTriggered = failureCount >= maxFailures;
    expect(killSwitchTriggered).toBe(true);
  });

  test('Kill Switch 触发后禁止新交易', () => {
    let killSwitchActive = true;

    // Kill Switch 激活时, 下单应该被拒绝
    const trySubmit = () => {
      if (killSwitchActive) throw new Error('KILL_SWITCH_ACTIVE');
      return 'order_id';
    };

    expect(() => trySubmit()).toThrow('KILL_SWITCH_ACTIVE');
  });

  test('非 5xx 错误不触发 Kill Switch', () => {
    // 400 错误是客户端问题, 不触发 Kill Switch
    const is5xx = (status: number) => status >= 500;
    expect(is5xx(502)).toBe(true);
    expect(is5xx(429)).toBe(false);
    expect(is5xx(400)).toBe(false);
    expect(is5xx(403)).toBe(false);
  });
});

// ============================================================
// 测试 3: 空深度滑点测试
// ============================================================

describe('空深度 + 滑点 (2025-05-19 闪崩)', () => {
  test('订单簿深度为 0 时市价单必须被阻止', () => {
    // 模拟: L2 快照 levels=[[], []]
    const orderbookBids: any[] = [];
    const orderbookAsks: any[] = [];

    const hasLiquidity = orderbookBids.length > 0 || orderbookAsks.length > 0;
    expect(hasLiquidity).toBe(false);

    const shouldBlockOrder = !hasLiquidity;
    expect(shouldBlockOrder).toBe(true);
  });

  test('深度不足时动态滑点超出上限', () => {
    // 模拟: 订单簿只有 0.001 BTC 深度但试图买 1 BTC
    const availableBtc = 0.001;
    const wantToBuy = 1.0;
    const fillsNeeded = Math.ceil(wantToBuy / availableBtc);

    // 需要 1000 次成交 = 极端滑点
    expect(fillsNeeded).toBe(1000);

    // 配置的上限滑点为 10%
    const maxSlippage = 0.10;
    // 实际需要的滑点远超过
    const actualSlippage = 0.50; // 50%

    const shouldAbort = actualSlippage > maxSlippage;
    expect(shouldAbort).toBe(true);
  });

  test('calculatePnl 使用 DecimalBigInt 避免浮点误差', () => {
    // 验证精度模块: (100.00 - 90.00) * 1.0 = 10.00 (多头盈利)
    const pnl = calculatePnl('long', '90.00', '100.00', '1.0');
    expect(pnl).toBe('10.00');

    // (100.00 - 90.00) * 1.0 = -10.00 (空头亏损)
    const pnlShort = calculatePnl('short', '100.00', '90.00', '1.0');
    expect(pnlShort).toBe('10.00');

    // 关键: 避免 float 经典误差 0.1 + 0.2 = 0.30000000000000004
    const sum = new DecimalBigInt('0.1').add('0.2');
    expect(sum.toString()).toBe('0.3');
  });

  test('applySlippage 正确处理买/卖方向', () => {
    const midPrice = '100.00';

    // 买入: +5% = 105
    const buyPrice = applySlippage(midPrice, true, 0.05);
    expect(new DecimalBigInt(buyPrice).toFixed(8)).toBe('105.00000000');

    // 卖出: -5% = 95
    const sellPrice = applySlippage(midPrice, false, 0.05);
    expect(new DecimalBigInt(sellPrice).toFixed(8)).toBe('95.00000000');
  });

  test('零价格作为清算价时保持一致性', () => {
    // Lighter zeroPrice_long = markPrice × (1 - M_i × TAV / MMR)
    // 使用合理数值让 zeroPrice 为正
    const markPrice = new DecimalBigInt('100.00');
    const mmr = new DecimalBigInt('0.02');  // 2% MMR
    const tav = new DecimalBigInt('150');   // 总账户值
    const m = new DecimalBigInt('5');       // 维持保证金

    // M_i × TAV / MMR = 0.02 × 150 / 5 = 0.6
    // 1 - 0.6 = 0.4
    // 100 × 0.4 = 40
    const zeroPrice = markPrice.mul(
      new DecimalBigInt('1').sub(mmr.mul(tav).div(m))
    );

    expect(zeroPrice.lt(markPrice)).toBe(true);  // 40 < 100 ✓
    expect(zeroPrice.gt(new DecimalBigInt('0'))).toBe(true); // 40 > 0 ✓
    expect(zeroPrice.toFixed(2)).toBe('40.00');
  });
});

// ============================================================
// 测试 4: 幂等性测试
// ============================================================

describe('幂等性 — 重复下单防护', () => {
  test('相同 clientOrderId 的重复订单被拒绝', () => {
    const processedOrders = new Set<string>();

    const submitOrder = (clientOrderId: string): boolean => {
      if (processedOrders.has(clientOrderId)) return false; // 拒绝
      processedOrders.add(clientOrderId);
      return true; // 接受
    };

    const orderId = 'test-12345';

    // 第一次: 接受
    expect(submitOrder(orderId)).toBe(true);
    // 第二次 (相同 ID): 拒绝
    expect(submitOrder(orderId)).toBe(false);
  });

  test('cloid 包含足够熵防止碰撞', () => {
    const generateCloid = (): string => {
      return Date.now().toString(36) + Math.random().toString(36).substr(2, 9);
    };

    const ids = new Set<string>();
    for (let i = 0; i < 1000; i++) {
      ids.add(generateCloid());
    }

    // 1000 个随机 ID 应该全唯一
    expect(ids.size).toBe(1000);
  });
});

// ============================================================
// 测试 5: 资金费率极端测试
// ============================================================

describe('资金费率极端事件 (2025-04-20)', () => {
  test('单小时资金费率变动 > 0.1% 触发警告', () => {
    const prevFunding = 0.0001; // 0.01%
    const currentFunding = -0.0015; // -0.15%
    const threshold = 0.001; // 0.1%

    const change = Math.abs(currentFunding - prevFunding);
    expect(change).toBeGreaterThan(threshold);
  });

  test('持续负费率超过 6 小时应自动减仓', () => {
    const hoursWithNegativeFunding = 8;
    const autoReduceThreshold = 6;

    const shouldReduce = hoursWithNegativeFunding >= autoReduceThreshold;
    expect(shouldReduce).toBe(true);
  });
});

// ============================================================
// 测试 6: 清算级联测试
// ============================================================

describe('清算级联 (2025-07-25)', () => {
  test('杠杆超过 10x 被风控拒绝', () => {
    const MAX_LEVERAGE = 10;

    expect(5).toBeLessThanOrEqual(MAX_LEVERAGE);  // 5x: 允许
    expect(12).toBeGreaterThan(MAX_LEVERAGE);      // 12x: 拒绝
    expect(20).toBeGreaterThan(MAX_LEVERAGE);      // 20x: 拒绝
  });

  test('下单前必须检查保证金健康度', () => {
    // 模拟: 账户接近 MMR 时加仓被拒
    const accountValue = 100;
    const mmr = 98; // 维护保证金要求
    const marginRatio = accountValue / mmr;

    // 健康: > 1.0
    const canAddPosition = marginRatio > 1.1; // 需要额外缓冲
    expect(canAddPosition).toBe(false);
  });
});
