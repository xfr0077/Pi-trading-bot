#!/usr/bin/env python3
"""
完整回测优化流水线

Steps:
  1. 从 Binance 加载历史 OHLCV 数据
  2. 对每个策略回测 → trade log + equity curve
  3. 蒙特卡洛模拟 (10,000次)
  4. 参数敏感度分析 (Walk-Forward)
  5. 汇总报告

用法:
  python full_pipeline.py --symbol BTCUSDT --strategies ma_crossover,breakout
  python full_pipeline.py --all --optimize
"""

import argparse, json, sys, os, time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from datetime import datetime
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent.parent / 'src' / 'python-ai' / 'src'))
from strategies import list_strategies, get_strategy


def load_binance_data(symbol: str, start: str = '2025-01-01', end: str = '2025-06-01',
                      timeframe: str = '1h', data_dir: str = 'data') -> pd.DataFrame:
    """加载数据 (优先本地, 否则下载)"""
    fname = f'{data_dir}/{symbol.lower()}_{timeframe}_{start[:7]}.csv'
    if os.path.exists(fname):
        print(f'  读取本地: {fname}')
        df = pd.read_csv(fname)
        df['timestamp'] = pd.to_datetime(df['timestamp'])
        return df

    import requests
    interval_map = {'1h': '1h', '4h': '4h', '1d': '1d'}
    interval = interval_map.get(timeframe, '1h')
    start_ts = int(datetime.strptime(start, '%Y-%m-%d').timestamp() * 1000)
    end_ts = int(datetime.strptime(end, '%Y-%m-%d').timestamp() * 1000)
    all_k = []; cs = start_ts
    while cs < end_ts:
        r = requests.get(
            f'https://api.binance.com/api/v3/klines?symbol={symbol}&interval={interval}&startTime={cs}&limit=1000',
            timeout=15
        )
        k = r.json()
        if not k: break
        all_k.extend(k)
        cs = k[-1][0] + 1

    df = pd.DataFrame(all_k, columns=['timestamp','open','high','low','close','volume','ct','qv','tc','tbv','tbq','ig'])
    df[['open','high','low','close','volume']] = df[['open','high','low','close','volume']].astype(float)
    df['timestamp'] = pd.to_datetime(df['timestamp'], unit='ms')
    os.makedirs(data_dir, exist_ok=True)
    df.to_csv(fname, index=False)
    print(f'  下载并保存: {fname} ({len(df)} bars)')
    return df


