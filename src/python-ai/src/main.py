import asyncio
import logging
import time
import aiohttp
from dotenv import load_dotenv
from src.config import AIConfig

load_dotenv()
from src.redis_reader import RedisMarketReader
from src.feature_engine import FeatureEngine
from src.model_inference import ModelInference
from src.signal_client import SignalClient, SignalError, PositionInfo

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

PING_INTERVAL = 5
PING_URL = "http://ts-engine:80/api/ping"
HALF_OPEN_INTERVAL = 30
POSITION_SYNC_INTERVAL = 60  # 每 60 秒从 TS Engine 同步一次真实持仓


class HealthMonitor:
    def __init__(self, max_consecutive_failures: int = 3, timeout_seconds: float = 30.0):
        self.consecutive_failures = 0
        self.max_consecutive_failures = max_consecutive_failures
        self.timeout_seconds = timeout_seconds
        self.last_heartbeat = time.time()
        self.is_healthy = True

    def record_success(self):
        self.consecutive_failures = 0
        self.last_heartbeat = time.time()
        self.is_healthy = True

    def record_failure(self, error_msg: str):
        self.consecutive_failures += 1
        logger.error(f"Health check failure ({self.consecutive_failures}/{self.max_consecutive_failures}): {error_msg}")
        if self.consecutive_failures >= self.max_consecutive_failures:
            self.is_healthy = False
            logger.critical(f"Health check FAILED: {self.max_consecutive_failures} consecutive failures. Circuit breaker triggered.")

    def check_timeout(self) -> bool:
        elapsed = time.time() - self.last_heartbeat
        if elapsed > self.timeout_seconds:
            logger.warning(f"Health check timeout: no heartbeat for {elapsed:.1f}s (limit: {self.timeout_seconds}s)")
            return False
        return True


async def ping_loop():
    """P0: Independent ping task - sends heartbeat to dashboard every 5s"""
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                await asyncio.wait_for(session.get(PING_URL), timeout=3)
            except Exception:
                pass
            await asyncio.sleep(PING_INTERVAL)


async def health_check_loop(health: HealthMonitor, grpc_client: SignalClient):
    """Running health monitoring + circuit breaker half-open recovery"""
    last_half_open_check = 0.0
    while True:
        await asyncio.sleep(10)
        if not health.check_timeout():
            health.record_failure("Heartbeat timeout")
        if not health.is_healthy and time.time() - last_half_open_check > HALF_OPEN_INTERVAL:
            last_half_open_check = time.time()
            try:
                ok = await grpc_client.health_check()
                if ok:
                    health.record_success()
                    logger.info("Circuit breaker RESET after recovery")
            except Exception:
                pass


async def sync_positions(client: SignalClient, current_positions: dict, config: AIConfig):
    """从 TS Engine 同步真实持仓，清除幽灵仓位"""
    try:
        synced = await client.get_all_positions()
        for sym in config.symbols:
            if sym in synced and synced[sym].size is not None and float(synced[sym].size) > 0:
                current_positions[sym] = synced[sym]
                logger.info(f"Position synced: {sym} {synced[sym].side} size={synced[sym].size}")
            else:
                # TS Engine 说没有持仓 → 清除本地记录（解决幽灵仓位问题）
                if current_positions.get(sym) is not None:
                    logger.info(f"Position ghost cleared: {sym} (TS Engine has no position)")
                current_positions[sym] = None
    except Exception as e:
        logger.warning(f"Position sync failed (will retry): {e}")


async def position_sync_loop(client: SignalClient, current_positions: dict, config: AIConfig):
    """定期同步持仓，避免 AI 本地记录与 TS Engine 不一致"""
    while True:
        await asyncio.sleep(POSITION_SYNC_INTERVAL)
        await sync_positions(client, current_positions, config)


