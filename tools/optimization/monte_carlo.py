#!/usr/bin/env python3
"""
蒙特卡洛模拟器 — 策略稳健性评估核心工具

功能:
  1. 打乱历史交易顺序 N 次, 模拟不同交易序列
  2. 输出 95%/99% 置信区间下的最大回撤
  3. 输出 95%/99% 置信区间下的最终收益率
  4. 绘制最大回撤分布直方图
  5. 识别策略的"尾部风险"特征

用法:
  python monte_carlo.py --trades trades.csv --equity equity.csv --simulations 10000
  python monte_carlo.py --trades trades.parquet --output report.json --plot

输入格式:
  trades.csv 必须包含列: ['pnl', 'timestamp']  (每笔交易的盈亏)
  equity.csv 必须包含列: ['equity', 'timestamp'] (权益曲线)
"""

import argparse
import json
import random
import sys
from pathlib import Path
from typing import List, Tuple, Optional
from dataclasses import dataclass, field, asdict

import numpy as np
import pandas as pd


@dataclass
class MonteCarloResult:
    """蒙特卡洛模拟结果"""
    n_simulations: int
    n_trades: int

    # 原始策略指标
    original_return: float
    original_sharpe: float
    original_max_drawdown: float
    original_win_rate: float
    original_profit_factor: float

    # 蒙特卡洛模拟统计
    mean_return: float
    mean_max_drawdown: float
    mean_sharpe: float

    # 置信区间
    return_95_ci: Tuple[float, float]  # 95% CI for return
    return_99_ci: Tuple[float, float]  # 99% CI for return
    mdd_95_ci: Tuple[float, float]     # 95% CI for max drawdown
    mdd_99_ci: Tuple[float, float]     # 99% CI for max drawdown

    # 风险指标
    var_95: float       # 95% Value at Risk (收益率的第5百分位)
    var_99: float       # 99% Value at Risk
    expected_shortfall_95: float  # 条件VaR (CVaR)
    ulcer_index: float  # Ulcer Index (回撤深度×持续时间)
    risk_of_ruin: float # 破产概率 (回撤 > 90% 的模拟比例)

    # 分布数据 (用于绘图)
    return_distribution: List[float] = field(default_factory=list)
    mdd_distribution: List[float] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        # 压缩分布数据 (只存分位数)
        d.pop('return_distribution', None)
        d.pop('mdd_distribution', None)
        d['return_95_ci'] = list(self.return_95_ci)
        d['return_99_ci'] = list(self.return_99_ci)
        d['mdd_95_ci'] = list(self.mdd_95_ci)
        d['mdd_99_ci'] = list(self.mdd_99_ci)
        return d


