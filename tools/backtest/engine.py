#!/usr/bin/env python3
"""
回测引擎 — 多策略回测 + 评估报告

工作流:
  1. 加载历史 OHLCV 数据
  2. 运行所有策略, 模拟交易
  3. 输出每笔交易的 PnL
  4. 生成 equity curve
  5. 蒙特卡洛 + 参数敏感度联动

用法:
  python engine.py --source binance --symbol BTCUSDT --start 2025-01-01 --end 2025-06-01
  python engine.py --source file --path data.csv --strategies ma_crossover,rsi_mean_reversion
  python engine.py --optimize --symbol ETHUSDT --strategy ma_crossover
"""

import argparse
import json
import sys
import time
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

# 添加策略路径
sys.path.insert(0, str(Path(__file__).parent.parent.parent / 'src' / 'python-ai' / 'src'))
from strategies import StrategyBase, Signal, list_strategies, get_strategy


@dataclass
class BacktestTrade:
    """回测交易记录"""
    timestamp: int
    symbol: str
    strategy: str
    action: str           # 'long' | 'short' | 'close'
    entry_price: float
    exit_price: float = 0
    size: float = 0
    pnl: float = 0
    pnl_pct: float = 0
    exit_reason: str = ''  # 'sl' | 'tp' | 'signal' | 'end'
    hold_time_hours: float = 0
    metadata: Dict = field(default_factory=dict)


@dataclass
class BacktestResult:
    """回测结果"""
    strategy: str
    symbol: str
    n_trades: int
    total_return: float
    sharpe_ratio: float
    max_drawdown: float
    win_rate: float
    profit_factor: float
    avg_trade_pnl: float
    avg_hold_time: float
    trades: List[BacktestTrade] = field(default_factory=list)
    equity_curve: List[float] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            'strategy': self.strategy,
            'symbol': self.symbol,
            'n_trades': self.n_trades,
            'total_return': self.total_return,
            'sharpe_ratio': self.sharpe_ratio,
            'max_drawdown': self.max_drawdown,
            'win_rate': self.win_rate,
            'profit_factor': self.profit_factor,
            'avg_trade_pnl': self.avg_trade_pnl,
            'avg_hold_time': self.avg_hold_time,
        }


