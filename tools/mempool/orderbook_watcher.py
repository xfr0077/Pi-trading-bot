#!/usr/bin/env python3
"""
Hyperliquid L2 订单簿大单监听器

功能:
  1. WebSocket 订阅 l2Book / bbo 频道
  2. 检测大额限价单挂单 (远超正常深度)
  3. 检测做市商撤单 (流动性骤降)
  4. 检测吃单速度异常 (鲸鱼在扫货)
  5. 输出信号给策略执行器

原理:
  HL 的"mempool 等价物"就是订单簿本身。
  大额限价单 = 公开的未来交易意图。
  撤单潮 = 风暴前兆。

用法:
  python orderbook_watcher.py --coin BTC --min-order 500000
  python orderbook_watcher.py --coin ETH --track-whale
"""

import argparse
import asyncio
import json
import time
import sys
from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, List, Callable, Tuple
from collections import defaultdict, deque

try:
    import websockets
except ImportError:
    print("pip install websockets")
    sys.exit(1)


# ============================================================
# 配置
# ============================================================

HL_WS_URL = "wss://api.hyperliquid.xyz/ws"

# 大额定单阈值 (USD)
WHALE_ORDER_THRESHOLD_USD = 200_000  # 20 万 USD

# 撤单潮检测: 连续 N 个深度档位被取消
CANCEL_WAVE_LEVELS = 5
CANCEL_WAVE_WINDOW_SEC = 3  # 3 秒内

# 吃单速度: N 秒内成交额超过此值视为扫货
SWEEP_THRESHOLD_USD = 500_000
SWEEP_WINDOW_SEC = 10


# ============================================================
# 数据模型
# ============================================================

@dataclass
class OrderbookLevel:
    price: float
    size: float
    usd_value: float
    is_bid: bool

@dataclass
class LargeOrderAlert:
    coin: str
    side: str          # 'bid' | 'ask'
    price: float
    size: float
    usd_value: float
    depth_pct: float    # 占该侧总深度的比例
    timestamp: float

@dataclass
class CancelWaveAlert:
    coin: str
    levels_cancelled: int
    side: str
    usd_value_removed: float
    timestamp: float

@dataclass
class SweepAlert:
    coin: str
    side: str           # 'buy' | 'sell'
    volume_usd: float
    duration_sec: float
    avg_price: float
    timestamp: float

@dataclass
class OrderbookSnapshot:
    coin: str
    time: int
    bids: list
    asks: list
    mid_price: float = 0
    total_bid_depth: float = 0  # mid ± 5% 内的总买单量
    total_ask_depth: float = 0

    def __post_init__(self):
        if self.bids and self.asks:
            self.mid_price = (self.bids[0][0] + self.asks[0][0]) / 2
            threshold = self.mid_price * 0.05
            self.total_bid_depth = sum(s for p, s in self.bids if p >= self.mid_price - threshold)
            self.total_ask_depth = sum(s for p, s in self.asks if p <= self.mid_price + threshold)


# ============================================================
# 订单簿监听器
# ============================================================

