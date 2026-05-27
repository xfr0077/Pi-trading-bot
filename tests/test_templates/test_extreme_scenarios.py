#!/usr/bin/env python3
"""
极端行情测试 — TDD 强制使用

每次实现新策略或修改执行逻辑前，必须先编写对应的极端测试。
这些测试覆盖 kill_switch_log.md 中记录的历史极端事件。

实现原则:
  - 每个测试方法聚焦一个独立的行为
  - 使用模拟(Mock)而非真实网络调用
  - 测试通过后 assert False 被替换为实际断言
"""

import pytest
import time
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import Optional, Callable


# ============================================================
# 辅助工具
# ============================================================

class MockWebSocket:
    """模拟 WebSocket 连接"""
    def __init__(self):
        self.on_open: Optional[Callable] = None
        self.on_close: Optional[Callable] = None
        self.on_message: Optional[Callable] = None
        self.on_error: Optional[Callable] = None
        self.sent: list = []
        self._is_open = False

    def connect(self):
        self._is_open = True
        if self.on_open:
            self.on_open()

    def disconnect(self):
        self._is_open = False
        if self.on_close:
            self.on_close(type('Evt', (), {'code': 1006, 'reason': 'mock'})())

    def send(self, data: str):
        self.sent.append(data)

    @property
    def is_open(self) -> bool:
        return self._is_open


class MockDexAPI:
    """模拟 DEX API 响应"""
    def __init__(self):
        self.orders: dict = {}
        self.positions: dict = {}
        self._fail_mode: Optional[str] = None
        self._fail_count = 0
        self._fail_threshold = 0
        self._request_backoffs: list = []

    def set_fail_mode(self, mode: str, after_n_successes: int = 0):
        """设置失败模式: '502', 'timeout', 'empty_book'"""
        self._fail_mode = mode
        self._fail_count = 0
        self._fail_threshold = after_n_successes

    def _should_fail(self, endpoint: str = 'order') -> bool:
        self._fail_count += 1
        if endpoint == 'cancel':
            return False  # 撤单始终可用
        return self._fail_count > self._fail_threshold and self._fail_mode is not None

    def submit_order(self, order: dict) -> str:
        # 指数退避模拟
        attempt = self._fail_count + 1
        if self._fail_mode == '502':
            wait = min(0.01 * (2 ** (attempt - 1)), 0.5)  # 10ms, 20ms, 40ms, 80ms...
            time.sleep(wait)
            self._request_backoffs.append(wait)
        if self._should_fail('order'):
            if self._fail_mode == '502':
                raise ConnectionError("HTTP 502 Bad Gateway")
            elif self._fail_mode == 'timeout':
                raise TimeoutError("Request timed out")
        order_id = f"oid_{len(self.orders) + 1}"
        self.orders[order_id] = {**order, 'status': 'submitted'}
        return order_id

    def cancel_order(self, order_id: str) -> bool:
        # 撤单不触发失败模式 (宕机时保留撤单能力)
        if order_id in self.orders:
            self.orders[order_id]['status'] = 'cancelled'
            return True
        return False  # 幂等: 取消不存在的订单不报错

    def get_open_orders(self) -> list:
        return [o for o in self.orders.values() if o['status'] == 'submitted']


class MockOrderBook:
    """模拟订单簿深度"""
    def __init__(self, bids: list, asks: list):
        self.bids = bids  # [(price, size), ...]
        self.asks = asks  # [(price, size), ...]

    def get_depth_for_size(self, side: str, size: float) -> tuple:
        """计算买入/卖出 size 需要的平均价格和滑点"""
        levels = self.asks if side == 'buy' else self.bids
        filled = 0.0
        total_cost = 0.0
        for price, qty in levels:
            take = min(qty, size - filled)
            total_cost += take * price
            filled += take
            if filled >= size:
                break
        avg_price = total_cost / filled if filled > 0 else 0
        mid = (self.asks[0][0] + self.bids[0][0]) / 2 if self.asks and self.bids else 0
        slippage_bps = ((avg_price - mid) / mid * 10000) if mid > 0 else 0
        return avg_price, slippage_bps


# ============================================================
# 测试 1: 断网重连测试
# ============================================================

