"""
布林带策略 (Mean Reversion + Breakout)

逻辑:
  价格触及下轨 + RSI < 30 → 做多
  价格触及上轨 + RSI > 70 → 做空
  价格突破带外 + 带宽扩张 → 突破方向开仓
"""

import numpy as np
from typing import Optional, Dict
from . import StrategyBase, Signal, register_strategy


@register_strategy('bollinger_bands')
class BollingerBands(StrategyBase):
    def __init__(self, timeframe: str = '1h'):
        super().__init__('bollinger_bands', timeframe)
        self.period = 20
        self.std_mult = 2.0

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        close = data.get('close', [])
        if len(close) < self.period + 5:
            return None

        closes = np.array(close, dtype=float)
        current_price = closes[-1]

        # 布林带计算
        ma = np.mean(closes[-self.period:])
        std = np.std(closes[-self.period:])
        upper = ma + self.std_mult * std
        lower = ma - self.std_mult * std
        bandwidth = (upper - lower) / ma  # 带宽百分比

        # %B 指标
        percent_b = (current_price - lower) / (upper - lower) if (upper - lower) > 0 else 0.5

        # RSI 辅助过滤
        deltas = np.diff(closes[-self.period-1:])
        gains = np.where(deltas > 0, deltas, 0)
        losses = np.where(deltas < 0, -deltas, 0)
        avg_gain = np.mean(gains[-14:]) if len(gains) >= 14 else 0
        avg_loss = np.mean(losses[-14:]) if len(losses) >= 14 else 0
        rsi = 100.0 - (100.0 / (1.0 + avg_gain / avg_loss)) if avg_loss > 0 else 50.0

        high = data.get('high', close)
        low = data.get('low', close)
        atr = self.calc_atr(high, low, close)

        if not self.cooldown_check(symbol):
            return None

        current_price_str = f'{current_price:.2f}'

        # 突破模式: 带宽扩张 + 突破上轨
        if bandwidth > 0.05 and current_price > upper and rsi > 70:
            sl = current_price - atr * 2.0
            tp = current_price + atr * 3.0
            return Signal(
                strategy_name=self.name, symbol=symbol, action='long',
                confidence=70, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'bandwidth': bandwidth, 'percent_b': percent_b, 'rsi': rsi},
            )

        # 突破模式: 带宽扩张 + 跌破下轨
        if bandwidth > 0.05 and current_price < lower and rsi < 30:
            sl = current_price + atr * 2.0
            tp = current_price - atr * 3.0
            return Signal(
                strategy_name=self.name, symbol=symbol, action='short',
                confidence=70, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'bandwidth': bandwidth, 'percent_b': percent_b, 'rsi': rsi},
            )

        # 均值回归: 触及下轨 + 超卖
        if current_price <= lower * 1.01 and rsi < 30:
            sl = current_price - atr * 1.5
            tp = current_price + atr * 2.5
            return Signal(
                strategy_name=self.name, symbol=symbol, action='long',
                confidence=60, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'bandwidth': bandwidth, 'percent_b': percent_b, 'rsi': rsi, 'type': 'reversion'},
            )

        # 均值回归: 触及上轨 + 超买
        if current_price >= upper * 0.99 and rsi > 70:
            sl = current_price + atr * 1.5
            tp = current_price - atr * 2.5
            return Signal(
                strategy_name=self.name, symbol=symbol, action='short',
                confidence=60, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'bandwidth': bandwidth, 'percent_b': percent_b, 'rsi': rsi, 'type': 'reversion'},
            )

        return None