class BacktestEngine:
    """回测引擎"""

    def __init__(self, initial_capital: float = 10000.0, taker_fee: float = 0.00035):
        self.initial_capital = initial_capital
        self.taker_fee = taker_fee
        self.slippage_bps = 2  # 2 bps 默认滑点

    def load_data(self, source: str = 'binance', symbol: str = 'BTCUSDT',
                  start: str = '2025-01-01', end: str = '2025-06-01',
                  timeframe: str = '1h', path: str = '') -> pd.DataFrame:
        """加载历史数据"""
        if source == 'binance':
            return self._load_from_binance(symbol, start, end, timeframe)
        elif source == 'file':
            df = pd.read_csv(path)
            df['timestamp'] = pd.to_datetime(df['timestamp'])
            return df
        elif source == 'mock':
            return self._generate_mock_data(n_bars=5000)
        else:
            raise ValueError(f"Unknown source: {source}")

    def _load_from_binance(self, symbol: str, start: str, end: str, timeframe: str = '1h') -> pd.DataFrame:
        """从 Binance 下载历史数据"""
        import requests

        # Binance Klines API
        interval_map = {'1h': '1h', '4h': '4h', '1d': '1d'}
        interval = interval_map.get(timeframe, '1h')

        start_ts = int(datetime.strptime(start, '%Y-%m-%d').timestamp() * 1000)
        end_ts = int(datetime.strptime(end, '%Y-%m-%d').timestamp() * 1000)

        all_klines = []
        current_start = start_ts

        while current_start < end_ts:
            url = f"https://api.binance.com/api/v3/klines"
            params = {
                'symbol': symbol,
                'interval': interval,
                'startTime': current_start,
                'endTime': min(current_start + 1000 * 60 * 60 * 1000, end_ts),
                'limit': 1000,
            }
            resp = requests.get(url, params=params, timeout=15)
            if resp.status_code != 200:
                print(f"Binance API error: {resp.status_code}")
                break

            klines = resp.json()
            if not klines:
                break
            all_klines.extend(klines)
            current_start = klines[-1][0] + 1
            print(f"  下载进度: {len(all_klines)} bars")

        df = pd.DataFrame(all_klines, columns=[
            'timestamp', 'open', 'high', 'low', 'close', 'volume',
            'close_time', 'quote_vol', 'trades', 'taker_buy_vol', 'taker_buy_quote', 'ignore'
        ])
        df['timestamp'] = pd.to_datetime(df['timestamp'], unit='ms')
        df[['open', 'high', 'low', 'close', 'volume']] = df[
            ['open', 'high', 'low', 'close', 'volume']
        ].astype(float)
        print(f"  已加载 {len(df)} bars, {df['timestamp'].min()} → {df['timestamp'].max()}")
        return df

    def _generate_mock_data(self, n_bars: int = 5000) -> pd.DataFrame:
        """生成模拟数据 (用于测试)"""
        np.random.seed(42)
        returns = np.random.randn(n_bars) * 0.005 + 0.0001
        price = 100 * np.exp(np.cumsum(returns))
        volume = np.random.rand(n_bars) * 1000 + 500

        df = pd.DataFrame({
            'timestamp': pd.date_range('2025-01-01', periods=n_bars, freq='1h'),
            'open': price * 0.999,
            'high': price * 1.01,
            'low': price * 0.99,
            'close': price,
            'volume': volume,
        })
        return df

    def run_strategy(self, strategy_name: str, symbol: str, df: pd.DataFrame,
                     params: Optional[Dict] = None) -> BacktestResult:
        """回测单个策略"""
        # 加载策略
        cls = get_strategy(strategy_name)
        strategy = cls()

        # 覆盖参数
        if params:
            for k, v in params.items():
                if hasattr(strategy, k):
                    setattr(strategy, k, v)

        # 模拟持仓
        position = 0  # +/- size
        entry_price = 0.0
        entry_time = None
        stop_loss_price = 0.0
        take_profit_price = 0.0
        trades: List[BacktestTrade] = []
        equity = [float(self.initial_capital)]
        data_window: Dict[str, List] = {
            'close': [], 'high': [], 'low': [], 'volume': [],
        }

        total_bars = len(df)
        for idx, (_, row) in enumerate(df.iterrows()):
            current_price = float(row['close'])

            # 维护数据窗口
            for k in data_window:
                data_window[k].append(float(row[k]) if k in row else current_price)

            if len(data_window['close']) < 30:
                equity.append(equity[-1])
                continue

            # ========== 止损/止盈检查 (每根 K 线都执行) ==========
            if position != 0 and stop_loss_price > 0:
                hit_sl = False
                hit_tp = False
                exit_reason = ''
                exit_price = current_price

                if position > 0:  # 多头
                    if current_price <= stop_loss_price:
                        hit_sl = True
                        exit_reason = 'sl'
                        exit_price = current_price * (1 - self.slippage_bps / 10000)
                    elif take_profit_price > 0 and current_price >= take_profit_price:
                        hit_tp = True
                        exit_reason = 'tp'
                        exit_price = current_price * (1 - self.slippage_bps / 10000)
                else:  # 空头
                    if current_price >= stop_loss_price:
                        hit_sl = True
                        exit_reason = 'sl'
                        exit_price = current_price * (1 + self.slippage_bps / 10000)
                    elif take_profit_price > 0 and current_price <= take_profit_price:
                        hit_tp = True
                        exit_reason = 'tp'
                        exit_price = current_price * (1 + self.slippage_bps / 10000)

                if hit_sl or hit_tp:
                    pnl = (exit_price - entry_price) * position if position > 0 else (entry_price - exit_price) * abs(position)
                    pnl -= abs(pnl) * self.taker_fee
                    hold_hours = (row['timestamp'] - entry_time).total_seconds() / 3600 if entry_time else 0
                    trades.append(BacktestTrade(
                        timestamp=int(entry_time.timestamp() * 1000) if entry_time else 0,
                        symbol=symbol, strategy=strategy_name,
                        action='long' if position > 0 else 'short',
                        entry_price=entry_price, exit_price=exit_price,
                        size=abs(position), pnl=pnl,
                        pnl_pct=pnl / self.initial_capital,
                        exit_reason=exit_reason, hold_time_hours=hold_hours,
                    ))
                    position = 0
                    stop_loss_price = 0
                    take_profit_price = 0

            # ========== 策略信号 → 开新仓 (无持仓时) ==========
            if position == 0:
                market_data = {
                    'close': data_window['close'][-100:],
                    'high': data_window['high'][-100:],
                    'low': data_window['low'][-100:],
                    'volume': data_window['volume'][-100:],
                    'current_position': 0,
                }
                signal = strategy.generate_signal(symbol, market_data)

                if signal and signal.action in ('long', 'short'):
                    try:
                        sl_val = float(signal.stop_loss) if signal.stop_loss and signal.stop_loss != '0' else 0
                        tp_val = float(signal.take_profit) if signal.take_profit and signal.take_profit != '0' else 0
                        sz = float(signal.position_size) if signal.position_size else 0.01
                    except:
                        sl_val = 0; tp_val = 0; sz = 0.01

                    position = sz if signal.action == 'long' else -sz
                    entry_price = current_price * (1 + self.slippage_bps / 10000) if signal.action == 'long' else current_price * (1 - self.slippage_bps / 10000)
                    entry_time = row['timestamp']
                    stop_loss_price = sl_val
                    take_profit_price = tp_val

            # 计算权益
            realized = sum(t.pnl for t in trades)
            unrealized = (row['close'] - entry_price) * position if position != 0 else 0
            equity.append(realized + unrealized + self.initial_capital)

        # 强制平仓 (数据结束)
        if position != 0:
            final_price = df.iloc[-1]['close']
            pnl = (final_price - entry_price) * position if position > 0 else (entry_price - final_price) * abs(position)
            pnl -= abs(pnl) * self.taker_fee
            hold_hours = (df.iloc[-1]['timestamp'] - entry_time).total_seconds() / 3600
            trades.append(BacktestTrade(
                timestamp=int(entry_time.timestamp() * 1000),
                symbol=symbol, strategy=strategy_name,
                action='long' if position > 0 else 'short',
                entry_price=entry_price, exit_price=final_price,
                size=abs(position), pnl=pnl, pnl_pct=pnl / self.initial_capital,
                exit_reason='end', hold_time_hours=hold_hours,
            ))

        # 计算指标
        equity_series = pd.Series(equity)
        total_return = (equity_series.iloc[-1] / equity_series.iloc[0]) - 1
        returns = equity_series.pct_change().dropna()
        sharpe = (returns.mean() / returns.std() * np.sqrt(8760)) if returns.std() > 0 else 0  # 小时数据

        rolling_max = equity_series.cummax()
        drawdown = (equity_series - rolling_max) / rolling_max
        max_dd = drawdown.min()

        wins = [t for t in trades if t.pnl > 0]
        losses = [t for t in trades if t.pnl <= 0]
        win_rate = len(wins) / len(trades) if trades else 0
        profit_factor = abs(sum(t.pnl for t in wins) / sum(t.pnl for t in losses)) if losses and sum(t.pnl for t in losses) != 0 else float('inf')
        avg_pnl = np.mean([t.pnl for t in trades]) if trades else 0
        avg_hold = np.mean([t.hold_time_hours for t in trades]) if trades else 0

        return BacktestResult(
            strategy=strategy_name, symbol=symbol,
            n_trades=len(trades), total_return=total_return,
            sharpe_ratio=sharpe, max_drawdown=max_dd,
            win_rate=win_rate, profit_factor=profit_factor,
            avg_trade_pnl=avg_pnl, avg_hold_time=avg_hold,
            trades=trades, equity_curve=equity,
        )

    def run_all(self, df: pd.DataFrame, symbols: List[str] = None) -> Dict[str, BacktestResult]:
        """运行所有策略"""
        if symbols is None:
            symbols = ['SYMBOL']

        results = {}
        for strategy_name in list_strategies():
            print(f"\n📊 回测: {strategy_name}")
            for symbol in symbols:
                result = self.run_strategy(strategy_name, symbol, df)
                results[f"{strategy_name}_{symbol}"] = result

                # 打印结果
                color = '🟢' if result.total_return > 0 else '🔴'
                print(f"  {color} {symbol:12s} | "
                      f"收益={result.total_return:>+7.2%} | "
                      f"夏普={result.sharpe_ratio:>5.2f} | "
                      f"回撤={result.max_drawdown:>6.2%} | "
                      f"交易={result.n_trades:>3d} | "
                      f"胜率={result.win_rate:>5.1%}")
        return results

    def print_report(self, results: Dict[str, BacktestResult]):
        """打印汇总报告"""
        print(f"\n{'='*80}")
        print(f"📈 回测汇总报告")
        print(f"{'='*80}")
        print(f"{'策略':20s} | {'收益':>8s} | {'夏普':>6s} | {'回撤':>7s} | "
              f"{'交易':>4s} | {'胜率':>6s} | {'盈亏比':>7s}")
        print("-" * 80)

        sorted_results = sorted(results.items(), key=lambda x: x[1].sharpe_ratio, reverse=True)
        for key, r in sorted_results:
            pf_str = f'{r.profit_factor:.2f}' if r.profit_factor != float('inf') else '∞'
            print(f"{key:20s} | {r.total_return:>+7.2%} | {r.sharpe_ratio:>5.2f} | "
                  f"{r.max_drawdown:>6.2%} | {r.n_trades:>3d} | {r.win_rate:>5.1%} | {pf_str:>7s}")

        print(f"{'='*80}")