class MonteCarloSimulator:
    """蒙特卡洛模拟器"""

    def __init__(self, trades: pd.DataFrame, equity_curve: Optional[pd.Series] = None):
        """
        Args:
            trades: DataFrame with columns ['pnl', 'timestamp']
            equity_curve: Optional Series of equity values indexed by timestamp
        """
        self.trades = trades.copy()
        self.equity_curve = equity_curve
        self._validate_inputs()

    def _validate_inputs(self):
        if 'pnl' not in self.trades.columns:
            raise ValueError("trades must contain 'pnl' column")
        if len(self.trades) < 10:
            raise ValueError(f"At least 10 trades required, got {len(self.trades)}")

        self.pnl_series = self.trades['pnl'].values.astype(np.float64)

    def _calculate_metrics(self, pnl_sequence: np.ndarray) -> dict:
        """计算一组 PnL 序列的指标"""
        cumulative = np.cumsum(pnl_sequence)
        total_return = cumulative[-1] / max(abs(cumulative[0]), 1) if len(cumulative) > 0 else 0

        # 收益率序列 (每笔交易作为一期)
        returns = pnl_sequence / (np.maximum(np.abs(cumulative[:-1]), 1) + 1e-10)
        returns = np.append(returns, [0])

        sharpe = np.mean(returns) / np.std(returns) * np.sqrt(252) if np.std(returns) > 0 else 0

        # 最大回撤
        rolling_max = np.maximum.accumulate(cumulative)
        drawdowns = (cumulative - rolling_max) / (np.abs(rolling_max) + 1e-10)
        max_drawdown = np.min(drawdowns) if len(drawdowns) > 0 else 0

        # 胜率
        wins = pnl_sequence[pnl_sequence > 0]
        losses = pnl_sequence[pnl_sequence < 0]
        win_rate = len(wins) / len(pnl_sequence) if len(pnl_sequence) > 0 else 0

        # 盈亏比
        profit_factor = abs(np.sum(wins) / np.sum(losses)) if np.sum(losses) != 0 else float('inf')

        return {
            'return': total_return,
            'sharpe': sharpe,
            'max_drawdown': max_drawdown,
            'win_rate': win_rate,
            'profit_factor': profit_factor,
        }

    def run(self, n_simulations: int = 10000, seed: Optional[int] = None) -> MonteCarloResult:
        """
        执行蒙特卡洛模拟

        Args:
            n_simulations: 模拟次数 (默认10000)
            seed: 随机种子

        Returns:
            MonteCarloResult
        """
        if seed is not None:
            np.random.seed(seed)

        n_trades = len(self.pnl_series)
        original_metrics = self._calculate_metrics(self.pnl_series)

        # 存储每次模拟的结果
        sim_returns = np.zeros(n_simulations)
        sim_mdd = np.zeros(n_simulations)
        sim_sharpes = np.zeros(n_simulations)

        print(f"\n{'='*60}")
        print(f"蒙特卡洛模拟开始")
        print(f"  交易数量: {n_trades}")
        print(f"  模拟次数: {n_simulations:,}")
        print(f"{'='*60}\n")

        for i in range(n_simulations):
            # 打乱 PnL 顺序 (有放回抽样)
            shuffled = np.random.choice(self.pnl_series, size=n_trades, replace=True)

            metrics = self._calculate_metrics(shuffled)
            sim_returns[i] = metrics['return']
            sim_mdd[i] = metrics['max_drawdown']
            sim_sharpes[i] = metrics['sharpe']

            if (i + 1) % 2000 == 0:
                print(f"  进度: {i+1}/{n_simulations} ({100*(i+1)//n_simulations}%)")

        # 计算置信区间
        return_95_ci = (float(np.percentile(sim_returns, 2.5)), float(np.percentile(sim_returns, 97.5)))
        return_99_ci = (float(np.percentile(sim_returns, 0.5)), float(np.percentile(sim_returns, 99.5)))
        mdd_95_ci = (float(np.percentile(sim_mdd, 2.5)), float(np.percentile(sim_mdd, 97.5)))
        mdd_99_ci = (float(np.percentile(sim_mdd, 0.5)), float(np.percentile(sim_mdd, 99.5)))

        # VaR (Value at Risk)
        var_95 = float(np.percentile(sim_returns, 5))
        var_99 = float(np.percentile(sim_returns, 1))

        # CVaR (Expected Shortfall)
        expected_shortfall_95 = float(sim_returns[sim_returns <= var_95].mean()) if np.sum(sim_returns <= var_95) > 0 else var_95

        # Ulcer Index
        ulcer_index = float(np.sqrt(np.mean(sim_mdd ** 2)))

        # 破产概率 (回撤 > 90%)
        risk_of_ruin = float(np.mean(sim_mdd < -0.9))

        result = MonteCarloResult(
            n_simulations=n_simulations,
            n_trades=n_trades,
            original_return=original_metrics['return'],
            original_sharpe=original_metrics['sharpe'],
            original_max_drawdown=original_metrics['max_drawdown'],
            original_win_rate=original_metrics['win_rate'],
            original_profit_factor=original_metrics['profit_factor'],
            mean_return=float(np.mean(sim_returns)),
            mean_max_drawdown=float(np.mean(sim_mdd)),
            mean_sharpe=float(np.mean(sim_sharpes)),
            return_95_ci=return_95_ci,
            return_99_ci=return_99_ci,
            mdd_95_ci=mdd_95_ci,
            mdd_99_ci=mdd_99_ci,
            var_95=var_95,
            var_99=var_99,
            expected_shortfall_95=expected_shortfall_95,
            ulcer_index=ulcer_index,
            risk_of_ruin=risk_of_ruin,
            return_distribution=sim_returns.tolist(),
            mdd_distribution=sim_mdd.tolist(),
        )

        self._print_report(result)
        return result

    def _print_report(self, result: MonteCarloResult):
        """打印人类可读的报告"""
        print(f"\n{'='*60}")
        print("蒙特卡洛模拟报告")
        print(f"{'='*60}\n")

        print(f"原始策略指标:")
        print(f"  总收益率:       {result.original_return:>+8.2%}")
        print(f"  夏普比率:       {result.original_sharpe:>8.2f}")
        print(f"  最大回撤:       {result.original_max_drawdown:>8.2%}")
        print(f"  胜率:           {result.original_win_rate:>8.2%}")
        print(f"  盈亏比:         {result.original_profit_factor:>8.2f}")

        print(f"\n蒙特卡洛模拟 ({result.n_simulations:,} 次):")
        print(f"  平均收益率:     {result.mean_return:>+8.2%}")
        print(f"  平均最大回撤:   {result.mean_max_drawdown:>8.2%}")

        print(f"\n收益率置信区间:")
        print(f"  95% CI:         [{result.return_95_ci[0]:>+8.2%}, {result.return_95_ci[1]:>+8.2%}]")
        print(f"  99% CI:         [{result.return_99_ci[0]:>+8.2%}, {result.return_99_ci[1]:>+8.2%}]")

        print(f"\n最大回撤置信区间:")
        print(f"  95% CI:         [{result.mdd_95_ci[0]:>8.2%}, {result.mdd_95_ci[1]:>8.2%}]")
        print(f"  99% CI:         [{result.mdd_99_ci[0]:>8.2%}, {result.mdd_99_ci[1]:>8.2%}]")

        print(f"\n风险指标:")
        print(f"  95% VaR:        {result.var_95:>+8.2%}")
        print(f"  99% VaR:        {result.var_99:>+8.2%}")
        print(f"  CVaR (95%):     {result.expected_shortfall_95:>+8.2%}")
        print(f"  Ulcer Index:    {result.ulcer_index:>8.4f}")
        print(f"  破产概率:       {result.risk_of_ruin:>8.2%}")

        print(f"\n风险评估:")
        if result.risk_of_ruin > 0.01:
            print("  🚨 破产概率超过 1%! 策略存在极端风险, 不建议实盘")
        if result.mdd_99_ci[1] < -0.3:
            print("  🚨 99% 置信区间下最大回撤可能超过 30%")
        if result.return_95_ci[0] < 0:
            print("  ⚠️  95% 置信区间下收益可能为负")
        if abs(result.original_max_drawdown - result.mean_max_drawdown) > 0.1:
            print("  ⚠️  原始回撤与模拟均值偏差较大, 可能存在过拟合")
        if result.original_return > result.return_95_ci[1]:
            print("  ⚠️  原始收益率高于 95% CI 上限, 警惕过拟合")
        print(f"\n{'='*60}\n")


