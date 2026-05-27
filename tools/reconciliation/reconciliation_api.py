#!/usr/bin/env python3
"""
对账工具 — 链上持仓 vs 本地数据库持仓一致性检查

工作流:
  1. 从 Hyperliquid/Lighter API 获取链上实时持仓
  2. 从本地 SQLite 数据库读取记录的持仓
  3. 对比两者差异并输出报告
  4. 可通过 API 调用 (FastAPI) 或 CLI 执行

用法:
  # CLI 模式
  python reconciliation_api.py --cli --address 0x...

  # API 模式 (默认)
  python reconciliation_api.py
  curl http://localhost:8920/reconcile?address=0x...
"""

import os
import sys
import json
import time
import sqlite3
import argparse
import logging
from datetime import datetime
from typing import List, Dict, Optional, Any
from dataclasses import dataclass, field, asdict
from decimal import Decimal
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("reconciliation")

# ============================================================
# 数据模型
# ============================================================

@dataclass
class Position:
    protocol: str           # hyperliquid / lighter
    coin: str               # BTC, ETH, ...
    size: Decimal           # 正数=多头, 负数=空头
    entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl: Decimal
    leverage: int
    margin_mode: str        # cross / isolated
    timestamp: int          # 快照时间戳 ms
    raw: Dict[str, Any] = field(default_factory=dict)

@dataclass
class ReconciliationReport:
    address: str
    protocol: str
    on_chain_positions: List[Position]
    local_positions: List[Position]
    mismatches: List[Dict[str, Any]] = field(default_factory=list)
    missing_on_chain: List[Position] = field(default_factory=list)
    missing_locally: List[Position] = field(default_factory=list)
    balance_mismatch: bool = False
    on_chain_balance: Decimal = Decimal("0")
    local_balance: Decimal = Decimal("0")
    timestamp: int = field(default_factory=lambda: int(time.time() * 1000))
    passed: bool = False

# ============================================================
# 本地数据库
# ============================================================

DB_PATH = os.environ.get(
    "RECONCILIATION_DB_PATH",
    str(Path.home() / "trading-bot" / "data" / "local_state.db"),
)


def get_db() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            protocol TEXT NOT NULL,
            address TEXT NOT NULL,
            coin TEXT NOT NULL,
            size TEXT NOT NULL,
            entry_price TEXT NOT NULL,
            mark_price TEXT NOT NULL,
            unrealized_pnl TEXT NOT NULL,
            leverage INTEGER NOT NULL,
            margin_mode TEXT NOT NULL,
            snapshot_time INTEGER NOT NULL,
            UNIQUE(protocol, address, coin)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS balances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            protocol TEXT NOT NULL,
            address TEXT NOT NULL,
            asset TEXT NOT NULL DEFAULT 'USDC',
            balance TEXT NOT NULL,
            snapshot_time INTEGER NOT NULL,
            UNIQUE(protocol, address, asset)
        )
    """)
    conn.commit()
    return conn


def save_positions_to_db(address: str, protocol: str, positions: List[Position]) -> None:
    conn = get_db()
    now = int(time.time() * 1000)
    for pos in positions:
        conn.execute("""
            INSERT OR REPLACE INTO positions
            (protocol, address, coin, size, entry_price, mark_price,
             unrealized_pnl, leverage, margin_mode, snapshot_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            protocol, address, pos.coin, str(pos.size), str(pos.entry_price),
            str(pos.mark_price), str(pos.unrealized_pnl), pos.leverage,
            pos.margin_mode, now,
        ))
    conn.commit()
    conn.close()


def get_local_positions(address: str, protocol: str) -> List[Position]:
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM positions WHERE address = ? AND protocol = ?",
        (address, protocol),
    ).fetchall()
    conn.close()

    return [
        Position(
            protocol=row["protocol"],
            coin=row["coin"],
            size=Decimal(row["size"]),
            entry_price=Decimal(row["entry_price"]),
            mark_price=Decimal(row["mark_price"]),
            unrealized_pnl=Decimal(row["unrealized_pnl"]),
            leverage=row["leverage"],
            margin_mode=row["margin_mode"],
            timestamp=row["snapshot_time"],
        )
        for row in rows
    ]


def save_balance_to_db(address: str, protocol: str, balance: str) -> None:
    conn = get_db()
    now = int(time.time() * 1000)
    conn.execute("""
        INSERT OR REPLACE INTO balances
        (protocol, address, asset, balance, snapshot_time)
        VALUES (?, ?, 'USDC', ?, ?)
    """, (protocol, address, balance, now))
    conn.commit()
    conn.close()


def get_local_balance(address: str, protocol: str) -> Decimal:
    conn = get_db()
    row = conn.execute(
        "SELECT balance FROM balances WHERE address = ? AND protocol = ? AND asset = 'USDC'",
        (address, protocol),
    ).fetchone()
    conn.close()
    return Decimal(row["balance"]) if row else Decimal("0")