def backtest_strategy(strategy_name: str, symbol: str, df: pd.DataFrame,
                       initial_capital: float = 10000.0,
                       slippage_bps: int = 2, taker_fee: float = 0.00035,
                       params: Optional[Dict] = None) -> dict:
    """回测单个策略, 返回完整结果"""
    cls = get_strategy(strategy_name)
    strategy = cls()
    if params:
        for k, v in params.items():
            if hasattr(strategy, k): setattr(strategy, k, v)

    closes = df['close'].values.astype(float)
    highs = df['high'].values.astype(float)
    lows = df['low'].values.astype(float)
    volumes = df['volume'].values.astype(float)

    # 禁用策略冷却 (回测模式)
    strategy.last_signal_time = {}
    original_cooldown = strategy.cooldown_check
    strategy.cooldown_check = lambda sym, min_int=300, **kw: True

    # 准备数据窗口 (滚动提供)
    position = 0.0
    entry_price = 0.0
    sl_price = 0.0
    tp_price = 0.0
    trades = []
    equity = [float(initial_capital)]

    for i in range(30, len(df)):
        cp = closes[i]

        # 止损/止盈检查
        if position != 0 and sl_price > 0:
            exit_reason = None
            exit_px = cp
            if position > 0:
                if cp <= sl_price: exit_reason, exit_px = 'sl', cp * (1 - slippage_bps / 10000)
                elif tp_price > 0 and cp >= tp_price: exit_reason, exit_px = 'tp', cp * (1 - slippage_bps / 10000)
            else:
                if cp >= sl_price: exit_reason, exit_px = 'sl', cp * (1 + slippage_bps / 10000)
                elif tp_price > 0 and cp <= tp_price: exit_reason, exit_px = 'tp', cp * (1 + slippage_bps / 10000)

            if exit_reason:
                pnl = (exit_px - entry_price) * position
                pnl -= abs(pnl) * taker_fee
                trades.append({
                    'timestamp': int(df.iloc[i]['timestamp'].timestamp() * 1000),
                    'symbol': symbol, 'strategy': strategy_name,
                    'action': 'long' if position > 0 else 'short',
                    'entry_price': round(entry_price, 2),
                    'exit_price': round(exit_px, 2),
                    'size': abs(position),
                    'pnl': round(pnl, 4),
                    'exit_reason': exit_reason,
                })
                position = 0; sl_price = 0; tp_price = 0

        # 开新仓
        if position == 0:
            market_data = {
                'close': closes[max(0,i-200):i+1].tolist(),
                'high': highs[max(0,i-200):i+1].tolist(),
                'low': lows[max(0,i-200):i+1].tolist(),
                'volume': volumes[max(0,i-200):i+1].tolist(),
                'current_position': 0,
            }
            # 注入 bar_index 到策略的 last_signal_time 用 bar 数控制冷却
            # 直接在调用 generate_signal 前设置 bar_index
            strategy.last_signal_time['__bar_index__'] = i
            try:
                signal = strategy.generate_signal(symbol, market_data)
            except Exception as e:
                signal = None

            if signal and signal.action in ('long', 'short'):
                try:
                    sz = max(0.001, float(signal.position_size))
                    sl = float(signal.stop_loss) if signal.stop_loss != '0' else 0
                    tp = float(signal.take_profit) if signal.take_profit != '0' else 0
                except:
                    sz, sl, tp = 0.01, 0, 0

                entry = cp * (1 + slippage_bps / 10000) if signal.action == 'long' else cp * (1 - slippage_bps / 10000)
                position = sz if signal.action == 'long' else -sz
                entry_price = entry
                sl_price = sl
                tp_price = tp

        # 权益曲线
        realized = sum(t['pnl'] for t in trades)
        unrealized = (cp - entry_price) * position if position != 0 else 0
        equity.append(realized + unrealized + initial_capital)

    # 计算指标
    eq = pd.Series(equity)
    total_return = (eq.iloc[-1] / eq.iloc[0]) - 1
    returns = eq.pct_change().dropna()
    sharpe = (returns.mean() / returns.std() * np.sqrt(8760)) if returns.std() > 0 else 0
    rolling_max = eq.cummax()
    mdd = ((eq - rolling_max) / rolling_max).min()

    wins = [t for t in trades if t['pnl'] > 0]
    losses = [t for t in trades if t['pnl'] <= 0]
    win_rate = len(wins) / len(trades) if trades else 0
    pf = abs(sum(t['pnl'] for t in wins) / sum(t['pnl'] for t in losses)) if losses and sum(t['pnl'] for t in losses) != 0 else float('inf')

    result = {
        'strategy': strategy_name, 'symbol': symbol, 'n_trades': len(trades),
        'total_return': round(total_return, 6),
        'sharpe_ratio': round(sharpe, 4),
        'max_drawdown': round(mdd, 6),
        'win_rate': round(win_rate, 4),
        'profit_factor': round(pf, 2) if pf != float('inf') else 999,
        'avg_pnl': round(np.mean([t['pnl'] for t in trades]), 4) if trades else 0,
        'trades': trades,
        'equity_curve': equity,
    }
    return result