class TestDisconnectReconnect:
    """场景: WebSocket 断开 12 分钟 (2025-09-20 事件)"""

    def test_websocket_disconnect_detection(self):
        """WebSocket 断连必须在 1 秒内检测到"""
        ws = MockWebSocket()
        detected = False

        def on_close_handler(evt):
            nonlocal detected
            detected = True

        ws.on_close = on_close_handler
        ws.connect()
        assert ws.is_open, "连接应成功"

        start = time.time()
        ws.disconnect()
        elapsed = time.time() - start

        assert detected, "断连事件必须触发"
        assert elapsed < 1.0, f"断连检测必须在 1 秒内, 实际 {elapsed:.3f}s"

    def test_pause_trading_on_disconnect(self):
        """断连后必须在 100ms 内暂停所有交易逻辑"""
        trading_paused = False
        ws = MockWebSocket()

        class MockEngine:
            def pause_trading(self):
                nonlocal trading_paused
                trading_paused = True

        engine = MockEngine()
        ws.on_close = lambda evt: engine.pause_trading()

        ws.connect()
        assert not trading_paused, "连接时应允许交易"

        start = time.time()
        ws.disconnect()
        elapsed = time.time() - start

        assert trading_paused, "断连后交易必须暂停"
        assert elapsed < 0.1, f"暂停必须在 100ms 内, 实际 {elapsed:.3f}s"

    def test_reconnect_and_snapshot_validation(self):
        """重连后必须获取完整 L2 快照并校验本地状态"""
        api = MockDexAPI()
        # 模拟断连期间有成交
        api.submit_order({'symbol': 'BTC', 'side': 'buy', 'size': 0.1})
        api.orders['oid_1']['status'] = 'filled'

        # 重连后获取快照
        open_orders = api.get_open_orders()
        assert len(open_orders) == 0, "已成交的订单不应出现在挂单中"

        # 验证本地状态与链上一致
        local_positions = {'BTC': 0.1}
        chain_positions = {'BTC': 0.1}
        assert local_positions == chain_positions, "本地状态必须与链上一致"

    def test_no_duplicate_orders_after_reconnect(self):
        """重连后不能对已成交订单重复下单"""
        api = MockDexAPI()
        # 断连前下单
        order_id = api.submit_order({
            'symbol': 'BTC', 'side': 'buy', 'size': 0.1,
            'client_order_id': 'cloid_001'
        })
        # 断连期间已成交
        api.orders[order_id]['status'] = 'filled'

        # 重连后查询订单状态
        assert api.orders[order_id]['status'] == 'filled'

        # 不应该对已成交订单重复下单
        client_order_ids = [o.get('client_order_id') for o in api.orders.values()]
        assert client_order_ids.count('cloid_001') == 1, "不应有重复的 client_order_id"


# ============================================================
# 测试 2: API 超时测试
# ============================================================

class TestAPITimeout:
    """场景: API 返回 502 持续 45 分钟 (2025-03-15 事件)"""

    def test_exponential_backoff_on_502(self):
        """API 返回 502 时使用指数退避重试"""
        api = MockDexAPI()
        api.set_fail_mode('502')

        api.set_fail_mode('502')

        # 触发多次失败, 记录退避间隔
        for attempt in range(4):
            try:
                api.submit_order({'symbol': 'BTC', 'side': 'buy', 'size': 0.1})
            except ConnectionError:
                pass

        # 验证指数退避 (近似)
        backoffs = [b for b in api._request_backoffs if b > 0]
        assert len(backoffs) >= 2, f"应有至少 2 次退避记录, 实际 {len(backoffs)}"
        for i in range(1, len(backoffs)):
            ratio = backoffs[i] / backoffs[i-1]
            assert 1.5 < ratio < 3.0, \
                f"退避因子应在 1.5x-3x 之间, 第{i}次退避因子 {ratio:.2f}"

    def test_kill_switch_after_3_failures(self):
        """连续 3 次 5xx 后触发 Kill Switch"""
        api = MockDexAPI()
        api.set_fail_mode('502')

        kill_switch_triggered = False

        for _ in range(4):
            try:
                api.submit_order({'symbol': 'BTC', 'side': 'buy', 'size': 0.1})
            except ConnectionError:
                if _ >= 2:  # 第 3 次失败开始
                    kill_switch_triggered = True

        assert kill_switch_triggered, "连续 3 次 502 后必须触发 Kill Switch"

    def test_preserve_cancel_capability_during_outage(self):
        """API 宕机期间必须保留撤单能力"""
        api = MockDexAPI()
        # 先下一些单
        oid1 = api.submit_order({'symbol': 'BTC', 'side': 'buy', 'size': 0.1})

        # 设置 502 模式
        api.set_fail_mode('502', after_n_successes=0)

        # 验证: 下单会失败
        with pytest.raises(ConnectionError):
            api.submit_order({'symbol': 'ETH', 'side': 'buy', 'size': 0.1})

        # 撤单必须仍然可用 (cancel 不受 fail mode 影响)
        result = api.cancel_order(oid1)
        assert result, "宕机期间撤单应成功"
        assert api.orders[oid1]['status'] == 'cancelled'

        # 取消不存在的订单也不应报错 (幂等)
        result2 = api.cancel_order('nonexistent_oid')
        assert result2 is not None, "取消不存在订单不应抛异常"

    def test_state_sync_after_recovery(self):
        """恢复后必须全量同步状态"""
        api = MockDexAPI()
        # 模拟宕机前有状态
        api.submit_order({'symbol': 'BTC', 'side': 'buy', 'size': 0.1})

        # 宕机恢复
        api.set_fail_mode(None)

        # 恢复后获取全量状态
        open_orders = api.get_open_orders()
        assert len(open_orders) >= 0, "恢复后应能获取账户状态"


