"""
策略执行器 — 协调所有策略, 输出信号到 gRPC

工作流:
  Data Feeds → 各策略 generate_signal() → 信号聚合 → gRPC → TS Engine
                                    ↕
                              RiskEngine 权重分配
"""

import asyncio
import time
import logging
from typing import Dict, List, Optional, Any
from decimal import Decimal

from . import StrategyBase, Signal, list_strategies, get_strategy


logger = logging.getLogger('strategy_runner')


class StrategyRunner:
    """策略执行器 — 多策略并行运行"""

    def __init__(self, symbols: List[str], signal_sender=None):
        """
        Args:
            symbols: 交易对列表
            signal_sender: 异步函数, 接收 Signal 并发送到 gRPC
                           async def send(signal: Signal) -> bool
        """
        self.symbols = symbols
        self.send_signal = signal_sender
        self.strategies: Dict[str, StrategyBase] = {}
        self._running = False
        self._stats = {
            'signals_generated': 0,
            'signals_sent': 0,
            'signals_rejected': 0,
            'by_strategy': {},
        }

    def load_default_strategies(self):
        """加载所有可用策略"""
        for name in list_strategies():
            try:
                cls = get_strategy(name)
                self.strategies[name] = cls()
                logger.info(f"  ✅ {name}")
            except Exception as e:
                logger.warning(f"  ⚠️  {name}: {e}")

    def add_strategy(self, name: str, strategy: StrategyBase):
        self.strategies[name] = strategy

    async def run_once(self, market_data: Dict[str, Dict]) -> List[Signal]:
        """运行一轮所有策略

        Args:
            market_data: {symbol: {close, high, low, volume, funding_rate, ...}}

        Returns:
            List[Signal]: 本轮产生的所有信号
        """
        signals = []
        for symbol in self.symbols:
            data = market_data.get(symbol, {})
            if not data:
                continue

            for strategy_name, strategy in self.strategies.items():
                try:
                    signal = strategy.generate_signal(symbol, data)
                    if signal:
                        signals.append(signal)
                        self._stats['signals_generated'] += 1
                        self._stats['by_strategy'][strategy_name] = \
                            self._stats['by_strategy'].get(strategy_name, 0) + 1

                        if self.send_signal:
                            sent = await self.send_signal(signal)
                            if sent:
                                self._stats['signals_sent'] += 1
                            else:
                                self._stats['signals_rejected'] += 1

                except Exception as e:
                    logger.error(f"Strategy {strategy_name}/{symbol} error: {e}")

        return signals

    async def run_loop(self, data_provider, interval_sec: int = 60):
        """持续运行策略循环

        Args:
            data_provider: 异步函数, 返回 market_data dict
                          async def get_data() -> Dict[str, Dict]
            interval_sec: 运行间隔 (秒)
        """
        self._running = True
        logger.info(f"🚀 StrategyRunner started: {len(self.strategies)} strategies, {len(self.symbols)} symbols")

        while self._running:
            try:
                start = time.time()
                market_data = await data_provider()
                signals = await self.run_once(market_data)
                elapsed = time.time() - start

                if signals:
                    logger.info(f"  → {len(signals)} signals in {elapsed:.1f}s")

                # 动态调整间隔: 有信号时缩短, 无信号时延长
                wait = max(15, min(interval_sec, interval_sec - len(signals) * 5))
                await asyncio.sleep(wait)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Run loop error: {e}")
                await asyncio.sleep(interval_sec)

    def stop(self):
        self._running = False

    def get_stats(self) -> dict:
        return {**self._stats, 'active_strategies': len(self.strategies)}

    def status_report(self) -> str:
        lines = [
            f"\n{'='*50}",
            f"策略运行状态",
            f"{'='*50}",
            f"活跃策略: {len(self.strategies)}",
            f"监控币种: {len(self.symbols)}",
            f"  {', '.join(self.symbols)}",
            f"",
            f"信号统计:",
            f"  生成: {self._stats['signals_generated']}",
            f"  发送: {self._stats['signals_sent']}",
            f"  拒绝: {self._stats['signals_rejected']}",
            f"",
            f"各策略信号数:",
        ]
        for name, count in sorted(self._stats['by_strategy'].items()):
            lines.append(f"  {name}: {count}")
        lines.append(f"{'='*50}")
        return '\n'.join(lines)
