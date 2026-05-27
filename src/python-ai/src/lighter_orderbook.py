"""
Lighter 订单簿数据供应器 — 供 OBI 策略使用

用法:
  provider = LighterOrderbookProvider()
  await provider.connect()
  
  data = await provider.get_market_data('ETH')
  # → {'orderbook_bids': [...], 'orderbook_asks': [...], 'mid_price': ..., ...}
"""

import asyncio
import os
from typing import Optional, Dict, List, Tuple, Any
from collections import deque

# Lighter 凭证
API_KEY_INDEX = int(os.environ.get('LIGHTER_API_KEY_INDEX', '7'))
API_PRIVATE_KEY = os.environ.get('LIGHTER_API_PRIVATE_KEY',
    '717501be92f2c0f5ddf2f5b3a9d8962c1170119822aebc0d8f25b798d61ab068b7d9682eb30e885d')
ACCOUNT_INDEX = int(os.environ.get('LIGHTER_ACCOUNT_INDEX', '725539'))
BASE_URL = os.environ.get('LIGHTER_BASE_URL', 'https://mainnet.zklighter.elliot.ai')

# 币种 → market_id
SYMBOL_TO_MARKET = {
    'ETH': 0, 'BTC': 1, 'SOL': 2, 'ARB': 3, 'OP': 4,
    'DOGE': 5, 'NEAR': 6, 'LINK': 7, 'AVAX': 9,
    'SUI': 26, 'HYPE': 28,
}


class LighterOrderbookProvider:
    """Lighter 订单簿数据供应器"""

    def __init__(self):
        self._api = None
        self._order_api = None
        self._auth_token: Optional[str] = None
        self._connected = False
        self._cache: Dict[str, Any] = {}
        self._imba_history: Dict[str, deque] = {}  # 用于平滑

    async def connect(self):
        """初始化 SDK 连接"""
        from lighter import SignerClient, ApiClient, Configuration, OrderApi

        signer = SignerClient(
            url=BASE_URL, account_index=ACCOUNT_INDEX,
            api_private_keys={API_KEY_INDEX: API_PRIVATE_KEY},
        )
        err = signer.check_client()
        if err:
            raise ConnectionError(f"Signer init failed: {err}")

        # 每 8 分钟刷新一次 token (token 有效期 10 分钟)
        auth, auth_err = signer.create_auth_token_with_expiry(600)
        if auth_err:
            raise ConnectionError(f"Auth failed: {auth_err}")

        self._auth_token = str(auth)
        config = Configuration(host=BASE_URL)
        self._api = ApiClient(config)
        from lighter import OrderApi
        self._order_api = OrderApi(self._api)
        self._connected = True

        # 后台刷新 token
        asyncio.create_task(self._refresh_token_loop(signer))

    async def _refresh_token_loop(self, signer):
        """每 8 分钟刷新一次 auth token"""
        while self._connected:
            await asyncio.sleep(480)  # 8 分钟
            try:
                auth, err = signer.create_auth_token_with_expiry(600)
                if not err:
                    self._auth_token = str(auth)
            except:
                pass

    async def get_market_data(self, symbol: str) -> Optional[Dict]:
        """获取单个币种的订单簿数据

        Returns:
            dict with keys: orderbook_bids, orderbook_asks, mid_price,
                           spread_bps, bid_volume, ask_volume, imbalance
            或 None (出错)
        """
        if not self._connected or not self._order_api:
            return None

        market_id = SYMBOL_TO_MARKET.get(symbol.upper())
        if market_id is None:
            return None

        try:
            r = await self._order_api.order_book_orders(
                market_id=market_id, limit=20,
                _headers={'Authorization': self._auth_token},
            )
            d = r.to_dict()

            def parse(orders):
                return [(float(o.get('price', 0)),
                        float(o.get('remaining_base_amount',
                                   o.get('initial_base_amount', 0))))
                       for o in orders]

            bids = parse(d.get('bids', []))
            asks = parse(d.get('asks', []))
            bids.sort(key=lambda x: -x[0])
            asks.sort(key=lambda x: x[0])

            if not bids or not asks:
                return None

            mid = (bids[0][0] + asks[0][0]) / 2
            spread = (asks[0][0] - bids[0][0]) / mid * 10000 if mid > 0 else 0
            bv = sum(s for _, s in bids[:10])
            av = sum(s for _, s in asks[:10])
            imba = (bv - av) / (bv + av) if (bv + av) > 0 else 0

            # 平滑失衡度
            hist = self._imba_history.setdefault(symbol, deque(maxlen=5))
            hist.append(imba)
            smooth_imba = sum(hist) / len(hist)

            data = {
                'orderbook_bids': bids,
                'orderbook_asks': asks,
                'mid_price': mid,
                'spread_bps': spread,
                'bid_volume_10': bv,
                'ask_volume_10': av,
                'imbalance': imba,
                'smoothed_imbalance': smooth_imba,
            }
            self._cache[symbol] = data
            return data

        except Exception as e:
            return None

    async def get_all_markets(self, symbols: List[str]) -> Dict[str, Dict]:
        """获取多个币种的数据"""
        results = {}
        for sym in symbols:
            data = await self.get_market_data(sym)
            if data:
                results[sym] = data
        return results

    async def close(self):
        self._connected = False
        if self._api:
            await self._api.close()

    @property
    def is_connected(self) -> bool:
        return self._connected