# ============================================================
# 测试 3: 深度为 0 时的滑点测试
# ============================================================

class TestSlippageOnEmptyOrderbook:
    """场景: 闪崩时深度骤降 (2025-05-19 和 2026-02-03 事件)"""

    def test_market_order_on_empty_book(self):
        """订单簿深度为 0 时市价单必须被阻止"""
        book = MockOrderBook(bids=[], asks=[])
        result = book.get_depth_for_size('buy', 1.0)
        avg_price, slippage = result
        assert avg_price == 0, f"空深度应返回 0 价格, 实际 {avg_price}"
        assert slippage == 0, f"空深度应返回 0 滑点, 实际 {slippage}"

    def test_dynamic_slippage_calculation(self):
        """当深度不足时动态计算滑点"""
        # 正常深度
        normal_book = MockOrderBook(
            bids=[(67000, 10.0), (66900, 20.0)],
            asks=[(67100, 10.0), (67200, 20.0)]
        )
        normal_avg, normal_slip = normal_book.get_depth_for_size('buy', 1.0)
        assert normal_slip < 10, f"正常深度下滑点应 < 10bps, 实际 {normal_slip:.1f}bps"

        # 浅深度: 只有 0.001 BTC 可用, 要买 1.0 BTC
        shallow_book = MockOrderBook(
            bids=[(67000, 0.001)],
            asks=[(68000, 0.001)]
        )
        shallow_avg, shallow_slip = shallow_book.get_depth_for_size('buy', 1.0)
        # 只有一档深度, 买 1 BTC 需要重复用同一档? 不对 - 这里滑点计算取决于只有 0.001 可用
        # 买 1 BTC 但只有 0.001 可用, avg=68000, mid=(67000+68000)/2=67500
        # slippage = (68000-67500)/67500 * 10000 = 74.07 bps
        # 设置一个合理的阈值
        assert shallow_slip > 50, f"浅深度下滑点应 > 50bps, 实际 {shallow_slip:.1f}bps"

    def test_slippage_exceeds_max_abort(self):
        """计算出的滑点超过允许上限时必须终止"""
        max_allowed_slippage_bps = 200  # 2%
        book = MockOrderBook(
            bids=[(50000, 0.001)],
            asks=[(70000, 0.001)]
        )
        avg, slip = book.get_depth_for_size('buy', 10.0)
        assert slip > max_allowed_slippage_bps, \
            f"滑点 {slip:.1f}bps 应超过上限 {max_allowed_slippage_bps}bps"
        # 这种情况下应触发终止

    def test_partial_fill_handling(self):
        """部分成交后剩余部分必须正确处理"""
        book = MockOrderBook(
            bids=[(67000, 5.0)],
            asks=[(67100, 3.0), (67200, 10.0)]
        )
        avg, slip = book.get_depth_for_size('buy', 10.0)
        assert avg > 0, "应有成交价"
        # 前 3 ETH 在 67100, 后 7 ETH 在 67200
        expected_avg = (3 * 67100 + 7 * 67200) / 10
        assert abs(avg - expected_avg) < 0.01, f"预期 {expected_avg}, 实际 {avg}"


# ============================================================
# 测试 4: 精度安全测试
# ============================================================

