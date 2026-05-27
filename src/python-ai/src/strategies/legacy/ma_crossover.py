"""
双均线交叉策略 (Trend Following)

逻辑:
  快线(short_ma)上穿慢线(long_ma) → 做多
  快线下穿慢线 → 做空
  ATR 过滤: 波动率太低时不交易

参数:
  short_ma: 5-30 (默认 13)
  long_ma: 20-100 (默认 34)
  atr_threshold: 0.001-0.01 (默认 0.003)
"""

import numpy as np
from typing import Optional, Dict
from . import StrategyBase, Signal, register_strategy


@register_strategy('ma_crossover')
class MACrossover(StrategyBase):
    def __init__(self, timeframe: str = '1h'):
        super().__init__('ma_crossover', timeframe)
        self.short_ma = 30
        self.long_ma = 50
        self.atr_threshold = 0.003

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        close = data.get('close', [])
        if len(close) < self.long_ma + 5:
            return None

        closes = np.array(close, dtype=float)

        # 计算均线
        short = np.mean(closes[-self.short_ma:])
        long = np.mean(closes[-self.long_ma:])
        prev_short = np.mean(closes[-(self.short_ma+1):-1])
        prev_long = np.mean(closes[-(self.long_ma+1):-1])

        # ATR 过滤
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
                action='long', confidence=65,
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=size,
                metadata={'short_ma': float(short), 'long_ma': float(long), 'atr_pct': atr_pct},
            )

        # 死叉: 快线下穿慢线
        elif prev_short >= prev_long and short < long:
            sl = current_price + atr * 2.5
            tp = current_price - atr * 4.0
            size = self.calc_position_size(atr, 10000)
            return Signal(
                strategy_name=self.name, symbol=symbol,
                action='short', confidence=65,
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=size,
                metadata={'short_ma': float(short), 'long_ma': float(long), 'atr_pct': atr_pct},
            )

        return None
