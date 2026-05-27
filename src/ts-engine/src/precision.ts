/**
 * Precision 模块 — 替代所有 float 资金运算
 *
 * 🔴 红线: 交易系统中禁止使用 JavaScript number 进行资金计算
 * 所有价格、数量、盈亏必须通过 DecimalBigInt 运算
 *
 * 使用方式:
 *   const p = new DecimalBigInt("100.50", 8);  // 100.50000000
 *   p.add("50.25").toFixed(2);                  // "150.75"
 *   p.mul("2").toWire();                         // "201.00000000"
 */

import Decimal from 'decimal.js';

// 全局精度配置: 价格使用 8 位小数 (与 Hyperliquid 一致)
Decimal.set({ precision: 40, rounding: Decimal.ROUND_DOWN });

/**
 * 价格类型: 用于标记价格/金额字段
 * - wire: 8 位小数字符串 (Hyperliquid wire format)
 * - display: 用户可读格式
 */
export type PriceString = string;

/**
 * 精度常量
 */
export const PRECISION = {
  /** 价格精度: 8 位小数 */
  PRICE: 8,
  /** USD 精度: 6 位小数 (float_to_usd_int) */
  USD: 6,
  /** 最大浮点误差容忍 (1e-12) */
  EPSILON: 1e-12,
} as const;

/**
 * DecimalBigInt — 高精度资金运算类
 *
 * 内部使用 decimal.js，输出统一为 string
 */
export class DecimalBigInt {
  private value: Decimal;

  constructor(value: string | number | DecimalBigInt | Decimal) {
    if (value instanceof DecimalBigInt) {
      this.value = value.value;
    } else if (value instanceof Decimal) {
      this.value = value;
    } else if (typeof value === 'number') {
      // 从 number 构造时有精度风险，记录警告
      console.warn(`[Precision] Constructing from number: ${value} — use string instead`);
      this.value = new Decimal(value);
    } else {
      this.value = new Decimal(value);
    }
  }

  // ---- 运算 ----

  add(other: string | number | DecimalBigInt): DecimalBigInt {
    const o = other instanceof DecimalBigInt ? other.value : new Decimal(other);
    return new DecimalBigInt(this.value.add(o));
  }

  sub(other: string | number | DecimalBigInt): DecimalBigInt {
    const o = other instanceof DecimalBigInt ? other.value : new Decimal(other);
    return new DecimalBigInt(this.value.sub(o));
  }

  mul(other: string | number | DecimalBigInt): DecimalBigInt {
    const o = other instanceof DecimalBigInt ? other.value : new Decimal(other);
    return new DecimalBigInt(this.value.mul(o));
  }

  div(other: string | number | DecimalBigInt): DecimalBigInt {
    const o = other instanceof DecimalBigInt ? other.value : new Decimal(other);
    if (o.isZero()) throw new Error('Division by zero');
    return new DecimalBigInt(this.value.div(o));
  }

  abs(): DecimalBigInt {
    return new DecimalBigInt(this.value.abs());
  }

  neg(): DecimalBigInt {
    return new DecimalBigInt(this.value.neg());
  }

  // ---- 比较 ----

  gt(other: string | number | DecimalBigInt): boolean {
    const o = other instanceof DecimalBigInt ? other.value : new Decimal(other);
    return this.value.gt(o);
  }

  gte(other: string | number | DecimalBigInt): boolean {
    const o = other instanceof DecimalBigInt ? other.value : new Decimal(other);
    return this.value.gte(o);
  }

  lt(other: string | number | DecimalBigInt): boolean {
    const o = other instanceof DecimalBigInt ? other.value : new Decimal(other);
    return this.value.lt(o);
  }

  lte(other: string | number | DecimalBigInt): boolean {
    const o = other instanceof DecimalBigInt ? other.value : new Decimal(other);
    return this.value.lte(o);
  }