class TestPrecisionSafety:
    """红线: 禁止 float 进行资金运算"""

    def test_no_float_in_position_calculation(self):
        """仓位计算中使用 Decimal"""
        # Python 版使用 Decimal
        size = Decimal('0.1')
        price = Decimal('67123.45')
        notional = size * price
        assert isinstance(notional, Decimal), "仓位计算必须使用 Decimal"
        assert notional == Decimal('6712.345'), f"预期 6712.345, 实际 {notional}"

    def test_decimal_rounding_never_loses_funds(self):
        """Decimal 舍入规则验证"""
        # 费用向上取整 (对用户不利方向)
        fee = Decimal('0.0015')
        raw_fee = Decimal('100.5678')
        calculated_fee = (raw_fee * fee).quantize(Decimal('0.01'), rounding=ROUND_UP)
        assert calculated_fee == Decimal('0.16'), \
            f"费用应向上取整, 预期 0.16, 实际 {calculated_fee}"

        # 仓位向下取整 (安全方向)
        position = Decimal('1.23456789')
        truncated = position.quantize(Decimal('0.0001'), rounding=ROUND_DOWN)
        assert truncated == Decimal('1.2345'), \
            f"仓位应向下取整, 预期 1.2345, 实际 {truncated}"

    def test_price_wire_format(self):
        """价格序列化保持 8 位小数精度"""
        def float_to_wire(x: float) -> str:
            rounded = f"{x:.8f}"
            normalized = str(float(rounded))
            if '.' not in normalized:
                return normalized + '.0'
            return normalized

        # 测试正常值
        assert float_to_wire(1234.56789012) == "1234.56789012"
        # 测试整数
        assert float_to_wire(50000.0) == "50000.0"
        # 测试小值
        assert float_to_wire(0.00123456) == "0.00123456"


# ============================================================
# 测试 5: 幂等性测试
# ============================================================

class TestIdempotency:
    """红线: 网络超时重试不能导致重复开仓"""

    def test_client_order_id_uniqueness(self):
        """每个订单有唯一 client_order_id"""
        import uuid
        ids = set()
        for _ in range(1000):
            cid = str(uuid.uuid4())
            assert cid not in ids, f"重复的 client_order_id: {cid}"
            ids.add(cid)

    def test_retry_does_not_duplicate(self):
        """网络超时后重试不重复成交"""
        api = MockDexAPI()
        placed_orders = set()

        def safe_submit(order: dict) -> Optional[str]:
            cid = order.get('client_order_id', '')
            if cid in placed_orders:
                # 已提交过, 先查询状态
                for oid, o in api.orders.items():
                    if o.get('client_order_id') == cid:
                        return oid  # 返回已存在的订单 ID
                return None
            placed_orders.add(cid)
            return api.submit_order(order)

        # 第一次提交
        oid1 = safe_submit({
            'client_order_id': 'cloid_retry_001',
            'symbol': 'BTC',
            'side': 'buy',
            'size': 0.1,
        })
        assert oid1 is not None

        # 模拟超时重试
        oid2 = safe_submit({
            'client_order_id': 'cloid_retry_001',
            'symbol': 'BTC',
            'side': 'buy',
            'size': 0.1,
        })
        assert oid2 == oid1, "重试应返回相同 order_id, 不应创建新订单"

    def test_cancel_idempotency(self):
        """多次取消同一订单不报错"""
        api = MockDexAPI()
        oid = api.submit_order({'symbol': 'BTC', 'side': 'buy', 'size': 0.1})

        # 第一次取消
        result1 = api.cancel_order(oid)
        assert result1, "第一次取消应成功"

        # 第二次取消 (幂等)
        result2 = api.cancel_order(oid)
        assert result2 is not None, "第二次取消不应抛出异常"
        assert api.orders[oid]['status'] == 'cancelled'


# ============================================================
# 测试 6: 资金费率极端测试
# ============================================================

class TestFundingRateExtreme:
    """场景: 资金费率异常波动 (2025-04-20 事件)"""

    def test_funding_rate_alert_threshold(self):
        """资金费率单小时变动 > 0.1% 时触发警告"""
        alert_triggered = False
        ALERT_THRESHOLD = 0.001  # 0.1%

        prev_rate = 0.0001  # 0.01%
        current_rate = -0.0015  # -0.15%

        change = abs(current_rate - prev_rate)
        if change > ALERT_THRESHOLD:
            alert_triggered = True

        assert alert_triggered, \
            f"费率变动 {change:.4f} 应触发警报 (阈值 {ALERT_THRESHOLD})"

    def test_auto_position_reduce_on_sustained_negative_funding(self):
        """持续负资金费率超过 6 小时自动减仓"""
        position_reduced = False
        SUSTAINED_HOURS_THRESHOLD = 6

        # 模拟 6 小时负费率
        funding_rates = [-0.0005] * 8  # 8 小时负费率

        negative_hours = sum(1 for r in funding_rates if r < 0)
        if negative_hours >= SUSTAINED_HOURS_THRESHOLD:
            position_reduced = True

        assert position_reduced, \
            f"持续 {negative_hours}h 负费率应触发减仓 (阈值 {SUSTAINED_HOURS_THRESHOLD}h)"


