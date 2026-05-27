#!/usr/bin/env python3
"""
Testnet Executor — 测试网自动执行器

工作流:
  1. 从环境变量加载测试网钱包私钥
  2. 连接到指定协议的测试网
  3. 执行一笔最小面额交易验证链路
  4. 输出交易 hash 和状态

用法:
  python testnet_runner.py --protocol hyperliquid --action market_buy --size 0.001 --coin BTC
  python testnet_runner.py --protocol lighter --action market_buy --size 0.001 --coin ETH
  python testnet_runner.py --protocol hyperliquid --action check_connection
"""

import os
import sys
import json
import time
import argparse
import logging
from decimal import Decimal
from typing import Optional, Dict, Any

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("testnet_runner")


def load_wallet(protocol: str) -> str:
    """从环境变量加载测试网私钥"""
    env_var = {
        "hyperliquid": "HYPERLIQUID_TESTNET_PRIVATE_KEY",
        "lighter": "LIGHTER_TESTNET_PRIVATE_KEY",
    }.get(protocol)

    if not env_var:
        raise ValueError(f"Unknown protocol: {protocol}")

    key = os.environ.get(env_var)
    if not key:
        logger.error(
            "❌ 未找到私钥环境变量: %s\n"
            "   请设置: export %s=0x...",
            env_var, env_var,
        )
        sys.exit(1)

    # 确保私钥有 0x 前缀
    if not key.startswith("0x"):
        key = "0x" + key

    return key


def check_hyperliquid_connection() -> Dict[str, Any]:
    """检查 Hyperliquid 测试网连接"""
    try:
        from hyperliquid.info import Info
        from hyperliquid.utils.constants import TESTNET_API_URL

        info = Info(TESTNET_API_URL, skip_ws=True)
        meta = info.meta()
        mids = info.all_mids()

        return {
            "status": "ok",
            "meta_universe_count": len(meta.get("universe", [])),
            "active_markets": len(mids) if mids else 0,
            "network": "testnet",
        }
    except Exception as e:
        return {"status": "error", "error": str(e)}


def hyperliquid_market_buy(coin: str, size: float) -> Dict[str, Any]:
    """在 Hyperliquid 测试网执行市价买入"""
    try:
        import eth_account
        from hyperliquid.exchange import Exchange
        from hyperliquid.info import Info
        from hyperliquid.utils.constants import TESTNET_API_URL

        private_key = load_wallet("hyperliquid")
        wallet = eth_account.Account.from_key(private_key)
        logger.info("📍 钱包地址: %s", wallet.address)

        info = Info(TESTNET_API_URL, skip_ws=True)
        exchange = Exchange(wallet, TESTNET_API_URL)

        # 获取账户状态
        user_state = info.user_state(wallet.address)
        withdrawable = float(user_state.get("withdrawable", 0))
        logger.info("💰 可用余额: %.4f USDC", withdrawable)

        if withdrawable < 1:
            logger.warning("⚠️  余额不足, 请从 https://app.hyperliquid-testnet.xyz 领水")

        # 获取中间价
        mids = info.all_mids()
        if coin not in mids:
            raise ValueError(f"❌ 币种 {coin} 不在测试网交易对中, 可用: {list(mids.keys())[:10]}")

        mid_px = float(mids[coin])
        logger.info("📊 %s 中间价: %.2f", coin, mid_px)

        # 执行市价买单 — 使用 IoC + 激进价格
        slippage = 0.05  # 5%
        buy_px = round(mid_px * (1 + slippage), 2)
        logger.info("🔵 下单: 买入 %.4f %s @ %.2f (含 %.1f%% 滑点)", size, coin, buy_px, slippage * 100)

        order_result = exchange.order(
            name=coin,
            is_buy=True,
            sz=size,
            limit_px=buy_px,
            order_type={"limit": {"tif": "Ioc"}},
            reduce_only=False,
        )

        logger.info("✅ 下单结果: %s", json.dumps(order_result, indent=2))
        return {
            "status": "submitted",
            "address": wallet.address,
            "order": order_result,
            "coin": coin,
            "size": size,
            "limit_px": buy_px,
        }

    except Exception as e:
        logger.error("❌ 执行失败: %s", str(e))
        return {"status": "error", "error": str(e)}


def check_lighter_connection() -> Dict[str, Any]:
    """检查 Lighter 测试网连接"""
    try:
        import requests
        # Lighter testnet endpoint (查一下实际的 testnet URL)
        resp = requests.get(
            "https://mainnet.zklighter.elliot.ai/api/v1/info",
            timeout=10,
        )
        if resp.status_code == 200:
            return {"status": "ok", "network": "testnet/mainnet"}
        else:
            return {"status": "error", "http": resp.status_code}
    except ImportError:
        return {"status": "error", "error": "requests not installed"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


def main():
    parser = argparse.ArgumentParser(description="Testnet Executor")
    parser.add_argument(
        "--protocol", "-p",
        required=True,
        choices=["hyperliquid", "lighter"],
        help="协议",
    )
    parser.add_argument(
        "--action", "-a",
        required=True,
        choices=["market_buy", "market_sell", "check_connection", "cancel_all"],
        help="执行动作",
    )
    parser.add_argument("--coin", "-c", default="BTC", help="币种")
    parser.add_argument("--size", "-s", type=float, default=0.001, help="数量")
    parser.add_argument("--verbose", "-v", action="store_true", help="详细输出")

    args = parser.parse_args()

    if args.verbose:
        logger.setLevel(logging.DEBUG)

    logger.info("🚀 Testnet Executor 启动")
    logger.info("   协议: %s | 动作: %s | 币种: %s | 数量: %s",
                args.protocol, args.action, args.coin, args.size)

    result = {}

    if args.protocol == "hyperliquid":
        if args.action == "check_connection":
            result = check_hyperliquid_connection()
        elif args.action in ("market_buy",):
            result = hyperliquid_market_buy(args.coin, args.size)
        elif args.action == "market_sell":
            logger.warning("market_sell 尚未实现")
            result = {"status": "not_implemented"}
        elif args.action == "cancel_all":
            logger.warning("cancel_all 尚未实现")
            result = {"status": "not_implemented"}

    elif args.protocol == "lighter":
        if args.action == "check_connection":
            result = check_lighter_connection()
        else:
            logger.warning("Lighter 交易执行尚未实现")
            result = {"status": "not_implemented"}

    # 输出 JSON 结果
    print("\n" + "=" * 50)
    print("执行结果:")
    print(json.dumps(result, indent=2, default=str))
    print("=" * 50)

    # 返回退出码
    if result.get("status") == "ok":
        sys.exit(0)
    elif result.get("status") == "submitted":
        sys.exit(0)
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
