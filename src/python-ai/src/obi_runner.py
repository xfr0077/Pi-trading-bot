"""
OBI 策略运行器 — 订单簿失衡策略入口

工作流:
  LighterOrderbookProvider → OBI Strategy → gRPC → TS Engine
                                                    ↕
                                            RiskEngine (flip+confidence)
                                                    ↕
                                              DEX (Lighter)

依赖:
  - lighter-ts-sdk (通过 LighterOrderbookProvider)
  - TS Engine gRPC 服务
  - 环境变量: LIGHTER_*, TS_ENGINE_GRPC_URL
"""

import asyncio
import logging
import os
import time
from typing import Optional, Dict

from dotenv import load_dotenv
load_dotenv()

from strategies.orderbook_imbalance import OrderBookImbalance
from signal_client import SignalClient, SignalError, PositionInfo

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(name)s] %(levelname)s: %(message)s',
)
logger = logging.getLogger('obi_runner')


class OBIRunner:
    """OBI 策略运行器"""

    def __init__(self):
        # 配置
        self.symbols = os.getenv('SYMBOLS', 'ETH_USDT_Perp,BTC_USDT_Perp').split(',')
        self.grpc_target = os.getenv('TS_ENGINE_GRPC_URL', 'localhost:50051')
        self.interval_seconds = int(os.getenv('OBI_INTERVAL_SECONDS', '15'))
        self.portfolio_value = float(os.getenv('PORTFOLIO_VALUE', '10000'))

        # 状态
        self.strategy = OrderBookImbalance(timeframe='1m')
        self.last_positions: Dict[str, Optional[PositionInfo]] = {
            s: None for s in self.symbols
        }
        self._running = False

    async def get_orderbook_data(self, symbol: str) -> Optional[Dict]:
        """从 Lighter 获取订单簿数据"""
        from lighter_orderbook import LighterOrderbookProvider
        try:
            provider = LighterOrderbookProvider()
            await provider.connect()
            data = await provider.get_market_data(symbol)
            await provider.close()
            return data
        except Exception as e:
            logger.error(f"Failed to fetch orderbook for {symbol}: {e}")
            return None

    async def run(self):
        """主循环"""
        logger.info(f"🚀 OBI Runner started")
        logger.info(f"   Symbols: {', '.join(self.symbols)}")
        logger.info(f"   Interval: {self.interval_seconds}s")
        logger.info(f"   gRPC: {self.grpc_target}")

        self._running = True

        async with SignalClient(target=self.grpc_target) as client:
            # 启动时同步持仓
            try:
                synced = await client.get_all_positions()
                for sym, pos in synced.items():
                    self.last_positions[sym] = pos
                    logger.info(f"Position synced: {sym} {pos.side} size={pos.size}")
            except Exception as e:
                logger.warning(f"Initial position sync failed: {e}")

            while self._running:
                cycle_start = time.time()

                for symbol in self.symbols:
                    try:
                        await self._process_symbol(symbol, client)
                    except Exception as e:
                        logger.error(f"Error processing {symbol}: {e}")

                elapsed = time.time() - cycle_start
                wait = max(1, self.interval_seconds - elapsed)
                await asyncio.sleep(wait)

    async def _process_symbol(self, symbol: str, client: SignalClient):
        """处理单个币种的 OBI 信号"""
        # 1. 获取订单簿数据
        data = await self.get_orderbook_data(symbol)
        if not data:
            return

        # 2. OBI 策略生成信号
        signal = self.strategy.generate_signal(symbol, data)
        if not signal:
            return

        # 3. 冷却检查
        if not self.strategy.cooldown_check(symbol, min_interval_s=self.interval_seconds):
            return

        # 4. 发送信号到 TS Engine
        try:
            ack = await client.send_signal(
                symbol=signal.symbol,
                action=signal.action,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
                confidence=signal.confidence,
                position_size=signal.position_size,
                signal_price=signal.signal_price,
                max_slippage_bps=signal.max_slippage_bps,
                order_ttl_ms=signal.order_ttl_ms,
                order_type=signal.order_type,
            )

            # 更新本地持仓感知
            if ack.position is not None:
                self.last_positions[symbol] = ack.position
            elif ack.accepted and signal.action in ('long', 'short'):
                size = float(signal.position_size)
                self.last_positions[symbol] = PositionInfo(
                    symbol=symbol, side=signal.action, size=str(size),
                    entry_price=signal.signal_price,
                )

            imba = signal.metadata.get('imbalance', 0)
            logger.info(
                f"Signal: {signal.action} {symbol} "
                f"(conf={signal.confidence:.0f}%, imba={imba:+.2f}) "
                f"→ {'✅ accepted' if ack.accepted else f'❌ {ack.reason}'}"
            )

        except SignalError as e:
            logger.error(f"gRPC error for {symbol}: {e}")

    def stop(self):
        self._running = False


async def main():
    runner = OBIRunner()
    try:
        await runner.run()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        runner.stop()


if __name__ == "__main__":
    asyncio.run(main())
