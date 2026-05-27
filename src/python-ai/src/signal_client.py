"""
信号客户端 — gRPC 通信层

🔴 价格字段全部使用 string 传递, 禁止 float
   参见 proto/signal.proto 的字段类型定义
"""

import sys, os
import uuid
import time
import grpc
from decimal import Decimal
from typing import Optional
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from proto import signal_pb2
from proto import signal_pb2_grpc


@dataclass
class PositionInfo:
    symbol: str = ""
    side: str = ""       # "long", "short", ""
    size: str = "0"      # string 避免浮点精度损失
    entry_price: str = "0"
    unrealized_pnl: str = "0"
    realized_pnl: str = "0"


@dataclass
class SignalAck:
    accepted: bool
    reason: str
    position: Optional[PositionInfo] = None


class SignalError(Exception):
    pass


class SignalClient:
    _DEFAULT_CHANNEL_OPTIONS = [
        ("grpc.keepalive_timeout_ms", 10000),
        ("grpc.keepalive_time_ms", 30000),
        ("grpc.keepalive_permit_without_calls", 1),
        ("grpc.http2.max_pings_without_data", 0),
    ]

    _RPC_TIMEOUT = 15.0

    def __init__(
        self,
        stub: Optional[signal_pb2_grpc.SignalServiceStub] = None,
        target: str = "localhost:50051",
        channel_options: Optional[list] = None,
        use_tls: bool = False,
        tls_ca_path: Optional[str] = None,
    ):
        self._owns_channel = stub is None
        if stub:
            self.stub = stub
            self.channel = None
        else:
            options = channel_options if channel_options is not None else self._DEFAULT_CHANNEL_OPTIONS
            if use_tls:
                ca_cert = None
                if tls_ca_path:
                    with open(tls_ca_path, 'rb') as f:
                        ca_cert = f.read()
                credentials = grpc.ssl_channel_credentials(root_certificates=ca_cert)
                self.channel = grpc.aio.secure_channel(target, credentials, options=options)
            else:
                self.channel = grpc.aio.insecure_channel(target, options=options)
            self.stub = signal_pb2_grpc.SignalServiceStub(self.channel)

    def _validate_signal(
        self,
        symbol: str,
        action: str,
        stop_loss: str,
        take_profit: str,
        confidence: float,
        position_size: str,
        signal_price: str,
    ) -> None:
        """验证信号参数 — 价格用 string, 内部用 Decimal 校验"""
        if not symbol:
            raise ValueError("symbol must not be empty")
        if action not in ("long", "short", "close"):
            raise ValueError(f"action must be 'long', 'short', or 'close', got '{action}'")
        if not (0.0 <= confidence <= 100.0):
            raise ValueError(f"confidence must be between 0 and 100, got {confidence}")

        # string 价格字段转 Decimal 校验
        try:
            sl = Decimal(stop_loss)
            tp = Decimal(take_profit)
            ps = Decimal(position_size)
            sp = Decimal(signal_price)
        except Exception as e:
            raise ValueError(f"Invalid decimal price: {e}")

        if ps <= 0:
            raise ValueError(f"position_size must be positive, got {position_size}")
        if sl < 0:
            raise ValueError(f"stop_loss must be non-negative, got {stop_loss}")
        if tp < 0:
            raise ValueError(f"take_profit must be non-negative, got {take_profit}")
        if sp <= 0:
            raise ValueError(f"signal_price must be positive, got {signal_price}")

    async def send_signal(
        self,
        symbol: str,
        action: str,
        stop_loss: str,          # ⬅ 改为 string
        take_profit: str,        # ⬅ 改为 string
        confidence: float,
        position_size: str,      # ⬅ 改为 string
        signal_price: str,       # ⬅ 改为 string
        max_slippage_bps: int = 10,
        order_ttl_ms: int = 300000,
        order_type: str = "market",
    ) -> SignalAck:
        """发送交易信号 — 价格字段全用 string"""
        self._validate_signal(symbol, action, stop_loss, take_profit, confidence, position_size, signal_price)

        request = signal_pb2.TradingSignal(
            signal_id=str(uuid.uuid4()),
            symbol=symbol,
            action=action,
            stop_loss=stop_loss,            # string
            take_profit=take_profit,        # string
            confidence=confidence,
            position_size=position_size,    # string
            timestamp=int(time.time() * 1000),
            signal_price=signal_price,      # string
            max_slippage_bps=max_slippage_bps,
            order_ttl_ms=order_ttl_ms,
            order_type=order_type,
        )

        try:
            response = await self.stub.SendSignal(request, timeout=self._RPC_TIMEOUT)
            pos_info = None
            if response.HasField('position'):
                p = response.position
                pos_info = PositionInfo(
                    symbol=p.symbol, side=p.side,
                    size=p.size,                  # string
                    entry_price=p.entry_price,     # string
                    unrealized_pnl=p.unrealized_pnl,
                    realized_pnl=p.realized_pnl,
                )
            return SignalAck(accepted=response.accepted, reason=response.reason, position=pos_info)
        except grpc.RpcError as e:
            status_code = e.code()
            details = e.details() if hasattr(e, "details") else str(e)
            if status_code == grpc.StatusCode.UNAVAILABLE:
                raise SignalError(f"Signal service unavailable: {details}") from e
            elif status_code == grpc.StatusCode.DEADLINE_EXCEEDED:
                raise SignalError(f"Signal service timeout: {details}") from e
            elif status_code == grpc.StatusCode.INVALID_ARGUMENT:
                raise SignalError(f"Invalid signal argument: {details}") from e
            else:
                raise SignalError(f"gRPC error ({status_code}): {details}") from e

    async def health_check(self) -> bool:
        try:
            response = await self.stub.HealthCheck(signal_pb2.HealthRequest(), timeout=self._RPC_TIMEOUT)
            return response.healthy
        except grpc.RpcError:
            return False
        except Exception:
            return False

    async def get_all_positions(self) -> dict[str, PositionInfo]:
        """获取所有持仓, 用于重启后同步本地状态"""
        try:
            response = await self.stub.GetAllPositions(
                signal_pb2.GetPositionsRequest(symbol=""),
                timeout=10.0,
            )
            positions = {}
            for p in response.positions:
                pos = PositionInfo(
                    symbol=p.symbol,
                    side=p.side,
                    size=p.size,
                    entry_price=p.entry_price,
                    unrealized_pnl=p.unrealized_pnl,
                    realized_pnl=p.realized_pnl,
                )
                if p.side and float(p.size) > 0:
                    positions[p.symbol] = pos
            return positions
        except grpc.RpcError:
            return {}
        except Exception:
            return {}

    async def close(self) -> None:
        if self._owns_channel and self.channel is not None:
            await self.channel.close()
            self.channel = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()
        return False