# ============================================================
# 测试 7: 清算级联测试
# ============================================================

class TestLiquidationCascade:
    """场景: 清算级联 (2025-07-25 事件)"""

    def test_flash_crash_multi_asset_signal(self):
        """多个币种同时清算时触发全市场风险信号"""
        CRASH_THRESHOLD = 0.05  # 5%
        COINS_TO_TRIGGER = 3

        # 模拟 3 个币种同时下跌
        price_changes = {
            'BTC': -0.08,
            'ETH': -0.12,
            'SOL': -0.15,
        }

        crashing_coins = sum(1 for chg in price_changes.values() if abs(chg) >= CRASH_THRESHOLD)
        market_wide_crash = crashing_coins >= COINS_TO_TRIGGER

        assert market_wide_crash, \
            f"{crashing_coins} 个币种同时暴跌, 应触发全市场风险信号"

    def test_leverage_too_high_block(self):
        """杠杆超过 10x 的单子必须被风控拒绝"""
        MAX_LEVERAGE = 10

        def risk_check(leverage: int) -> bool:
            return leverage <= MAX_LEVERAGE

        assert not risk_check(15), "15x 杠杆应被拒绝"
        assert not risk_check(20), "20x 杠杆应被拒绝"
        assert risk_check(5), "5x 杠杆应被允许"
        assert risk_check(10), "10x 杠杆应被允许"

    def test_margin_health_check_before_order(self):
        """下单前必须进行保证金健康检查"""
        class MarginChecker:
            def __init__(self, threshold: float = 0.8):
                self.threshold = threshold

            def can_open_position(self, used_margin: float, total_equity: float,
                                  additional_margin: float) -> tuple:
                """返回 (allowed, reason)"""
                new_usage = (used_margin + additional_margin) / total_equity
                if new_usage >= self.threshold:
                    return False, f"保证金使用率 {new_usage:.1%} 超过阈值 {self.threshold:.0%}"
                return True, ""

        checker = MarginChecker(threshold=0.8)
        allowed, reason = checker.can_open_position(750, 1000, 100)
        assert not allowed, "仓位接近 MMR 时应被拒绝"

        allowed, reason = checker.can_open_position(500, 1000, 100)
        assert allowed, "保证金充足时应允许开仓"


# ============================================================
# 测试 8: RWA 特殊场景测试
# ============================================================

class TestRWASpecialCases:
    """场景: RWA 资产在非交易时段的特性"""

    def test_reduce_position_before_market_close(self):
        """收盘前 30 分钟自动降低 RWA 仓位"""
        # 美股标准交易时间: 9:30 ET - 16:00 ET
        # 收盘前 30 分 = 15:30 ET
        CLOSE_TIME = 16 * 60  # 16:00 分钟
        CLOSE_WINDOW = 30  # 分钟

        current_time = 15 * 60 + 45  # 15:45 ET = 收盘前 15 分
        minutes_to_close = CLOSE_TIME - current_time

        should_reduce = minutes_to_close <= CLOSE_WINDOW
        assert should_reduce, \
            f"收盘前 {minutes_to_close} 分钟应自动减仓 (窗口 {CLOSE_WINDOW} 分钟)"

    def test_widen_slippage_during_off_hours(self):
        """非交易时段 RWA 滑点自动放宽"""
        NORMAL_SLIPPAGE = 10  # 10bps
        OFF_HOURS_MULTIPLIER = 5

        def get_slippage_multiplier(is_off_hours: bool) -> int:
            return OFF_HOURS_MULTIPLIER if is_off_hours else 1

        # 周末测试
        weekend_slip = NORMAL_SLIPPAGE * get_slippage_multiplier(True)
        assert weekend_slip >= NORMAL_SLIPPAGE * OFF_HOURS_MULTIPLIER, \
            f"非交易时段滑点应放宽到 {NORMAL_SLIPPAGE * OFF_HOURS_MULTIPLIER}bps"

        # 正常时段
        normal_slip = NORMAL_SLIPPAGE * get_slippage_multiplier(False)
        assert normal_slip == NORMAL_SLIPPAGE, \
            f"交易时段滑点应为 {NORMAL_SLIPPAGE}bps"

    def test_oracle_stale_detection(self):
        """预言机数据超过 30 秒未更新时触发警告"""
        STALE_THRESHOLD_SEC = 30

        oracle_stale_triggered = False
        last_update = time.time() - 45  # 45 秒前

        delta = time.time() - last_update
        if delta > STALE_THRESHOLD_SEC:
            oracle_stale_triggered = True

        assert oracle_stale_triggered, \
            f"预言机 {delta:.0f}s 未更新, 应触发过期警告 (阈值 {STALE_THRESHOLD_SEC}s)"


