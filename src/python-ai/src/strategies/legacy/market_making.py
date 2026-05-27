"""
订单簿做市策略 (Market Making) — 专为 Lighter 订单簿 DEX 设计

逻辑:
  在买卖双边同时挂限价单
  价格锚定: mid_price ± spread/2
  spread 随波动率自动调整
  库存管理: 净持仓偏斜时调整报价

适合: Lighter 订单簿, 赚取 maker 返佣 + 价差
"""

import numpy as np
from typing import Optional, Dict, List, Tuple
from . import StrategyBase, Signal, register_strategy


@register_strategy('market_making')
class MarketMaking(StrategyBase):
    def __init__(self, timeframe: str = '1m'):
        super().__init__('market_making', timeframe)
        self.base_spread_bps = 5      # 基础价差 5 bps
        self.order_size = 0.01         # 每单大小
        self.max_inventory_pct = 0.3   # 最大库存比例
        self.num_orders_per_side = 3   # 每侧挂单数

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        orderbook_bids = data.get('orderbook_bids', [])
        orderbook_asks = data.get('orderbook_asks', [])
        close = data.get('close', [])

        if not orderbook_bids or not orderbook_asks or len(close) < 20:
            return None

        best_bid = orderbook_bids[0][0]
        best_ask = orderbook_asks[0][0]
        mid_price = (best_bid + best_ask) / 2
        current_spread_bps = (best_ask - best_bid) / mid_price * 10000

        high = data.get('high', close)
        low = data.get('low', close)
        atr = self.calc_atr(high, low, close)
        atr_pct = atr / mid_price if mid_price > 0 else 0

        # 波动率调整价差
        vol_multiplier = 1.0
        if atr_pct > 0.02:
            vol_multiplier = 2.0  # 高波动 → 扩大价差
        elif atr_pct < 0.005:
            vol_multiplier = 0.8  # 低波动 → 缩小价差

        dynamic_spread = self.base_spread_bps * vol_multiplier

        # 只在价差合理时报价
        if current_spread_bps > dynamic_spread * 3:
            return None  # 价差太大, 暂停做市

        if not self.cooldown_check(symbol, min_interval_s=30):
            return None

        current_price_str = f'{mid_price:.2f}'

        # 库存管理: 如果有净持仓, 偏向缺的方向报价
        position = data.get('current_position', 0)
        inventory_skew = 0
        if abs(position) > 0:
            inventory_skew = -position / (self.order_size * self.num_orders_per_side)
            inventory_skew = max(-self.max_inventory_pct, min(self.max_inventory_pct, inventory_skew))

        # 生成双边报价
        half_spread = dynamic_spread / 2 * (1 - inventory_skew)
        bid_price = mid_price * (1 - half_spread / 10000)
        ask_price = mid_price * (1 + half_spread / 10000)

        # 返回做市信号 (post-only limit orders on both sides)
        # 注意: 做市策略通常需要连续发出多个信号来维持订单簿存在
        # 这里发出一个代表性信号, 由执行层拆分为双边挂单
        return Signal(
            strategy_name=self.name, symbol=symbol, action='long',
            confidence=50, signal_price=current_price_str,
            stop_loss='0', take_profit='0',
            position_size=str(self.order_size),
            order_type='limit',
            max_slippage_bps=1,
            metadata={
                'type': 'market_making',
                'bid_price': f'{bid_price:.2f}',
                'ask_price': f'{ask_price:.2f}',
                'spread_bps': dynamic_spread,
                'num_orders': self.num_orders_per_side,
                'inventory_skew': inventory_skew,
            },
        )