# ============================================================
# 链上数据获取
# ============================================================

def fetch_hyperliquid_positions(address: str) -> List[Position]:
    """从 Hyperliquid API 获取实时持仓"""
    try:
        from hyperliquid.info import Info
        from hyperliquid.utils.constants import MAINNET_API_URL, TESTNET_API_URL

        # 先试主网，再试测试网
        for base_url in [MAINNET_API_URL, TESTNET_API_URL]:
            try:
                info = Info(base_url, skip_ws=True)
                state = info.user_state(address)
                break
            except Exception:
                continue
        else:
            raise ConnectionError("无法连接到 Hyperliquid (主网和测试网均失败)")

        positions = []
        for pos_data in state.get("assetPositions", []):
            p = pos_data["position"]
            szi = Decimal(str(p["szi"]))
            if szi == 0:
                continue

            lev = p.get("leverage", {})
            positions.append(Position(
                protocol="hyperliquid",
                coin=p["coin"],
                size=szi,
                entry_price=Decimal(str(p.get("entryPx", "0") or "0")),
                mark_price=Decimal(str(p.get("positionValue", "0") or "0")),
                unrealized_pnl=Decimal(str(p.get("unrealizedPnl", "0") or "0")),
                leverage=lev.get("value", 1),
                margin_mode=lev.get("type", "cross"),
                raw=p,
            ))

        withdrawable = Decimal(str(state.get("withdrawable", "0")))
        save_balance_to_db(address, "hyperliquid", str(withdrawable))

        return positions

    except ImportError:
        logger.error("hyperliquid-python-sdk 未安装: pip install hyperliquid")
        return []
    except Exception as e:
        logger.error("获取 Hyperliquid 持仓失败: %s", str(e))
        return []


def fetch_lighter_positions(address: str) -> List[Position]:
    """从 Lighter API 获取实时持仓"""
    # TODO: 实现 Lighter API 对接
    logger.warning("Lighter 持仓获取尚未实现")
    return []


# ============================================================
# 对账逻辑
# ============================================================

def reconcile(
    address: str,
    protocol: str = "hyperliquid",
    use_local_cache: bool = True,
) -> ReconciliationReport:
    """执行对账"""

    # 获取链上持仓
    fetchers = {
        "hyperliquid": fetch_hyperliquid_positions,
        "lighter": fetch_lighter_positions,
    }

    if protocol not in fetchers:
        raise ValueError(f"不支持的协议: {protocol}")

    on_chain = fetchers[protocol](address)
    logger.info("🔗 链上持仓: %d 个仓位", len(on_chain))

    # 获取本地持仓
    local = get_local_positions(address, protocol)
    logger.info("💾 本地持仓: %d 个仓位", len(local))

    # 获取余额
    on_chain_balance = Decimal("0")
    try:
        if protocol == "hyperliquid":
            from hyperliquid.info import Info
            info = Info(skip_ws=True)
            state = info.user_state(address)
            on_chain_balance = Decimal(str(state.get("withdrawable", "0")))
    except Exception:
        pass

    local_balance = get_local_balance(address, protocol)

    # 建立索引
    on_chain_map = {p.coin: p for p in on_chain}
    local_map = {p.coin: p for p in local}

    all_coins = set(list(on_chain_map.keys()) + list(local_map.keys()))

    mismatches = []
    missing_on_chain = []
    missing_locally = []

    for coin in sorted(all_coins):
        oc = on_chain_map.get(coin)
        lc = local_map.get(coin)

        if oc and lc:
            # 对比
            size_diff = abs(oc.size - lc.size)
            price_diff_pct = (
                abs(oc.entry_price - lc.entry_price) / max(abs(lc.entry_price), Decimal("1"))
                if lc.entry_price > 0 else Decimal("0")
            )

            if size_diff > Decimal("0.00001") or price_diff_pct > Decimal("0.001"):
                mismatches.append({
                    "coin": coin,
                    "on_chain_size": str(oc.size),
                    "local_size": str(lc.size),
                    "size_diff": str(size_diff),
                    "on_chain_entry": str(oc.entry_price),
                    "local_entry": str(lc.entry_price),
                    "entry_diff_pct": str(price_diff_pct),
                })
        elif oc and not lc:
            missing_locally.append(oc)
        elif lc and not oc:
            missing_on_chain.append(lc)

    balance_mismatch = abs(on_chain_balance - local_balance) > Decimal("0.01")

    report = ReconciliationReport(
        address=address,
        protocol=protocol,
        on_chain_positions=on_chain,
        local_positions=local,
        mismatches=mismatches,
        missing_on_chain=missing_on_chain,
        missing_locally=missing_locally,
        balance_mismatch=balance_mismatch,
        on_chain_balance=on_chain_balance,
        local_balance=local_balance,
        passed=(
            len(mismatches) == 0
            and len(missing_on_chain) == 0
            and len(missing_locally) == 0
            and not balance_mismatch
        ),
    )

    # 保存链上快照到本地
    if use_local_cache:
        save_positions_to_db(address, protocol, on_chain)

    return report


