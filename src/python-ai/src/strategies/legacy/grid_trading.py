"""
网格交易策略 (Range-bound Market)

逻辑:
  在价格区间 [lower, upper] 内均匀部署 N 个网格
  每格间距 = (upper - lower) / N
  价格触达网格线时: 上轨卖, 下轨买
  突破区间时暂停网格

适合: 横盘震荡市 (Lighter 订单簿 DEX 做市)
"""

import numpy as np
from typing import Optional, Dict, List
from . import StrategyBase, Signal, register_strategy


@register_strategy('grid_trading')
class GridTrading(StrategyBase):
    def __init__(self, timeframe: str = '1h'):
        super().__init__('grid_trading', timeframe)
        self.n_grids = 10
        self.grid_pct = 0.05  # 网格总宽度 5%
        self.position_per_grid = 0.01  # 每格 1% 资金
        self.grid_levels: Dict[str, List[float]] = {}  # symbol -> grid prices

    def _build_grid(self, symbol: str, price: float) -> List[float]:
        half_range = price * self.grid_pct / 2
        lower = price - half_range
        upper = price + half_range
        step = (upper - lower) / self.n_grids
        return [lower + i * step for i in range(self.n_grids + 1)]

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        close = data.get('close', [])
        if len(close) < 5:
            return None
        current_price = float(close[-1])

        # 初始化网格
        if symbol not in self.grid_levels:
            self.grid_levels[symbol] = self._build_grid(symbol, current_price)

        grid = self.grid_levels[symbol]
        price_range = grid[-1] - grid[0]

        # 检测是否突破网格
        if current_price > grid[-1] * 1.02 or current_price < grid[0] * 0.98:
            # 突破 → 重建网格
            self.grid_levels[symbol] = self._build_grid(symbol, current_price)
            return Signal(
                strategy_name=self.name, symbol=symbol, action='close',
                confidence=90, signal_price=f'{current_price:.2f}',
                stop_loss='0', take_profit='0',
                position_size='0',
                metadata={'reason': 'breakout_rebuild', 'grid_range': f'{grid[0]:.2f}-{grid[-1]:.2f}'},
            )

        if not self.cooldown_check(symbol, min_interval_s=120):
            return None

        # 找最近的网格线
        distances = [abs(current_price - g) for g in grid]
        min_dist_idx = int(np.argmin(distances))
        nearest_grid = grid[min_dist_idx]

        # 距离网格线 < 0.1% → 触发交易
        threshold = price_range * 0.02
        if abs(current_price - nearest_grid) > threshold:
            return None

        # 在网格下半部分 → 买入
        if min_dist_idx <= self.n_grids // 2:
            tp = grid[-1]
            sl = grid[0] * 0.97
            return Signal(
                strategy_name=self.name, symbol=symbol, action='long',
                confidence=55, signal_price=f'{current_price:.2f}',
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=f'{self.position_per_grid:.4f}',
                metadata={'grid_idx': min_dist_idx, 'grid_total': self.n_grids},
            )
        # 在上半部分 → 卖出
        else:
            tp = grid[0]
            sl = grid[-1] * 1.03
            return Signal(
                strategy_name=self.name, symbol=symbol, action='short',
                confidence=55, signal_price=f'{current_price:.2f}',
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=f'{self.position_per_grid:.4f}',
                metadata={'grid_idx': min_dist_idx, 'grid_total': self.n_grids},
            )
