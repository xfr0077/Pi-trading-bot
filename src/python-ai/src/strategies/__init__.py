"""
策略框架 — 所有策略的基类和注册表

架构:
  StrategyBase (抽象基类)
    ├─ TrendFollowing
    │   ├─ MACrossover      (双均线交叉)
    │   └─ MACDTrend        (MACD 趋势确认)
    ├─ MeanReversion
    │   ├─ RSIMeanRev       (RSI 均值回归)
    │   └─ BollingerBands   (布林带回归)
    ├─ Momentum
    │   ├─ Breakout         (突破策略)
    │   └─ FundingArbitrage (资金费率套利)
    ├─ MarketMaking         (订单簿做市)
    ├─ GridTrading          (网格交易)
    └─ LiquidationSweep     (清算夹击)

每个策略继承 StrategyBase, 实现 generate_signal() 方法
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
from decimal import Decimal
import time


@dataclass
class Signal:
    """策略输出信号"""
    strategy_name: str
    symbol: str
    action: str           # 'long' | 'short' | 'close' | 'hold'
    confidence: float     # 0-100
    signal_price: str     # string 避免精度损失
    stop_loss: str
    take_profit: str
    position_size: str
    max_slippage_bps: int = 10
    order_ttl_ms: int = 300000
    order_type: str = "market"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            'signal_id': f'{self.strategy_name}-{int(time.time()*1000)}',
            'symbol': self.symbol,
            'action': self.action,
            'confidence': self.confidence,
            'signal_price': self.signal_price,
            'stop_loss': self.stop_loss,
            'take_profit': self.take_profit,
            'position_size': self.position_size,
            'max_slippage_bps': self.max_slippage_bps,
            'order_ttl_ms': self.order_ttl_ms,
            'order_type': self.order_type,
        }


class StrategyBase(ABC):
    """策略基类"""

    def __init__(self, name: str, timeframe: str = '1h'):
        self.name = name
        self.timeframe = timeframe
        self.last_signal_time: Dict[str, float] = {}  # symbol -> timestamp

    @abstractmethod
    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        """生成交易信号

        Args:
            symbol: 币种
            data: 市场数据, 包含:
                - 'close': List[float] 收盘价序列
                - 'high': List[float]
                - 'low': List[float]
                - 'volume': List[float]
                - 'funding_rate': Optional[float] 当前资金费率
                - 'orderbook_bids': Optional[List[tuple]] (price, size)
                - 'orderbook_asks': Optional[List[tuple]]

        Returns:
            Optional[Signal]: 信号或 None (不交易)
        """
        pass

    def cooldown_check(self, symbol: str, min_interval_s: float = 300, bar_index: int = None) -> bool:
        """冷却检查: 防止同一 symbol 频繁发信号

        Args:
            symbol: 币种
            min_interval_s: 最小间隔 (秒, 或 bar 数)
            bar_index: 回测模式下传入 bar 索引代替时间

        Returns:
            bool: True = 允许发信号
        """
        last = self.last_signal_time.get(symbol, 0)

        if bar_index is not None:
            # 回测模式: 用 bar 间隔比较
            if bar_index - last < max(1, min_interval_s // 60):
                return False
            self.last_signal_time[symbol] = bar_index
        else:
            # 实盘模式: 用真实时间
            if time.time() - last < min_interval_s:
                return False
            self.last_signal_time[symbol] = time.time()

        return True

    # 硬性仓位上限 (防止爆仓)
    MAX_POSITION_SIZE = 0.1   # ETH/BTC 最大 0.1 个
    MAX_RISK_PER_TRADE = 0.02 # 每笔最大风险 2%

    def calc_position_size(
        self,
        atr: float,
        portfolio_value: float,
        risk_per_trade: float = None,
    ) -> str:
        """ATR 动态仓位计算 (带硬上限)"""
        if risk_per_trade is None:
            risk_per_trade = self.MAX_RISK_PER_TRADE

        if atr <= 0 or portfolio_value <= 0:
            return str(self.MAX_POSITION_SIZE)

        risk_amount = portfolio_value * risk_per_trade
        size = risk_amount / atr

        # 应用硬上限
        size = min(size, self.MAX_POSITION_SIZE)
        # 最小下限
        size = max(size, self.MAX_POSITION_SIZE * 0.01)

        return f'{size:.6f}'

    def calc_atr(self, high: List[float], low: List[float], close: List[float], period: int = 14) -> float:
        """计算 ATR"""
        if len(high) < period + 1 or len(low) < period + 1 or len(close) < period + 1:
            return 0
        tr_values = []
        for i in range(-period, 0):
            tr = max(
                high[i] - low[i],
                abs(high[i] - close[i - 1]),
                abs(low[i] - close[i - 1]),
            )
            tr_values.append(tr)
        return sum(tr_values) / len(tr_values) if tr_values else 0


# 策略注册表
_registry: Dict[str, type] = {}


def register_strategy(name: str):
    """装饰器: 注册策略"""
    def decorator(cls):
        _registry[name] = cls
        return cls
    return decorator


def get_strategy(name: str) -> type:
    if name not in _registry:
        available = ', '.join(_registry.keys())
        raise ValueError(f"Unknown strategy '{name}'. Available: {available}")
    return _registry[name]


def list_strategies() -> List[str]:
    return list(_registry.keys())


# 导入所有策略触发注册
from . import ema_crossover
from . import ma_crossover  # 保留用于对比
from . import rsi_mean_reversion
from . import bollinger_bands
from . import macd_trend
from . import grid_trading
from . import breakout
from . import market_making
from . import funding_arbitrage
from . import liquidation_sweep
from . import orderbook_imbalance
