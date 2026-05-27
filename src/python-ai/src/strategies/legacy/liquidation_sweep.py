"""
清算夹击策略 (Liquidation Cascade Sweep) — DeFi 独有 Alpha

逻辑:
  监控 Hyperliquid/Lighter 上的大规模清算事件
  密集清算 → 订单簿深度真空 → 价格过度偏离
  清算结束后 → 均值回归开仓

数据源:
  - Hyperliquid: userFills / l2Book 监测大额成交
  - Lighter: 清算事件 API
"""

import numpy as np
from typing import Optional, Dict, List
from . import StrategyBase, Signal, register_strategy


@register_strategy('liquidation_sweep')
class LiquidationSweep(StrategyBase):
    def __init__(self, timeframe: str = '5m'):
        super().__init__('liquidation_sweep', timeframe)
        self.liquidation_volume_window = 300  # 5分钟窗口
        self.liquidation_threshold = 500000   # $500k 清算触发
        self.reversion_lookback = 10          # 回归检测 K线数

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        close = data.get('close', [])
        liquidation_events = data.get('liquidation_events', [])
        orderbook_bids = data.get('orderbook_bids', [])
        orderbook_asks = data.get('orderbook_asks', [])

        if not close or len(close) < 20:
            return None

        current_price = float(close[-1])
        high = data.get('high', close)
        low = data.get('low', close)
        atr = self.calc_atr(high, low, close)

        # 分析清算事件
        recent_liquidations = [
            ev for ev in (liquidation_events or [])
            if ev.get('timestamp', 0) > (data.get('current_time', 0) - self.liquidation_volume_window * 1000)
        ]

        total_liquidated = sum(ev.get('size', 0) * ev.get('price', 0) for ev in recent_liquidations)

        if total_liquidated < self.liquidation_threshold:
            return None

        if not self.cooldown_check(symbol, min_interval_s=600):  # 10分钟冷却
            return None

        current_price_str = f'{current_price:.2f}'

        # 判断清算方向
        long_liquidations = sum(1 for ev in recent_liquidations if ev.get('side') == 'long')
        short_liquidations = sum(1 for ev in recent_liquidations if ev.get('side') == 'short')

        # 多头清算多 → 价格被打压 → 做多回归
        if long_liquidations > short_liquidations * 2:
            # 检查深度真空
            depth_gap = 0
            if orderbook_asks and len(orderbook_asks) > 1:
                depth_gap = (orderbook_asks[1][0] - orderbook_asks[0][0]) / orderbook_asks[0][0]

            sl = current_price - atr * 1.5
            tp = current_price + atr * 2.5
            return Signal(
                strategy_name=self.name, symbol=symbol, action='long',
                confidence=75, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={
                    'liquidated_usd': total_liquidated,
                    'long_liq': long_liquidations,
                    'short_liq': short_liquidations,
                    'depth_gap_pct': depth_gap,
                    'type': 'post_long_liquidation_recovery',
                },
            )

        # 空头清算多 → 价格被拉高 → 做空回归
        if short_liquidations > long_liquidations * 2:
            depth_gap = 0
            if orderbook_bids and len(orderbook_bids) > 1:
                depth_gap = (orderbook_bids[0][0] - orderbook_bids[1][0]) / orderbook_bids[0][0]

            sl = current_price + atr * 1.5
            tp = current_price - atr * 2.5
            return Signal(
                strategy_name=self.name, symbol=symbol, action='short',
                confidence=75, signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                metadata={
                    'liquidated_usd': total_liquidated,
                    'long_liq': long_liquidations,
                    'short_liq': short_liquidations,
                    'depth_gap_pct': depth_gap,
                    'type': 'post_short_liquidation_recovery',
                },
            )

        return None
