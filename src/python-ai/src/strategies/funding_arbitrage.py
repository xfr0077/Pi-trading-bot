"""
资金费率套利策略 (Funding Rate Arbitrage) — DeFi 独有 Alpha

逻辑:
  监控全市场资金费率
  费率极端正 → 做空 (收资金费)
  费率极端负 → 做多 (收资金费)
  同时用现货对冲 delta (如有现货市场)

适合: Hyperliquid (1h 结算), Lighter (>1h 结算)
"""

import numpy as np
from typing import Optional, Dict
from . import StrategyBase, Signal, register_strategy


@register_strategy('funding_arbitrage')
class FundingArbitrage(StrategyBase):
    def __init__(self, timeframe: str = '1h'):
        super().__init__('funding_arbitrage', timeframe)
        self.entry_threshold = 0.001   # 0.1% per 8h
        self.exit_threshold = 0.0002   # 0.02% per 8h
        self.max_funding_positions = 3

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        close = data.get('close', [])
        funding_rate = data.get('funding_rate')
        if not close or funding_rate is None:
            return None

        current_price = float(close[-1])
        high = data.get('high', close)
        low = data.get('low', close)
        atr = self.calc_atr(high, low, close)

        if not self.cooldown_check(symbol, min_interval_s=1800):  # 30分钟冷却
            return None

        current_price_str = f'{current_price:.2f}'

        # 极端正费率: 做空 (收资金费)
        if funding_rate > self.entry_threshold:
            # 年化收益 = 费率 * 3 * 365
            annualized = funding_rate * 3 * 365 * 100
            confidence = min(70, 40 + annualized)

            sl = current_price + atr * 3.0  # 宽松止损
            tp = current_price - atr * 2.0
            return Signal(
                strategy_name=self.name, symbol=symbol, action='short',
                confidence=confidence, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000, risk_per_trade=0.01),
                order_ttl_ms=28800000,  # 8h 超时
                metadata={
                    'funding_rate': funding_rate,
                    'annualized_pct': annualized,
                    'type': 'short_for_funding',
                },
            )

        # 极端负费率: 做多 (收资金费)
        elif funding_rate < -self.entry_threshold:
            annualized = abs(funding_rate) * 3 * 365 * 100
            confidence = min(70, 40 + annualized)

            sl = current_price - atr * 3.0
            tp = current_price + atr * 2.0
            return Signal(
                strategy_name=self.name, symbol=symbol, action='long',
                confidence=confidence, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000, risk_per_trade=0.01),
                order_ttl_ms=28800000,
                metadata={
                    'funding_rate': funding_rate,
                    'annualized_pct': annualized,
                    'type': 'long_for_funding',
                },
            )

        return None