def load_trades(path: str) -> pd.DataFrame:
    """加载交易数据"""
    path = Path(path)
    if path.suffix == '.csv':
        df = pd.read_csv(path)
    elif path.suffix == '.parquet':
        df = pd.read_parquet(path)
    elif path.suffix == '.json':
        df = pd.read_json(path)
    else:
        raise ValueError(f"Unsupported format: {path.suffix}")

    # 统一 pnl 列名
    for col in ['pnl', 'PnL', 'Pnl', 'profit', 'return']:
        if col in df.columns:
            df = df.rename(columns={col: 'pnl'})
            break

    if 'pnl' not in df.columns:
        raise ValueError("No PnL column found. Expected: 'pnl', 'profit', or 'return'")

    return df


def main():
    parser = argparse.ArgumentParser(description="蒙特卡洛模拟器")
    parser.add_argument("--trades", "-t", required=True, help="交易数据文件 (csv/parquet/json)")
    parser.add_argument("--simulations", "-n", type=int, default=10000, help="模拟次数")
    parser.add_argument("--seed", "-s", type=int, default=42, help="随机种子")
    parser.add_argument("--output", "-o", help="输出 JSON 报告路径")
    parser.add_argument("--plot", "-p", action="store_true", help="生成分布图")

    args = parser.parse_args()

    # 加载数据
    trades = load_trades(args.trades)
    print(f"加载了 {len(trades)} 笔交易")

    # 运行模拟
    simulator = MonteCarloSimulator(trades)
    result = simulator.run(n_simulations=args.simulations, seed=args.seed)

    # 输出报告
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, 'w') as f:
            json.dump(result.to_dict(), f, indent=2)
        print(f"报告已保存到: {output_path}")

    # 绘制分布图
    if args.plot:
        try:
            import matplotlib
            matplotlib.use('Agg')
            import matplotlib.pyplot as plt

            fig, axes = plt.subplots(1, 2, figsize=(14, 5))

            # 收益率分布
            axes[0].hist(result.return_distribution, bins=80, color='steelblue', edgecolor='white', alpha=0.7)
            axes[0].axvline(result.original_return, color='red', linewidth=2, label=f"原始: {result.original_return:.2%}")
            axes[0].axvline(result.return_95_ci[0], color='orange', linestyle='--', label=f"2.5%: {result.return_95_ci[0]:.2%}")
            axes[0].axvline(result.return_95_ci[1], color='orange', linestyle='--', label=f"97.5%: {result.return_95_ci[1]:.2%}")
            axes[0].set_title('收益率分布', fontsize=14)
            axes[0].set_xlabel('总收益率')
            axes[0].set_ylabel('频次')
            axes[0].legend()
            axes[0].axvline(0, color='gray', linestyle=':')

            # 最大回撤分布
            axes[1].hist(result.mdd_distribution, bins=80, color='crimson', edgecolor='white', alpha=0.7)
            axes[1].axvline(result.original_max_drawdown, color='red', linewidth=2, label=f"原始: {result.original_max_drawdown:.2%}")
            axes[1].axvline(result.mdd_95_ci[0], color='orange', linestyle='--', label=f"2.5%: {result.mdd_95_ci[0]:.2%}")
            axes[1].axvline(result.mdd_95_ci[1], color='orange', linestyle='--', label=f"97.5%: {result.mdd_95_ci[1]:.2%}")
            axes[1].set_title('最大回撤分布', fontsize=14)
            axes[1].set_xlabel('最大回撤')
            axes[1].set_ylabel('频次')
            axes[1].legend()

            plt.tight_layout()
            plot_path = Path(args.output).with_suffix('.png') if args.output else Path('monte_carlo.png')
            plt.savefig(plot_path, dpi=150)
            print(f"分布图已保存到: {plot_path}")

        except ImportError:
            print("matplotlib 未安装, 跳过绘图")

    # 退出码: 如果破产概率 > 1% 返回非零
    if result.risk_of_ruin > 0.01:
        sys.exit(2)
    elif result.mdd_99_ci[1] < -0.3:
        sys.exit(1)


if __name__ == "__main__":
    main()