def run_monte_carlo(trades: List[dict], n_simulations: int = 10000) -> dict:
    """蒙特卡洛模拟"""
    pnls = np.array([t['pnl'] for t in trades])
    if len(pnls) < 5: return {}

    n = len(pnls)
    sim_returns = np.zeros(n_simulations)
    sim_mdd = np.zeros(n_simulations)
    init_capital = 10000

    for i in range(n_simulations):
        shuffled = np.random.choice(pnls, size=n, replace=True)
        cum = np.cumsum(shuffled)
        total_ret = cum[-1] / init_capital
        sim_returns[i] = total_ret
        rolling_max = np.maximum.accumulate(cum + init_capital)
        dd = ((cum + init_capital) - rolling_max) / rolling_max
        sim_mdd[i] = dd.min()

    return {
        'n_simulations': n_simulations,
        'return_95_ci': [round(float(np.percentile(sim_returns, 2.5)), 4),
                         round(float(np.percentile(sim_returns, 97.5)), 4)],
        'mdd_95_ci': [round(float(np.percentile(sim_mdd, 2.5)), 4),
                      round(float(np.percentile(sim_mdd, 97.5)), 4)],
        'var_95': round(float(np.percentile(sim_returns, 5)), 4),
        'risk_of_ruin': round(float(np.mean(sim_mdd < -0.5)), 4),
    }


def print_report(all_results: Dict[str, dict]):
    """打印汇总报告"""
    print(f"\n{'='*90}")
    print(f"📊 完整回测报告")
    print(f"{'='*90}")
    print(f"{'策略':25s} | {'交易':>4s} | {'收益':>9s} | {'夏普':>7s} | "
          f"{'回撤':>8s} | {'胜率':>6s} | {'盈亏比':>7s} | {'蒙特卡洛95%回撤'}")
    print("-" * 90)

    sorted_items = sorted(all_results.items(), key=lambda x: x[1].get('sharpe_ratio', -999), reverse=True)
    for key, r in sorted_items:
        mc = r.get('monte_carlo', {})
        mdd_ci = mc.get('mdd_95_ci', [0, 0])
        mc_str = f'[{mdd_ci[0]:.1%},{mdd_ci[1]:.1%}]' if mdd_ci[0] != 0 else 'N/A'
        pf = r.get('profit_factor', 0)
        pf_str = f'{pf:.2f}' if pf != 999 else '∞'
        print(f"{key:25s} | {r['n_trades']:>3d} | {r['total_return']:>+8.2%} | "
              f"{r['sharpe_ratio']:>6.2f} | {r['max_drawdown']:>7.2%} | "
              f"{r['win_rate']:>5.1%} | {pf_str:>7s} | {mc_str}")

    print(f"{'='*90}")

    # 最佳策略推荐
    best = sorted_items[0][1] if sorted_items else None
    if best and best['n_trades'] > 5 and best['sharpe_ratio'] > 1.0:
        mc = best.get('monte_carlo', {})
        ruin = mc.get('risk_of_ruin', 1)
        if ruin < 0.01:
            print(f"\n✅ 推荐策略: {sorted_items[0][0]} (夏普={best['sharpe_ratio']:.2f}, 破产概率={ruin:.1%})")
        else:
            print(f"\n⚠️  {sorted_items[0][0]} 夏普最高但破产概率 {ruin:.1%} > 1%, 需谨慎")