class OrderbookWatcher:
    """HL L2 大单监听器"""

    def __init__(
        self,
        coins: List[str] = None,
        min_order_usd: float = WHALE_ORDER_THRESHOLD_USD,
        on_large_order: Optional[Callable] = None,
        on_cancel_wave: Optional[Callable] = None,
        on_sweep: Optional[Callable] = None,
    ):
        self.coins = coins or ['BTC', 'ETH']
        self.min_order_usd = min_order_usd
        self.on_large_order = on_large_order
        self.on_cancel_wave = on_cancel_wave
        self.on_sweep = on_sweep

        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self._running = False

        # 当前订单簿快照
        self.snapshots: Dict[str, OrderbookSnapshot] = {}

        # 成交追踪 (用于扫货检测)
        self.trade_history: Dict[str, deque] = defaultdict(
            lambda: deque(maxlen=1000)
        )

        # 做市商深度基线 (用于检测异常撤单)
        self.baseline_depth: Dict[str, Dict[str, float]] = {}

    async def connect(self):
        """连接 HL WebSocket"""
        self.ws = await websockets.connect(
            HL_WS_URL,
            ping_interval=30,
            ping_timeout=10,
        )
        print(f'[OrderbookWatcher] Connected: {HL_WS_URL}')

        # 订阅所有交易对
        for coin in self.coins:
            # L2 订单簿
            sub = {
                'method': 'subscribe',
                'subscription': {'type': 'l2Book', 'coin': coin},
            }
            await self.ws.send(json.dumps(sub))
            print(f'  Subscribed: l2Book {coin}')

            # 逐笔成交 (用于扫货检测)
            sub = {
                'method': 'subscribe',
                'subscription': {'type': 'trades', 'coin': coin},
            }
            await self.ws.send(json.dumps(sub))
            print(f'  Subscribed: trades {coin}')

        # 等待订阅确认
        await asyncio.sleep(1)

        # 初始化基线深度
        for coin in self.coins:
            snap = self.snapshots.get(coin)
            if snap:
                self.baseline_depth[coin] = {
                    'bids': snap.total_bid_depth,
                    'asks': snap.total_ask_depth,
                }

        self._running = True
        print(f'\n[OrderbookWatcher] 开始监控 {len(self.coins)} 个币种')

    async def listen(self):
        """持续监听 WebSocket 消息"""
        if not self.ws:
            await self.connect()

        while self._running:
            try:
                message = await asyncio.wait_for(self.ws.recv(), timeout=30)
            except asyncio.TimeoutError:
                continue
            except websockets.ConnectionClosed:
                print('[OrderbookWatcher] Disconnected, reconnecting...')
                await self.connect()
                continue

            try:
                msg = json.loads(message)
            except json.JSONDecodeError:
                continue

            channel = msg.get('channel', '')
            data = msg.get('data', {})

            if channel == 'l2Book':
                await self._process_l2book(data)
            elif channel == 'trades':
                await self._process_trades(data)

    async def _process_l2book(self, data: dict):
        """处理 L2 订单簿更新"""
        coin = data.get('coin', '')
        levels = data.get('levels', [[], []])
        timestamp = data.get('time', 0)

        # 构建快照
        asks = [(float(l['px']), float(l['sz'])) for l in sorted(levels[0], key=lambda x: float(x['px']))]
        bids = [(float(l['px']), float(l['sz'])) for l in sorted(levels[1], key=lambda x: -float(x['px']))]

        snapshot = OrderbookSnapshot(coin=coin, time=timestamp, bids=bids, asks=asks)

        # 检测大额限价单 (与上次快照对比)
        prev = self.snapshots.get(coin)
        self.snapshots[coin] = snapshot

        if prev:
            await self._detect_large_orders(coin, prev, snapshot)
            await self._detect_cancel_wave(coin, prev, snapshot)

    async def _detect_large_orders(self, coin: str, prev: OrderbookSnapshot, curr: OrderbookSnapshot):
        """检测大额限价单: 比较新旧快照"""
        # 新出现的买单
        prev_bid_prices = {p for p, _ in prev.bids}
        for price, size in curr.bids:
            if price not in prev_bid_prices:
                usd_value = price * size
                if usd_value >= self.min_order_usd:

                    # 检查是否为异常大额订单
                    total_bid_depth = curr.total_bid_depth or 1
                    depth_pct = usd_value / (total_bid_depth + usd_value) * 100

                    alert = LargeOrderAlert(
                        coin=coin, side='bid',
                        price=price, size=size,
                        usd_value=usd_value,
                        depth_pct=depth_pct,
                        timestamp=time.time(),
                    )
                    print(f'\n🐋 [大额买单] {coin} ${usd_value:,.0f} @ {price:.2f} '
                          f'(占深度 {depth_pct:.1f}%)')
                    if self.on_large_order:
                        await self.on_large_order(alert)

        # 新出现的卖单
        prev_ask_prices = {p for p, _ in prev.asks}
        for price, size in curr.asks:
            if price not in prev_ask_prices:
                usd_value = price * size
                if usd_value >= self.min_order_usd:
                    total_ask_depth = curr.total_ask_depth or 1
                    depth_pct = usd_value / (total_ask_depth + usd_value) * 100

                    alert = LargeOrderAlert(
                        coin=coin, side='ask',
                        price=price, size=size,
                        usd_value=usd_value,
                        depth_pct=depth_pct,
                        timestamp=time.time(),
                    )
                    print(f'\n🐋 [大额卖单] {coin} ${usd_value:,.0f} @ {price:.2f} '
                          f'(占深度 {depth_pct:.1f}%)')
                    if self.on_large_order:
                        await self.on_large_order(alert)

    async def _detect_cancel_wave(self, coin: str, prev: OrderbookSnapshot, curr: OrderbookSnapshot):
        """检测撤单潮: 多个档位同时消失"""
        prev_bid_count = len(prev.bids)
        curr_bid_count = len(curr.bids)
        prev_ask_count = len(prev.asks)
        curr_ask_count = len(curr.asks)

        bid_cancelled = prev_bid_count - curr_bid_count
        ask_cancelled = prev_ask_count - curr_ask_count

        if bid_cancelled >= CANCEL_WAVE_LEVELS:
            removed_value = sum(
                p * s for p, s in prev.bids[:bid_cancelled]
                if p not in {pp for pp, _ in curr.bids}
            )
            alert = CancelWaveAlert(
                coin=coin, levels_cancelled=bid_cancelled,
                side='bid', usd_value_removed=removed_value,
                timestamp=time.time(),
            )
            print(f'\n⚠️  [撤单潮] {coin}: {bid_cancelled} 个买单被撤, '
                  f'移除 ${removed_value:,.0f}')
            if self.on_cancel_wave:
                await self.on_cancel_wave(alert)

        if ask_cancelled >= CANCEL_WAVE_LEVELS:
            removed_value = sum(
                p * s for p, s in prev.asks[:ask_cancelled]
                if p not in {pp for pp, _ in curr.asks}
            )
            alert = CancelWaveAlert(
                coin=coin, levels_cancelled=ask_cancelled,
                side='ask', usd_value_removed=removed_value,
                timestamp=time.time(),
            )
            print(f'\n⚠️  [撤单潮] {coin}: {ask_cancelled} 个卖单被撤, '
                  f'移除 ${removed_value:,.0f}')
            if self.on_cancel_wave:
                await self.on_cancel_wave(alert)

    async def _process_trades(self, trades: list):
        """处理逐笔成交, 检测扫货行为"""
        now = time.time()

        for trade in trades:
            self.trade_history[trade['coin']].append({
                'price': float(trade['px']),
                'size': float(trade['sz']),
                'side': trade['side'],
                'time': now,
            })

        # 对每个币种检测扫货
        for coin in self.coins:
            await self._check_sweep(coin)

    async def _check_sweep(self, coin: str):
        """检测扫货: 短时间内大额成交"""
        now = time.time()
        recent = [t for t in self.trade_history[coin]
                  if now - t['time'] <= SWEEP_WINDOW_SEC]

        if len(recent) < 3:
            return  # 至少 3 笔才算扫货

        # 分别统计买方和卖方
        buy_volume = sum(t['price'] * t['size'] for t in recent if t['side'] == 'B')
        sell_volume = sum(t['price'] * t['size'] for t in recent if t['side'] == 'A')

        if buy_volume >= SWEEP_THRESHOLD_USD:
            avg_price = sum(t['price'] * t['size'] for t in recent if t['side'] == 'B') / buy_volume
            alert = SweepAlert(
                coin=coin, side='buy',
                volume_usd=buy_volume,
                duration_sec=SWEEP_WINDOW_SEC,
                avg_price=avg_price,
                timestamp=now,
            )
            print(f'\n⚡ [扫货] {coin}: ${buy_volume:,.0f} 买入 @ ${avg_price:.2f} '
                  f'在 {SWEEP_WINDOW_SEC}秒内')
            if self.on_sweep:
                await self.on_sweep(alert)

        if sell_volume >= SWEEP_THRESHOLD_USD:
            avg_price = sum(t['price'] * t['size'] for t in recent if t['side'] == 'A') / sell_volume
            alert = SweepAlert(
                coin=coin, side='sell',
                volume_usd=sell_volume,
                duration_sec=SWEEP_WINDOW_SEC,
                avg_price=avg_price,
                timestamp=now,
            )
            print(f'\n⚡ [砸盘] {coin}: ${sell_volume:,.0f} 卖出 @ ${avg_price:.2f}')
            if self.on_sweep:
                await self.on_sweep(alert)

    def stop(self):
        self._running = False

    async def close(self):
        self.stop()
        if self.ws:
            await self.ws.close()


# ============================================================
# CLI
# ============================================================

async def main():
    parser = argparse.ArgumentParser(description='Hyperliquid L2 大单监听器')
    parser.add_argument('--coins', nargs='+', default=['BTC', 'ETH'], help='监控币种')
    parser.add_argument('--min-order', type=float, default=WHALE_ORDER_THRESHOLD_USD,
                        help='大额定单阈值 (USD)')
    args = parser.parse_args()

    async def on_large_order(alert: LargeOrderAlert):
        pass  # 对接策略执行器

    async def on_cancel_wave(alert: CancelWaveAlert):
        pass

    async def on_sweep(alert: SweepAlert):
        pass

    watcher = OrderbookWatcher(
        coins=args.coins,
        min_order_usd=args.min_order,
        on_large_order=on_large_order,
        on_cancel_wave=on_cancel_wave,
        on_sweep=on_sweep,
    )

    try:
        await watcher.connect()
        await watcher.listen()
    except KeyboardInterrupt:
        print('\n[OrderbookWatcher] 停止')
    finally:
        await watcher.close()


if __name__ == '__main__':
    asyncio.run(main())
