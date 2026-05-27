#!/usr/bin/env python3
"""
OBI 信号观察器 (Lighter SDK 认证版)

用法:
  python tools/obi_observer_live.py --symbol ETH
  python tools/obi_observer_live.py --symbol BTC --interval 3
"""

import argparse
import asyncio
import sys
import os
from datetime import datetime

# 从 .env 或环境变量读取凭证
LIGHTER_API_KEY_INDEX = int(os.environ.get('LIGHTER_API_KEY_INDEX', '7'))
LIGHTER_API_PRIVATE_KEY = os.environ.get('LIGHTER_API_PRIVATE_KEY', '717501be92f2c0f5ddf2f5b3a9d8962c1170119822aebc0d8f25b798d61ab068b7d9682eb30e885d')
LIGHTER_ACCOUNT_INDEX = int(os.environ.get('LIGHTER_ACCOUNT_INDEX', '725539'))
LIGHTER_BASE_URL = os.environ.get('LIGHTER_BASE_URL', 'https://mainnet.zklighter.elliot.ai')
WALLET_ADDRESS = os.environ.get('WALLET_ADDRESS', '0xF380e481B121E0d5fC0D06d7370f6CFC81A195F5')

# 币种 → market_id 映射
SYMBOL_TO_MARKET = {
    'ETH': 0, 'BTC': 1, 'SOL': 2, 'ARB': 3, 'OP': 4,
    'DOGE': 5, 'NEAR': 6, 'LINK': 7, 'MATIC': 8, 'AVAX': 9,
    'SUI': 26, 'HYPE': 28, 'XAU': 87,
}


def calc_imbalance(bids, asks, depth=10):
    bids = bids[:depth]
    asks = asks[:depth]
    bv = sum(s for _, s in bids)
    av = sum(s for _, s in asks)
    t = bv + av
    return (bv - av) / t if t > 0 else 0


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--symbol', '-s', default='ETH')
    parser.add_argument('--interval', '-i', type=float, default=3.0)
    parser.add_argument('--threshold', '-t', type=float, default=0.30)
    args = parser.parse_args()

    market_id = SYMBOL_TO_MARKET.get(args.symbol.upper())
    if market_id is None:
        print(f"未知币种: {args.symbol}")
        return

    print(f"\n{'='*60}")
    print(f" OBI 观察器 (Lighter 主网)")
    print(f" 账户: {WALLET_ADDRESS[:10]}...")
    print(f" API Key: index={LIGHTER_API_KEY_INDEX}")
    print(f" 币种: {args.symbol.upper()} (market_id={market_id})")
    print(f" 阈值: ±{args.threshold}")
    print(f"{'='*60}\n")

    try:
        from lighter import SignerClient, ApiClient, Configuration, OrderApi
    except ImportError:
        print("❌ 需要 lighter-sdk: pip install lighter-sdk")
        return

    # 初始化签名器
    signer = SignerClient(
        url=LIGHTER_BASE_URL,
        account_index=LIGHTER_ACCOUNT_INDEX,
        api_private_keys={LIGHTER_API_KEY_INDEX: LIGHTER_API_PRIVATE_KEY},
    )
    err = signer.check_client()
    if err:
        print(f"❌ SignerClient 初始化失败: {err}")
        return

    # 创建 auth token
    auth, auth_err = signer.create_auth_token_with_expiry(600)
    if auth_err:
        print(f"❌ Auth 失败: {auth_err}")
        return
    auth_token = str(auth)
    print(f"✅ 认证成功 (token 有效 10 分钟)\n")

    # API 客户端
    config = Configuration(host=LIGHTER_BASE_URL)
    api = ApiClient(config)
    order_api = OrderApi(api)
    headers = {"Authorization": auth_token}

    cycles = 0
    signals = 0

    while True:
        try:
            # 获取订单簿
            r = await order_api.order_books(_headers=headers)
            books = r.to_dict().get('order_books', [])

            # 找对应的 market
            book = None
            for b in books:
                if b.get('market_id') == market_id or b.get('market_index') == market_id:
                    book = b
                    break

            if not book:
                print(f"未找到 market_id={market_id} 的订单簿")
                await asyncio.sleep(args.interval)
                continue

            bids_raw = book.get('bids', [])
            asks_raw = book.get('asks', [])

            bids = [(float(o['price']), float(o['size'])) for o in bids_raw]
            asks = [(float(o['price']), float(o['size'])) for o in asks_raw]

            if not bids or not asks:
                await asyncio.sleep(args.interval)
                continue

            mid = (bids[0][0] + asks[0][0]) / 2
            spread = (asks[0][0] - bids[0][0]) / mid * 10000 if mid > 0 else 0

            # 计算失衡度
            imba = calc_imbalance(bids, asks, depth=10)

            # 清屏
            print('\033[2J\033[H', end='')
            cycles += 1

            print(f"OBI 观察器 | {args.symbol.upper()} | "
                  f"${mid:,.2f} | 价差 {spread:.1f} bps | 采样 #{cycles}", end='')
            if signals:
                print(f" | 信号 {signals} 次", end='')
            print()

            # 订单簿 (前 5 档)
            print(f"\n  {'卖盘':>25s}  │  {'买盘'}")
            print(f"  {'─'*25}──┼──{'─'*25}")
            for i in range(4, -1, -1):
                if i < len(asks):
                    p, s = asks[i]
                    print(f"  {p:>10.2f}  {s:>8.4f}        │")
            print(f"  {'─'*18}{'─'*7}──┼──{'─'*7}{'─'*18}")
            print(f"  {'':>17s}  ${mid:<8.2f}")
            print(f"  {'─'*7}{'─'*18}──┼──{'─'*18}{'─'*7}")
            for i in range(min(5, len(bids))):
                p, s = bids[i]
                print(f"  {'':>25s} │  {p:>10.2f}  {s:>8.4f}")

            # 失衡度
            bv = sum(s for _, s in bids[:10])
            av = sum(s for _, s in asks[:10])
            print(f"\n  📊 失衡度: {imba:>+.4f}  买量={bv:.2f}  卖量={av:.2f}  买/卖={bv/av:.2f}x")

            # 信号
            if imba > args.threshold:
                signals += 1
                conf = min(100, int(50 + imba * 100))
                print(f"\n  🟢🟢🟢 做多信号!  失衡度 {imba:.2f} | 置信度 {conf}%")
            elif imba < -args.threshold:
                signals += 1
                conf = min(100, int(50 + abs(imba) * 100))
                print(f"\n  🔴🔴🔴 做空信号!  失衡度 {imba:.2f} | 置信度 {conf}%")
            else:
                print(f"\n  ⚪ 无信号 (|{imba:.2f}| < {args.threshold})")

            await asyncio.sleep(args.interval)

        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"\n错误: {e}")
            await asyncio.sleep(args.interval * 2)

    await api.close()


if __name__ == '__main__':
    asyncio.run(main())
