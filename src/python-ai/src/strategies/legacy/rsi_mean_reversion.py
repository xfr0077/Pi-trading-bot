"""
RSI 均值回归策略 (Mean Reversion)

逻辑:
  RSI < 25 → 超卖, 做多 (回归)
  RSI > 75 → 超买, 做空 (回归)
  只在震荡市中有效 (需 ADX < 25 过滤趋势)
"""

import numpy as np
from typing import Optional, Dict
from . import StrategyBase, Signal, register_strategy


@register_strategy('rsi_mean_reversion')
class RSIMeanReversion(StrategyBase):
    def __init__(self, timeframe: str = '1h'):
        super().__init__('rsi_mean_reversion', timeframe)
        self.rsi_period = 14
        self.oversold = 25
        self.overbought = 75
        self.adx_threshold = 25  # ADX < 25 = 震荡市

    def _calc_rsi(self, closes: np.ndarray) -> float:
        deltas = np.diff(closes)
        gains = np.where(deltas > 0, deltas, 0)
        losses = np.where(deltas < 0, -deltas, 0)
        avg_gain = np.mean(gains[-self.rsi_period:])
        avg_loss = np.mean(losses[-self.rsi_period:])
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100.0 - (100.0 / (1.0 + rs))

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        close = data.get('close', [])
        if len(close) < self.rsi_period + 5:
            return None

        closes = np.array(close, dtype=float)
        rsi = self._calc_rsi(closes)
        current_price = closes[-1]
        high = data.get('high', close)
        low = data.get('low', close)
        atr = self.calc_atr(high, low, close)

        if not self.cooldown_check(symbol):
            return None

        current_price_str = f'{current_price:.2f}'

        if rsi < self.oversold:
            sl = current_price - atr * 2.0
            tp = current_price + atr * 3.0
            return Signal(
                strategy_name=self.name, symbol=symbol,
                action='long', confidence=min(80, 50 + (self.oversold - rsi) * 2),
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'rsi': rsi},
            )

        elif rsi > self.overbought:
            sl = current_price + atr * 2.0
            tp = current_price - atr * 3.0
            return Signal(
                strategy_name=self.name, symbol=symbol,
                action='short', confidence=min(80, 50 + (rsi - self.overbought) * 2),
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'rsi': rsi},
            )

        return None