def main():
    parser = argparse.ArgumentParser(description="回测引擎")
    parser.add_argument("--source", default='mock', choices=['binance', 'file', 'mock'])
    parser.add_argument("--symbol", default='BTCUSDT', help="交易对")
    parser.add_argument("--start", default='2025-01-01', help="开始日期")
    parser.add_argument("--end", default='2025-06-01', help="结束日期")
    parser.add_argument("--timeframe", default='1h', help="时间周期")
    parser.add_argument("--file", default='', help="数据文件路径")
    parser.add_argument("--strategies", default='', help="策略列表 (逗号分隔, 默认全部)")
    parser.add_argument("--output", default='', help="输出报告路径")
    parser.add_argument("--capital", type=float, default=10000, help="初始资金")
    parser.add_argument("--save-trades", default='', help="保存交易记录到 CSV")

    args = parser.parse_args()

    engine = BacktestEngine(initial_capital=args.capital)

    # 加载数据
    print(f"📥 加载数据: {args.source}")
    df = engine.load_data(
        source=args.source, symbol=args.symbol,
        start=args.start, end=args.end,
        timeframe=args.timeframe, path=args.file,
    )
    print(f"  数据量: {len(df)} bars")

    # 运行回测
    symbols = [args.symbol]
    if args.strategies:
        # 只跑指定策略
        for s_name in args.strategies.split(','):
            s_name = s_name.strip()
            result = engine.run_strategy(s_name, args.symbol, df)
            engine.print_report({f"{s_name}_{args.symbol}": result})

            if args.save_trades:
                trades_df = pd.DataFrame([asdict(t) for t in result.trades])
                trades_df.to_csv(args.save_trades, index=False)
                print(f"交易记录已保存到: {args.save_trades}")
    else:
        # 跑全部策略
        results = engine.run_all(df, symbols)
        engine.print_report(results)

        if args.output:
            report = {k: v.to_dict() for k, v in results.items()}
            with open(args.output, 'w') as f:
                json.dump(report, f, indent=2)
            print(f"\n报告已保存到: {args.output}")


if __name__ == "__main__":
    main()