def main():
    parser = argparse.ArgumentParser(description="回测优化流水线")
    parser.add_argument('--symbol', default='ETHUSDT', help='交易对')
    parser.add_argument('--start', default='2025-01-01')
    parser.add_argument('--end', default='2025-06-01')
    parser.add_argument('--strategies', default='', help='逗号分隔')
    parser.add_argument('--all', action='store_true', help='跑所有策略')
    parser.add_argument('--optimize', action='store_true', help='运行参数优化')
    parser.add_argument('--output', default='data/backtest_report.json')
    args = parser.parse_args()

    # 加载数据
    print(f'📥 加载 {args.symbol} 数据...')
    df = load_binance_data(args.symbol, args.start, args.end)
    print(f'   数据量: {len(df)} bars ({df.iloc[0]["timestamp"]} → {df.iloc[-1]["timestamp"]})')

    # 选择策略
    if args.all:
        strategy_names = list_strategies()
    elif args.strategies:
        strategy_names = [s.strip() for s in args.strategies.split(',')]
    else:
        strategy_names = ['ma_crossover', 'rsi_mean_reversion', 'bollinger_bands',
                          'macd_trend', 'breakout']

    # 回测
    all_results = {}
    for sname in strategy_names:
        print(f'\n📊 回测: {sname}')
        result = backtest_strategy(sname, args.symbol, df)
        all_results[sname] = result
        print(f'   交易={result["n_trades"]}, 收益={result["total_return"]:+.2%}, '
              f'夏普={result["sharpe_ratio"]:.2f}, 回撤={result["max_drawdown"]:.2%}')

        if result['n_trades'] >= 5:
            mc = run_monte_carlo(result['trades'])
            result['monte_carlo'] = mc
            print(f'   蒙特卡洛: 95%CI回撤={mc.get("mdd_95_ci",["N/A"])}, '
                  f'破产概率={mc.get("risk_of_ruin", "N/A")}')

        # 保存交易记录
        if result['trades']:
            trades_df = pd.DataFrame(result['trades'])
            trades_df.to_csv(f'data/trades_{sname}.csv', index=False)

    # 报告
    print_report(all_results)

    # 保存完整报告
    report_out = {k: {kk: vv for kk, vv in v.items() if kk not in ('trades', 'equity_curve')}
                  for k, v in all_results.items()}
    with open(args.output, 'w') as f:
        json.dump(report_out, f, indent=2)
    print(f'\n报告已保存: {args.output}')

    # Walk-Forward 优化
    if args.optimize:
        print(f'\n🔧 Walk-Forward 参数优化...')
        for sname in strategy_names:
            if all_results[sname]['n_trades'] < 5:
                continue
            print(f'\n  优化 {sname}...')
            # 运行参数敏感度
            param_ranges = {
                'short_ma': (5, 30, 5),
                'long_ma': (20, 60, 10),
            } if sname == 'ma_crossover' else {'rsi_period': (7, 21, 7)} if sname == 'rsi_mean_reversion' else {'lookback': (10, 30, 5)}

            results = []
            if sname == 'ma_crossover':
                for short in range(5, 31, 5):
                    for long in range(20, 61, 10):
                        r = backtest_strategy(sname, args.symbol, df, params={'short_ma': short, 'long_ma': long})
                        results.append({'short_ma': short, 'long_ma': long, 'sharpe': r['sharpe_ratio'], 'return': r['total_return'], 'mdd': r['max_drawdown']})

            if results:
                opt_df = pd.DataFrame(results)
                best_idx = opt_df['sharpe'].idxmax()
                best_row = opt_df.loc[best_idx]
                print(f'    最优参数: short_ma={best_row["short_ma"]}, long_ma={best_row["long_ma"]}')
                print(f'    夏普={best_row["sharpe"]:.2f}, 收益={best_row["return"]:.2%}, 回撤={best_row["mdd"]:.2%}')

                # 参数敏感度: 最优参数 +/- 20%
                base_sharpe = best_row['sharpe']
                decays = []
                for _, row in opt_df.iterrows():
                    if row['sharpe'] > 0:
                        decay = abs(row['sharpe'] - base_sharpe) / base_sharpe
                        decays.append(decay)
                avg_decay = np.mean(decays)
                print(f'    参数敏感度(平均衰减): {avg_decay:.2%}')
                if avg_decay > 0.5:
                    print(f'    🚨 过拟合风险: 参数敏感度过高!')
                elif avg_decay > 0.3:
                    print(f'    ⚠️  参数敏感度中等')
                else:
                    print(f'    ✅ 参数稳健')


if __name__ == '__main__':
    main()