async def main():
    config = AIConfig.from_env()
    logger.info(f"Starting AI service with config: {config}")

    reader = RedisMarketReader(config.redis_url, config.symbols)
    engine = FeatureEngine(window_size=config.feature_window, use_legacy_features=config.use_legacy_features)
    inference = ModelInference(config.model_path, config.confidence_threshold)

    health = HealthMonitor(max_consecutive_failures=3, timeout_seconds=60.0)

    ping_task = asyncio.create_task(ping_loop())
    health_task = asyncio.create_task(health_check_loop(health, None))

    price_buffer: dict[str, list] = {s: [] for s in config.symbols}
    last_action: dict[str, str | None] = {s: None for s in config.symbols}
    last_inference_time: dict[str, float] = {s: 0.0 for s in config.symbols}
    # AI 现在知道自己的持仓了
    current_positions: dict[str, PositionInfo | None] = {s: None for s in config.symbols}

    try:
        async with SignalClient(target=config.ts_engine_grpc_url) as client:
            # Update health_task with real client reference
            health_task = asyncio.create_task(health_check_loop(health, client))

            # 🔁 启动时从 TS Engine 同步真实持仓，确保本地记录准确
            logger.info("Syncing positions from TS Engine at startup...")
            await sync_positions(client, current_positions, config)

            # 🔄 定期同步持仓（后台任务）
            sync_task = asyncio.create_task(position_sync_loop(client, current_positions, config))

            async for data in reader.stream():
                # Always record success every tick (outside time gate)
                health.record_success()

                buffer = price_buffer[data.symbol]
                buffer.append(data)
                if len(buffer) > config.feature_window:
                    buffer.pop(0)

                # P1: Time-gate inference to every config.inference_interval_seconds
                now = time.time()
                if now - last_inference_time[data.symbol] < config.inference_interval_seconds:
                    continue
                last_inference_time[data.symbol] = now

                if len(buffer) < config.feature_window:
                    continue

                if not health.is_healthy:
                    logger.warning("Circuit breaker OPEN, skipping signal processing")
                    continue

                # Inference
                features = engine.compute(buffer)
                action, confidence = inference.predict(features)

                if action is None:
                    # P2: No heartbeat signal - just log
                    logger.info(f"Confidence {confidence:.1f}% below threshold")
                    continue

                # 🧠 AI 仓位感知（仅用于 close 信号过滤，因为 TS Engine 会拒绝 NO_POSITION_TO_CLOSE）
                # long/short 信号不再跳过——让 TS Engine 的 RiskEngine 做最终决策
                # 这样可以避免纸交易假仓位导致 AI 误判（见 kill_switch_log.md）
                pos = current_positions.get(data.symbol)
                if action == 'close':
                    if pos is None or (hasattr(pos, 'size') and float(pos.size) <= 0):
                        logger.info(f"Skipping close for {data.symbol}: no position to close")
                        continue

                # Signal dedup
                if action == last_action[data.symbol]:
                    continue
                last_action[data.symbol] = action

                latest = buffer[-1]
                if action == 'close':
                    stop_loss = 0
                    take_profit = 0
                elif action == 'long':
                    stop_loss = latest.lastPrice * config.stop_loss_pct
                    take_profit = latest.lastPrice * config.take_profit_pct
                else:
                    stop_loss = latest.lastPrice * config.take_profit_pct
                    take_profit = latest.lastPrice * config.stop_loss_pct
                try:
                    ack = await client.send_signal(
                        symbol=data.symbol,
                        action=action,
                        stop_loss=stop_loss,
                        take_profit=take_profit,
                        confidence=confidence,
                        position_size=config.position_size,
                        signal_price=latest.lastPrice,
                        max_slippage_bps=config.max_slippage_bps,
                    )
                    # 更新 AI 的持仓感知
                    # ⚠️ 注意：ack.position 可能来自纸交易的假仓位，我们在此处更新
                    # 但会定期被 sync_positions 纠正（每 60 秒从 TS Engine 拉真实持仓）
                    if action in ('long', 'short') and ack.accepted:
                        if ack.position is not None:
                            size = float(ack.position.size)
                            if size > 0:
                                current_positions[data.symbol] = ack.position
                                logger.info(f"Position updated: {ack.position.side} {ack.position.symbol} size={size}")
                            else:
                                logger.info(f"Ignored zero-size position from TS Engine for {data.symbol}")
                        else:
                            # 开仓成功但无返回仓位（极少情况），记录占位
                            current_positions[data.symbol] = PositionInfo(
                                symbol=data.symbol, side=action, size=config.position_size,
                                entry_price=latest.lastPrice,
                            )
                        # 记录但不额外 sync——后台 position_sync_loop 每 60 秒纠正
                    elif action == 'close' and ack.accepted:
                        # 平仓成功，清除本地记录
                        current_positions[data.symbol] = None
                    elif not ack.accepted:
                        # 🧹 信号被拒绝时也检查一下是否需要清除幽灵仓位
                        if ack.reason and 'NO_POSITION' in ack.reason.upper():
                            if current_positions.get(data.symbol) is not None:
                                logger.info(f"Ghost position cleared for {data.symbol} (TS Engine rejected with: {ack.reason})")
                                current_positions[data.symbol] = None
                    logger.info(f"Signal sent: {action} {data.symbol} (conf={confidence:.1f}%) accepted={ack.accepted} reason={ack.reason}")
                    health.record_success()
                except SignalError as e:
                    logger.error(f"Failed to send signal: {e}")
                    health.record_failure(str(e))
                except Exception as e:
                    logger.error(f"Unexpected error in signal processing: {e}")
                    health.record_failure(str(e))
    finally:
        ping_task.cancel()
        health_task.cancel()
        try:
            await ping_task
        except asyncio.CancelledError:
            pass
        try:
            await health_task
        except asyncio.CancelledError:
            pass


if __name__ == "__main__":
    asyncio.run(main())
