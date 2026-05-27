"""
突破策略 (Momentum Breakout)

逻辑:
  价格突破近期最高点 + 成交量放大 → 做多
  价格跌破近期最低点 + 成交量放大 → 做空
  使用 ATR 动态调整突破阈值
"""

import numpy as np
from typing import Optional, Dict
from . import StrategyBase, Signal, register_strategy


@register_strategy('breakout')
class Breakout(StrategyBase):
    def __init__(self, timeframe: str = '1h'):
        super().__init__('breakout', timeframe)
        self.lookback = 20
        self.volume_mult = 1.5

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        close = data.get('close', [])
        volume = data.get('volume', [])
        if len(close) < self.lookback + 5 or len(volume) < self.lookback + 5:
            return None

        closes = np.array(close, dtype=float)
        volumes = np.array(volume, dtype=float)
        high = data.get('high', close)
        low = data.get('low', close)
        current_price = closes[-1]
        atr = self.calc_atr(high, low, close)

        # 寻找近期最高/最低
        recent_high = np.max(closes[-self.lookback:-1])  # 排除当前K线
        recent_low = np.min(closes[-self.lookback:-1])
        avg_volume = np.mean(volumes[-self.lookback:-1])
        current_volume = volumes[-1]

        volume_surge = current_volume > avg_volume * self.volume_mult

        if not self.cooldown_check(symbol):
            return None

        current_price_str = f'{current_price:.2f}'

        # 向上突破: 价格 > 近期高点 + 成交量放大
        if current_price > recent_high and volume_surge:
            sl = current_price - atr * 2.0
            tp = current_price + atr * 3.5
            confidence = 65 + (10 if volume_surge else 0)
            return Signal(
                strategy_name=self.name, symbol=symbol, action='long',
                confidence=min(confidence, 90),
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'breakout_level': float(recent_high), 'volume_ratio': float(current_volume / avg_volume)},
            )

        # 向下突破: 价格 < 近期低点 + 成交量放大
        if current_price < recent_low and volume_surge:
            sl = current_price + atr * 2.0
            tp = current_price - atr * 3.5
            confidence = 65 + (10 if volume_surge else 0)
            return Signal(
                strategy_name=self.name, symbol=symbol, action='short',
                confidence=min(confidence, 90),
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'breakout_level': float(recent_low), 'volume_ratio': float(current_volume / avg_volume)},
            )

        return None