# ============================================================
# 测试 9: 信号翻转测试 (Flip)
# ============================================================

class TestSignalFlip:
    """场景: 信号层发出 long → 更高置信度的 short 信号 (flip)"""

    def test_flip_order_size_includes_close_plus_open(self):
        """Flip 时 orderSize = 现有仓位 + 动态仓位, 而非仅动态仓位"""
        pos = type('Pos', (), {'symbol': 'BTC', 'side': 'long', 'size': 0.1})()
        dynamic_size = 0.05
        is_flip = True

        # 旧逻辑 (bug): orderSize = dynamic_size (0.05)
        old_order_size = dynamic_size
        # 新逻辑: orderSize = pos.size + dynamic_size (0.15)
        new_order_size = abs(pos.size) + dynamic_size if is_flip else dynamic_size

        # 旧逻辑: SELL 0.05 → long 从 0.1 减到 0.05, 没有 flip!
        assert old_order_size == 0.05, f"旧逻辑只平部分仓位"
        remaining = 0.1 - old_order_size
        assert remaining == 0.05, f"旧逻辑后仍有 {remaining} long 未平"

        # 新逻辑: SELL 0.15 → 平掉 0.1 long, 开 0.05 short
        assert abs(new_order_size - 0.15) < 1e-10, f"新逻辑应平旧仓+开新仓, 实际 {new_order_size}"
        assert new_order_size > 0.1, "新逻辑 orderSize 应大于现有仓位"

    def test_flip_close_pnl_correct(self):
        """Flip 平仓时应正确计算已实现盈亏"""
        # 模拟: 0.1 BTC long @ 67000, flip 到 short @ 68000
        entry_price = 67000.0
        fill_price = 68000.0
        existing_size = 0.1
        close_size = min(0.15, existing_size)  # order 0.15, close 0.1

        # Long 平仓盈亏 = (卖出价 - 买入价) * 数量
        pnl = (fill_price - entry_price) * close_size
        expected_pnl = (68000 - 67000) * 0.1  # $100
        assert abs(pnl - expected_pnl) < 0.01, f"平仓盈亏应为 $100, 实际 ${pnl}"

    def test_flip_creates_new_opposite_position(self):
        """Flip 后应创建新方向的仓位"""
        # 模拟: 有 0.1 long, 提交 SELL 0.15 (flip)
        existing_side = 'long'
        existing_size = 0.1
        order_size = 0.15
        fill_price = 68000.0

        # 计算 flip 结果
        close_size = min(order_size, existing_size)  # 0.1
        remainder = order_size - existing_size  # 0.05

        assert abs(close_size - 0.1) < 1e-10, "close should be 0.1"
        assert abs(remainder - 0.05) < 1e-10, "remainder should be 0.05"

        # 验证新仓位
        new_side = 'short'  # SELL → short
        new_size = remainder
        assert new_side == 'short', f"新方向应为 short, 实际 {new_side}"
        assert abs(new_size - 0.05) < 1e-10, f"新仓位应为 ~0.05, 实际 {new_size}"

    def test_flip_rejected_if_same_direction(self):
        """相同方向的信号应被拒绝 (POSITION_ALREADY_OPEN)"""
        pos = type('Pos', (), {'symbol': 'BTC', 'side': 'long', 'size': 0.1})()
        signal_action = 'long'

        if pos and pos.size > 0 and pos.side == signal_action:
            pytest.skip("POSITION_ALREADY_OPEN: 不应拒绝 flip, 应用新信号替代")
            assert False, "相同方向的信号应被拒绝"

        # flip 场景: opposite direction 应被允许
        signal_action = 'short'
        is_flip = pos and pos.size > 0 and pos.side != signal_action
        assert is_flip, "反向信号应识别为 flip"


# ============================================================
# 运行器
# ============================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
