"""
Order Book Imbalance (OBI) 策略

核心逻辑:
  不预测价格涨跌, 而是监测买卖盘力量对比
  买单量 > 卖单量 × 阈值 → 大资金在堆积 → 价格要涨 → 做多
  卖单量 > 买单量 × 阈值 → 大资金在卖出 → 价格要跌 → 做空

信号源:
  L2 订单簿 (bid_sizes, ask_sizes)

参考:
  alpacahq/example-hftish (860 stars)
  Darryl Shen, 2015 - Order Book Imbalance Strategy

用法:
  需要传入 orderbook_bids 和 orderbook_asks 数据
"""

import numpy as np
from typing import Optional, Dict, List, Tuple
from . import StrategyBase, Signal, register_strategy


def calc_imbalance(bids: List[Tuple[float, float]], 
                    asks: List[Tuple[float, float]], 
                    depth_levels: int = 10) -> float:
    """
    计算订单簿失衡度

    Args:
        bids: [(price, size), ...] 买单列表 (从高到低)
        asks: [(price, size), ...] 卖单列表 (从低到高)
        depth_levels: 考虑的深度档位数

    Returns:
        float: -1.0 (完全偏卖) 到 +1.0 (完全偏买)
    """
    if not bids or not asks:
        return 0.0

    # 取前 N 档
    top_bids = bids[:min(depth_levels, len(bids))]
    top_asks = asks[:min(depth_levels, len(asks))]

    bid_volume = sum(sz for _, sz in top_bids)
    ask_volume = sum(sz for _, sz in top_asks)

    total = bid_volume + ask_volume
    if total == 0:
        return 0.0

    # 失衡度: +1 = 全买单, -1 = 全卖单, 0 = 平衡
    return (bid_volume - ask_volume) / total


def calc_weighted_imbalance(bids: List[Tuple[float, float]],
                             asks: List[Tuple[float, float]],
                             mid_price: float,
                             depth_pct: float = 0.02) -> float:
    """
    加权订单簿失衡度 (按价格远近加权)
    
    离中间价越近的订单权重越大
    """
    if not bids or not asks or mid_price <= 0:
        return 0.0

    bid_vol = 0.0
    ask_vol = 0.0
    threshold = mid_price * depth_pct

    for price, size in bids:
        if price >= mid_price - threshold:
            weight = 1 - (mid_price - price) / threshold
            bid_vol += size * max(0.1, weight)

    for price, size in asks:
        if price <= mid_price + threshold:
            weight = 1 - (price - mid_price) / threshold
            ask_vol += size * max(0.1, weight)

    total = bid_vol + ask_vol
    if total == 0:
        return 0.0

    return (bid_vol - ask_vol) / total


