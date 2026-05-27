"""
MACD 趋势确认策略

逻辑:
  MACD 线上穿信号线 + 柱状图为正 → 做多
  MACD 线下穿信号线 + 柱状图为负 → 做空
  MACD 与价格顶背离/底背离 → 反转信号
"""

import numpy as np
from typing import Optional, Dict
from . import StrategyBase, Signal, register_strategy


@register_strategy('macd_trend')
class MACDTrend(StrategyBase):
    def __init__(self, timeframe: str = '1h'):
        super().__init__('macd_trend', timeframe)
        self.fast = 12
        self.slow = 26
        self.signal = 9

    def _calc_ema(self, data: np.ndarray, period: int) -> np.ndarray:
        alpha = 2 / (period + 1)
        ema = np.zeros_like(data)
        ema[0] = data[0]
        for i in range(1, len(data)):
            ema[i] = alpha * data[i] + (1 - alpha) * ema[i-1]
        return ema

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        close = data.get('close', [])
        if len(close) < self.slow + self.signal + 5:
            return None

        closes = np.array(close, dtype=float)

        # MACD 计算
        ema_fast = self._calc_ema(closes, self.fast)
        ema_slow = self._calc_ema(closes, self.slow)
        macd_line = ema_fast - ema_slow
        signal_line = self._calc_ema(macd_line, self.signal)
        histogram = macd_line - signal_line

        current_price = closes[-1]
        high = data.get('high', close)
        low = data.get('low', close)
        atr = self.calc_atr(high, low, close)

        # 判断交叉 (最后3个柱)
        prev_hist = histogram[-3]
        curr_hist = histogram[-2]
        latest_hist = histogram[-1]

        if not self.cooldown_check(symbol):
            return None

        current_price_str = f'{current_price:.2f}'
        macd_val = float(macd_line[-1])
        sig_val = float(signal_line[-1])

        # MACD 金叉: 柱状图从负转正
        if prev_hist < 0 and latest_hist > 0 and macd_val > sig_val:
            sl = current_price - atr * 2.5
            tp = current_price + atr * 4.0
            return Signal(
                strategy_name=self.name, symbol=symbol, action='long',
                confidence=68, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'macd': macd_val, 'signal': sig_val, 'histogram': float(latest_hist)},
            )

        # MACD 死叉: 柱状图从正转负
        if prev_hist > 0 and latest_hist < 0 and macd_val < sig_val:
            sl = current_price + atr * 2.5
            tp = current_price - atr * 4.0
            return Signal(
                strategy_name=self.name, symbol=symbol, action='short',
                confidence=68, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={'macd': macd_val, 'signal': sig_val, 'histogram': float(latest_hist)},
            )

        # 底背离检测: 价格新低但 MACD 抬升
        if len(closes) >= 20:
            price_20d_ago = closes[-20]
            macd_20d_ago = macd_line[-20]
            if current_price < price_20d_ago and macd_val > macd_20d_ago * 1.1:
                sl = current_price - atr * 2.0
                tp = current_price + atr * 3.5
                return Signal(
                    strategy_name=self.name, symbol=symbol, action='long',
                    confidence=75, signal_price=current_price_str,
                    stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                    position_size=self.calc_position_size(atr, 10000),
                    metadata={'macd': macd_val, 'divergence': 'bullish'},
                )

        return None
