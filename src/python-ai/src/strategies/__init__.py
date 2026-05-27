"""
OBI 策略框架 — 订单簿失衡策略

当前仅运行 OBI (Order Book Imbalance) 策略。
旧策略已归档到 legacy/ 目录。

信号流程:
  OBI Strategy → gRPC → TS Engine → RiskEngine(flip+confidence) → DEX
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
    action: str           # 'long' | 'short'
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

    def __init__(self, name: str, timeframe: str = '1m'):
        self.name = name
        self.timeframe = timeframe
        self.last_signal_time: Dict[str, float] = {}

    @abstractmethod
    def generate_signal(self, symbol: str, data: Dict) -> Optional[Signal]:
        pass

    def cooldown_check(self, symbol: str, min_interval_s: float = 300,
                       bar_index: int = None) -> bool:
        last = self.last_signal_time.get(symbol, 0)
        if bar_index is not None:
            if bar_index - last < max(1, min_interval_s // 60):
                return False
            self.last_signal_time[symbol] = bar_index
        else:
            if time.time() - last < min_interval_s:
                return False
            self.last_signal_time[symbol] = time.time()
        return True

    MAX_POSITION_SIZE = 0.1
    MAX_RISK_PER_TRADE = 0.02

    def calc_position_size(self, atr: float, portfolio_value: float,
                           risk_per_trade: float = None) -> str:
        if risk_per_trade is None:
            risk_per_trade = self.MAX_RISK_PER_TRADE
        if atr <= 0 or portfolio_value <= 0:
            return str(self.MAX_POSITION_SIZE)
        risk_amount = portfolio_value * risk_per_trade
        size = risk_amount / atr
        size = min(size, self.MAX_POSITION_SIZE)
        size = max(size, self.MAX_POSITION_SIZE * 0.01)
        return f'{size:.6f}'

    def calc_atr(self, high: List[float], low: List[float], close: List[float],
                 period: int = 14) -> float:
        if len(high) < period + 1 or len(low) < period + 1 or len(close) < period + 1:
            return 0
        tr_values = []
        for i in range(-period, 0):
            tr = max(high[i] - low[i], abs(high[i] - close[i - 1]),
                     abs(low[i] - close[i - 1]))
            tr_values.append(tr)
        return sum(tr_values) / len(tr_values) if tr_values else 0


# 策略注册表
_registry: Dict[str, type] = {}


def register_strategy(name: str):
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


# 只注册 OBI 策略
from . import orderbook_imbalance
