"""
EMA Crossover 策略 (Exponential Moving Average)

与 SMA 的区别:
  EMA 对近期价格赋予更高权重, 反应更快
  SMA 对所有价格一视同仁, 滞后更严重

逻辑:
  快线(short_ema)上穿慢线(long_ema) → 做多
  快线下穿慢线 → 做空
  ATR 过滤: 波动率太低时不交易

参数:
  short_ema: 5-30 (默认 10)
  long_ema: 20-60 (默认 40)
  atr_threshold: 0.001-0.01 (默认 0.003)
"""

import numpy as np
from typing import Optional, Dict
from . import StrategyBase, Signal, register_strategy


def ema(data: np.ndarray, period: int) -> np.ndarray:
    """计算指数移动平均"""
    alpha = 2.0 / (period + 1)
    result = np.zeros_like(data)
    result[0] = data[0]
    for i in range(1, len(data)):
        result[i] = alpha * data[i] + (1 - alpha) * result[i - 1]
    return result


@register_strategy('ema_crossover')
class EMACrossover(StrategyBase):
    def __init__(self, timeframe: str = '1h'):
        super().__init__('ema_crossover', timeframe)
        self.short_ema = 10
        self.long_ema = 40
        self.atr_threshold = 0.003

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        close = data.get('close', [])
        if len(close) < self.long_ema + 5:
            return None

        closes = np.array(close, dtype=float)

        # 计算 EMA (用全部数据以确保准确性)
        short = ema(closes, self.short_ema)[-1]
        long = ema(closes, self.long_ema)[-1]
        prev_short = ema(closes[:-1], self.short_ema)[-1] if len(closes) > 1 else short
        prev_long = ema(closes[:-1], self.long_ema)[-1] if len(closes) > 1 else long

        # ATR 过滤: 波动太低时不交易
        high = data.get('high', close)
        low = data.get('low', close)
        atr = self.calc_atr(high, low, close)
        current_price = closes[-1]
        atr_pct = atr / current_price if current_price > 0 else 0

        if atr_pct < self.atr_threshold:
            return None  # 波动太低, 不交易

        if not self.cooldown_check(symbol):
            return None

        current_price_str = f'{current_price:.2f}'

        # 金叉: 快线上穿慢线
        if prev_short <= prev_long and short > long:
            sl = current_price - atr * 2.5
            tp = current_price + atr * 4.0
            size = self.calc_position_size(atr, 10000)
            return Signal(
                strategy_name=self.name, symbol=symbol,
                action='long', confidence=68,
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=size,
                metadata={
                    'short_ema': float(short), 'long_ema': float(long),
                    'atr_pct': atr_pct, 'type': 'golden_cross',
                },
            )

        # 死叉: 快线下穿慢线
        elif prev_short >= prev_long and short < long:
            sl = current_price + atr * 2.5
            tp = current_price - atr * 4.0
            size = self.calc_position_size(atr, 10000)
            return Signal(
                strategy_name=self.name, symbol=symbol,
                action='short', confidence=68,
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=size,
                metadata={
                    'short_ema': float(short), 'long_ema': float(long),
                    'atr_pct': atr_pct, 'type': 'death_cross',
                },
            )

        return None
