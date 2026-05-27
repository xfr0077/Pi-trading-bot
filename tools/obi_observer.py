#!/usr/bin/env python3
"""
OBI 信号观察器 — 只监听不下单

功能:
  1. 连接 Lighter 主网 REST API
  2. 每 2 秒拉一次 L2 订单簿
  3. 计算失衡度并显示信号
  4. 不下单, 只观察

用法:
  python tools/obi_observer.py --symbol ETH
  python tools/obi_observer.py --symbol BTC --interval 1
"""

import argparse
import json
import time
import sys
from datetime import datetime
from typing import Optional, List, Tuple

# 添加策略路径
sys.path.insert(0, 'src/python-ai/src')
from strategies.orderbook_imbalance import calc_imbalance, calc_weighted_imbalance


# Lighter 主网 API
LIGHTER_API = "https://mainnet.zklighter.elliot.ai"
SYMBOL_TO_MARKET_ID = {
    'BTC': 1, 'ETH': 0, 'SOL': 2,
    'ARB': 3, 'OP': 4, 'DOGE': 5,
    'SUI': 26, 'HYPE': 28,
}

# 最近 n 次失衡度记录 (用于计算趋势)
IMBALANCE_HISTORY = []


def fetch_orderbook(market_id: int) -> Optional[Tuple[List, List, float]]:
    """从 Lighter API 获取订单簿"""
    try:
        import requests
        r = requests.get(
            f"{LIGHTER_API}/v1/orderbook?market_id={market_id}&depth=50",
            timeout=5,
        )
        if r.status_code != 200:
            return None

        data = r.json()
        asks_raw = data.get('asks', [])
        bids_raw = data.get('bids', [])

        # 格式: [{price, size, ...}, ...] → [(price, size), ...]
        asks = [(float(o['price']), float(o['size'])) for o in asks_raw if 'price' in o]
        bids = [(float(o['price']), float(o['size'])) for o in bids_raw if 'price' in o]

        # 排序
        asks.sort(key=lambda x: x[0])   # 升序
        bids.sort(key=lambda x: -x[0])  # 降序

        if not bids or not asks:
            return None

        mid = (bids[0][0] + asks[0][0]) / 2
        return bids, asks, mid

    except Exception as e:
        return None


def print_orderbook(bids: List, asks: List, mid: float, n: int = 5):
    """打印订单簿 (卖盘倒序, 买盘正序)"""
    print(f"  {'卖盘':>30s}  │  {'买盘':<30s}")
    print(f"  {'─'*30}──┼──{'─'*30}")

    # 卖盘 (从高价到低价, 倒序)
    for i in range(min(n, len(asks))):
        idx = min(n, len(asks)) - 1 - i
        if idx < len(asks):
            p, s = asks[idx]
            print(f"  {p:>10.2f}  {s:>8.4f}        │")

    # 中间价
    spread = (asks[0][0] - bids[0][0]) / mid * 10000 if mid > 0 else 0
    print(f"  {'─'*22}{'─'*8}──┼──{'─'*8}{'─'*22}")
    print(f"  {'':>22s}  ${mid:<8.2f} 价差 {spread:.1f} bps")
    print(f"  {'─'*8}{'─'*22}──┼──{'─'*22}{'─'*8}")

    # 买盘
    for i in range(min(n, len(bids))):
        p, s = bids[i]
        print(f"  {'':>30s} │  {p:>10.2f}  {s:>8.4f}")


def main():
    parser = argparse.ArgumentParser(description='OBI 信号观察器')
    parser.add_argument('--symbol', '-s', default='ETH', help='币种')
    parser.add_argument('--interval', '-i', type=float, default=2.0, help='采样间隔(秒)')
    parser.add_argument('--threshold', '-t', type=float, default=0.30, help='失衡度阈值')
    parser.add_argument('--depth', '-d', type=int, default=10, help='深度档位数')
    args = parser.parse_args()

    market_id = SYMBOL_TO_MARKET_ID.get(args.symbol.upper())
    if market_id is None:
        print(f"未知币种: {args.symbol}, 可用: {list(SYMBOL_TO_MARKET_ID.keys())}")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f" OBI 信号观察器")
    print(f" 币种: {args.symbol.upper()} (market_id={market_id})")
    print(f" 间隔: {args.interval}s | 阈值: ±{args.threshold:.2f}")
    print(f" 模式: 仅观察, 不下单")
    print(f"{'='*60}\n")

    cycles = 0
    signals = 0

    while True:
        try:
            result = fetch_orderbook(market_id)
            if result is None:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] 获取订单簿失败, 重试中...")
                time.sleep(args.interval)
                continue

            bids, asks, mid = result
            cycles += 1

            # 计算失衡度
            imba = calc_imbalance(bids, asks, args.depth)
            wi = calc_weighted_imbalance(bids, asks, mid)

            # 记录历史
            IMBALANCE_HISTORY.append(imba)
            if len(IMBALANCE_HISTORY) > 20:
                IMBALANCE_HISTORY.pop(0)

            # 清屏
            print('\033[2J\033[H', end='')

            # 标题
            print(f"OBI 观察器 | {args.symbol.upper()} | "
                  f"${mid:,.2f} | "
                  f"采样 #{cycles}", end='')
            if signals > 0:
                print(f" | 信号: {signals} 次", end='')
            print()

            # 订单簿
            print_orderbook(bids, asks, mid, n=5)

            # 失衡度
            print(f"\n  📊 失衡度 (imbalance): {imba:>+.4f}  (阈值: ±{args.threshold})")
            print(f"  📊 加权失衡度 (weighted): {wi:>+.4f}")

            # 信号判断
            if imba > args.threshold:
                signals += 1
                confidence = min(100, int(50 + imba * 100))
                print(f"\n  🟢 做多信号!  失衡度={imba:.2f} > {args.threshold}  置信度={confidence}%")
            elif imba < -args.threshold:
                signals += 1
                confidence = min(100, int(50 + abs(imba) * 100))
                print(f"\n  🔴 做空信号!  失衡度={imba:.2f} < -{args.threshold}  置信度={confidence}%")
            else:
                print(f"\n  ⚪ 无信号 (失衡度在阈值范围内)")

            # 失衡度趋势
            if len(IMBALANCE_HISTORY) >= 5:
                trend = sum(IMBALANCE_HISTORY[-5:]) / 5
                if trend > 0.1:
                    print(f"  📈 近期趋势: 偏买 (5次均值 {trend:+.3f})")
                elif trend < -0.1:
                    print(f"  📉 近期趋势: 偏卖 (5次均值 {trend:+.3f})")
                else:
                    print(f"  ➡️  近期趋势: 平衡 (5次均值 {trend:+.3f})")

            # 深度信息
            bid_vol = sum(s for _, s in bids[:args.depth])
            ask_vol = sum(s for _, s in asks[:args.depth])
            ratio = bid_vol / ask_vol if ask_vol > 0 else float('inf')
            print(f"\n  买单总量(前{args.depth}档): {bid_vol:.4f}")
            print(f"  卖单总量(前{args.depth}档): {ask_vol:.4f}")
            print(f"  买/卖比: {ratio:.2f}x")

            time.sleep(args.interval)

        except KeyboardInterrupt:
            print(f"\n\n观察结束")
            print(f"总采样: {cycles} 次, 信号: {signals} 次")
            sys.exit(0)
        except Exception as e:
            print(f"\n错误: {e}, 重试中...")
            time.sleep(args.interval * 2)


if __name__ == '__main__':
    main()