@register_strategy('orderbook_imbalance')
class OrderBookImbalance(StrategyBase):
    """
    OBI 策略 (改进版)

    改进点:
      1. 滑动窗口均值 — 用最近 N 次采样的平均失衡度
      2. 极端阈值 — 失衡度超过 ±0.6 才交易
      3. 价格趋势确认 — 失衡度 + 价格同方向才触发

    参数:
        imbalance_threshold: 触发交易的最小失衡度 (默认 0.5)
        depth_levels: 考虑的深度档位数 (默认 10)
        window_size: 滑动窗口大小 (默认 5)
        price_trend_bars: 价格趋势确认的 bar 数 (默认 3)
        min_spread_bps: 最小价差 (默认 0.5)
        max_spread_bps: 最大价差 (默认 50)
        cooldown_bars: 交易后冷却 bar 数 (默认 10)
    """

    def __init__(self, timeframe: str = '1m'):
        super().__init__('orderbook_imbalance', timeframe)
        self.imbalance_threshold = 0.50    # 更高阈值, 过滤噪音
        self.depth_levels = 10             # 深度档位
        self.window_size = 5               # 滑动窗口
        self.price_trend_bars = 3          # 价格趋势确认
        self.min_spread_bps = 0.5          # 最小价差 (Lighter 极窄)
        self.max_spread_bps = 50.0         # 最大价差
        self.cooldown_bars = 10            # 冷却期 (更多 bar)
        self.use_weighted = True           # 使用加权计算
        self._bar_counter: Dict[str, int] = {}  # symbol -> bar count
        self._imba_history: Dict[str, List[float]] = {}  # symbol -> [imba, ...]
        self._price_history: Dict[str, List[float]] = {}  # symbol -> [price, ...]

    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        bids = data.get('orderbook_bids', [])
        asks = data.get('orderbook_asks', [])
        close = data.get('close', [])

        if not bids or not asks or not close:
            return None

        # 冷却检查 (基于 bar 数)
        bar_count = self._bar_counter.get(symbol, self.cooldown_bars)
        if bar_count < self.cooldown_bars:
            self._bar_counter[symbol] = bar_count + 1
            return None
        self._bar_counter[symbol] = 0

        # 计算中间价和价差
        best_bid = bids[0][0]
        best_ask = asks[0][0]
        mid_price = (best_bid + best_ask) / 2
        spread_bps = (best_ask - best_bid) / mid_price * 10000 if mid_price > 0 else 0

        # 价差过滤
        if spread_bps < self.min_spread_bps or spread_bps > self.max_spread_bps:
            return None

        # 计算失衡度
        if self.use_weighted:
            imbalance = calc_weighted_imbalance(bids, asks, mid_price, depth_pct=0.02)
        else:
            imbalance = calc_imbalance(bids, asks, self.depth_levels)

        current_price = close[-1]
        current_price_str = f'{current_price:.2f}'

        # === 改进 1: 滑动窗口均值 ===
        history = self._imba_history.setdefault(symbol, [])
        history.append(imbalance)
        if len(history) > self.window_size:
            history.pop(0)

        if len(history) < self.window_size:
            return None  # 窗口未满, 不交易

        smoothed_imba = sum(history) / len(history)

        # === 改进 2: 价格趋势确认 ===
        price_history = self._price_history.setdefault(symbol, [])
        price_history.append(current_price)
        if len(price_history) > self.price_trend_bars + 1:
            price_history.pop(0)

        price_trend = 0
        if len(price_history) >= self.price_trend_bars + 1:
            # 价格趋势: 最近 N bar 的方向
            price_trend = price_history[-1] - price_history[0]

        atr = self.calc_atr(
            data.get('high', close),
            data.get('low', close),
            close
        )

        # === 信号判断 (带价格确认) ===

        # 做多条件: 平滑失衡 > 阈值 + 价格在涨 (或至少没跌)
        if smoothed_imba > self.imbalance_threshold and price_trend >= 0:
            confidence = min(80, 50 + abs(smoothed_imba) * 60)
            sl = current_price - atr * 1.8
            tp = current_price + atr * 2.5

            return Signal(
                strategy_name=self.name, symbol=symbol,
                action='long', confidence=confidence,
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                max_slippage_bps=5,
                metadata={
                    'imbalance': float(smoothed_imba),
                    'raw_imbalance': float(imbalance),
                    'price_trend': float(price_trend),
                    'bid_volume': sum(s for _, s in bids[:self.depth_levels]),
                    'ask_volume': sum(s for _, s in asks[:self.depth_levels]),
                    'spread_bps': spread_bps,
                    'window_avg': True,
                    'type': 'bid_dominated_confirmed',
                },
            )

        # 做空条件: 平滑失衡 < -阈值 + 价格在跌 (或至少没涨)
        if smoothed_imba < -self.imbalance_threshold and price_trend <= 0:
            confidence = min(80, 50 + abs(smoothed_imba) * 60)
            sl = current_price + atr * 1.8
            tp = current_price - atr * 2.5

            return Signal(
                strategy_name=self.name, symbol=symbol,
                action='short', confidence=confidence,
                signal_price=current_price_str,
                stop_loss=f'{sl:.2f}', take_profit=f'{tp:.2f}',
                position_size=self.calc_position_size(atr, 10000),
                max_slippage_bps=5,
                metadata={
                    'imbalance': float(smoothed_imba),
                    'raw_imbalance': float(imbalance),
                    'price_trend': float(price_trend),
                    'bid_volume': sum(s for _, s in bids[:self.depth_levels]),
                    'ask_volume': sum(s for _, s in asks[:self.depth_levels]),
                    'spread_bps': spread_bps,
                    'window_avg': True,
                    'type': 'ask_dominated_confirmed',
                },
            )

        return None