  eq(other: string | number | DecimalBigInt): boolean {
    const o = other instanceof DecimalBigInt ? other.value : new Decimal(other);
    return this.value.eq(o);
  }

  isZero(): boolean {
    return this.value.isZero();
  }

  // ---- 格式化输出 ----

  /** 转为 8 位小数字符串 (Hyperliquid wire format) */
  toWire(): PriceString {
    return this.value.toFixed(PRECISION.PRICE);
  }

  /** 转为指定小数位数的字符串 */
  toFixed(dp: number = PRECISION.PRICE): string {
    return this.value.toFixed(dp);
  }

  /** 转为 USD 整数 (6 位小数) */
  toUsdInt(): number {
    return this.value.mul(10 ** PRECISION.USD).trunc().toNumber();
  }

  /** 转为价格整数 (8 位小数) */
  toPriceInt(): number {
    return this.value.mul(10 ** PRECISION.PRICE).trunc().toNumber();
  }

  /** 转为 number (仅用于显示/非资金用途) */
  toNumber(): number {
    return this.value.toNumber();
  }

  toString(): string {
    return this.value.toString();
  }

  // ---- 工厂方法 ----

  /** 从 wire 格式 (8 位小数字符串) 构造 */
  static fromWire(wire: string): DecimalBigInt {
    return new DecimalBigInt(wire);
  }

  /** 从 USD 整数 (6 位小数整数) 构造 */
  static fromUsdInt(usdInt: number): DecimalBigInt {
    return new DecimalBigInt(new Decimal(usdInt).div(10 ** PRECISION.USD));
  }

  /** 从价格整数 (8 位小数整数) 构造 */
  static fromPriceInt(priceInt: number): DecimalBigInt {
    return new DecimalBigInt(new Decimal(priceInt).div(10 ** PRECISION.PRICE));
  }

  /** 最小值为 0 */
  static zero(): DecimalBigInt {
    return new DecimalBigInt('0');
  }
}

/**
 * PnL 计算 — 高精度
 */
export function calculatePnl(
  side: 'long' | 'short',
  entryPrice: PriceString,
  exitPrice: PriceString,
  size: PriceString,
): PriceString {
  const entry = new DecimalBigInt(entryPrice);
  const exit = new DecimalBigInt(exitPrice);
  const sz = new DecimalBigInt(size);

  if (side === 'long') {
    return exit.sub(entry).mul(sz).toFixed(2);
  } else {
    return entry.sub(exit).mul(sz).toFixed(2);
  }
}

/**
 * 保证金计算
 */
export function calculateMargin(
  positionValue: PriceString,
  leverage: number,
): PriceString {
  return new DecimalBigInt(positionValue).div(String(leverage)).toFixed(2);
}

/**
 * 清算价格计算
 */
export function calculateLiquidationPrice(
  side: 'long' | 'short',
  entryPrice: PriceString,
  margin: PriceString,
  size: PriceString,
  mmr: PriceString, // Maintenance Margin Rate, e.g. "0.01" for 1%
): PriceString {
  const entry = new DecimalBigInt(entryPrice);
  const m = new DecimalBigInt(margin);
  const sz = new DecimalBigInt(size);
  const maintenanceRate = new DecimalBigInt(mmr);

  if (side === 'long') {
    // liq = entry - margin / (size * (1 - mmr))
    return entry.sub(m.div(sz.mul(new DecimalBigInt('1').sub(maintenanceRate)))).toFixed(8);
  } else {
    return entry.add(m.div(sz.mul(new DecimalBigInt('1').sub(maintenanceRate)))).toFixed(8);
  }
}

/**
 * 滑点计算: price * (1 ± slippage)
 */
export function applySlippage(
  price: PriceString,
  isBuy: boolean,
  slippage: number,
): PriceString {
  const p = new DecimalBigInt(price);
  const factor = new DecimalBigInt(String(1 + (isBuy ? slippage : -slippage)));
  return p.mul(factor).toWire();
}