# ============================================================
# API 模式 (FastAPI)
# ============================================================

def run_api():
    """启动 FastAPI 对账服务"""
    try:
        from fastapi import FastAPI, Query
        import uvicorn

        app = FastAPI(title="Reconciliation API", version="0.1.0")

        @app.get("/health")
        def health():
            return {"status": "ok", "db_path": DB_PATH}

        @app.get("/reconcile")
        def reconcile_endpoint(
            address: str = Query(..., description="钱包地址"),
            protocol: str = Query("hyperliquid", description="协议"),
        ):
            report = reconcile(address, protocol)
            result = {
                "passed": report.passed,
                "address": report.address,
                "protocol": report.protocol,
                "timestamp": report.timestamp,
                "on_chain_positions": len(report.on_chain_positions),
                "local_positions": len(report.local_positions),
                "mismatches": report.mismatches,
                "missing_on_chain": [
                    {"coin": p.coin, "size": str(p.size)}
                    for p in report.missing_on_chain
                ],
                "missing_locally": [
                    {"coin": p.coin, "size": str(p.size)}
                    for p in report.missing_locally
                ],
                "balance_mismatch": report.balance_mismatch,
                "on_chain_balance": str(report.on_chain_balance),
                "local_balance": str(report.local_balance),
            }
            return result

        @app.get("/positions/{address}")
        def get_positions(address: str):
            local = get_local_positions(address, "hyperliquid")
            return {
                "address": address,
                "positions": [
                    {
                        "coin": p.coin,
                        "size": str(p.size),
                        "entry_price": str(p.entry_price),
                        "leverage": p.leverage,
                        "margin_mode": p.margin_mode,
                    }
                    for p in local
                ],
            }

        logger.info("🌐 启动 Reconciliation API 在 http://0.0.0.0:8920")
        uvicorn.run(app, host="0.0.0.0", port=8920)

    except ImportError:
        logger.error(
            "FastAPI 未安装. 请安装依赖:\n"
            "  pip install fastapi uvicorn\n"
            "或者使用 CLI 模式: --cli"
        )
        sys.exit(1)


# ============================================================
# CLI 入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="对账工具")
    parser.add_argument("--cli", action="store_true", help="CLI 模式")
    parser.add_argument("--address", "-a", help="钱包地址")
    parser.add_argument("--protocol", "-p", default="hyperliquid", choices=["hyperliquid", "lighter"])
    parser.add_argument("--no-cache", action="store_true", help="不更新本地缓存")
    parser.add_argument("--api", action="store_true", help="启动 API 服务")

    args = parser.parse_args()

    if args.api:
        run_api()
        return

    if args.cli:
        if not args.address:
            parser.error("CLI 模式需要 --address 参数")

        report = reconcile(args.address, args.protocol, use_local_cache=not args.no_cache)

        print("\n" + "=" * 60)
        print(f"📍 对账报告 — {report.protocol}")
        print(f"   地址: {report.address}")
        print(f"   时间: {datetime.fromtimestamp(report.timestamp / 1000)}")
        print(f"   结果: {'✅ 一致' if report.passed else '❌ 不一致'}")
        print("=" * 60)

        print(f"\n链上持仓 ({len(report.on_chain_positions)}):")
        for p in report.on_chain_positions:
            print(f"  {p.coin}: {'多' if p.size > 0 else '空'} {abs(p.size)} @ {p.entry_price}")

        print(f"\n本地持仓 ({len(report.local_positions)}):")
        for p in report.local_positions:
            print(f"  {p.coin}: {'多' if p.size > 0 else '空'} {abs(p.size)} @ {p.entry_price}")

        if report.mismatches:
            print(f"\n❌ 不匹配仓位 ({len(report.mismatches)}):")
            for m in report.mismatches:
                print(f"  {m['coin']}: 链上={m['on_chain_size']}, 本地={m['local_size']}")

        if report.missing_on_chain:
            print(f"\n⚠️  链上有但本地缺失 ({len(report.missing_on_chain)}):")
            for p in report.missing_on_chain:
                print(f"  {p.coin} {p.size}")

        if report.missing_locally:
            print(f"\n⚠️  本地有但链上缺失 ({len(report.missing_locally)}):")
            for p in report.missing_locally:
                print(f"  {p.coin} {p.size}")

        print(f"\n余额: 链上={report.on_chain_balance} USDC, 本地={report.local_balance} USDC")
        print("=" * 60)

        sys.exit(0 if report.passed else 2)

    # 默认启动 API
    run_api()


if __name__ == "__main__":
    main()
