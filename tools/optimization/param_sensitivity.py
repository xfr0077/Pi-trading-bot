#!/usr/bin/env python3
"""
参数敏感度分析 & 3D 热力图

功能:
  1. 对策略核心参数进行 +/- 20% 扰动扫描
  2. 输出收益衰减率 (识别过拟合)
  3. 生成 3D 热力图 (寻找"高原区"而非"孤岛峰")
  4. Walk-Forward 分析 (步进法检测样本外衰减)

用法:
  python param_sensitivity.py --param_range '{"fast_ma": [5,50,5], "slow_ma": [10,100,10]}'
  python param_sensitivity.py --strategy sma_crossover --param_file params.json

输出:
  - 参数敏感度报告 (JSON)
  - 3D 热力图 (PNG)
  - Walk-Forward 分析表
"""

import argparse
import json
import itertools
import sys
from pathlib import Path
from typing import Dict, List, Callable, Optional, Tuple, Any
from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd


@dataclass
class SensitivityReport:
    """参数敏感度报告"""
    strategy_name: str
    base_params: Dict[str, Any]
    base_sharpe: float
    base_return: float
    base_mdd: float

    # 敏感度矩阵
    param_grid: Dict[str, List[float]] = None
    sharpe_surface: List[List[float]] = None
    return_surface: List[List[float]] = None
    mdd_surface: List[List[float]] = None

    # 衰减分析
    param_decay_rates: Dict[str, float] = None  # 每个参数扰动后的收益衰减率

    def to_dict(self) -> dict:
        return asdict(self)


class ParameterSensitivityAnalyzer:
    """参数敏感度分析器"""

    def __init__(self, data: pd.DataFrame):
        """
        Args:
            data: 历史数据 DataFrame, 需包含 ['close', 'timestamp']
        """
        self.data = data

    def scan_2d(
        self,
        param_ranges: Dict[str, Tuple[float, float, float]],
        strategy_fn: Callable[..., pd.Series],
        metric: str = 'sharpe',
    ) -> SensitivityReport:
        """
        2D 参数扫描 — 生成热力图数据

        Args:
            param_ranges: 参数范围, e.g. {'fast_ma': (5, 50, 5), 'slow_ma': (10, 100, 10)}
            strategy_fn: 策略函数, 接收 **params 和 data, 返回权益曲线
            metric: 优化指标

        Returns:
            SensitivityReport
        """
        param_names = list(param_ranges.keys())
        if len(param_names) < 2:
            raise ValueError("Need at least 2 parameters for 2D scan")

        # 生成参数网格
        param_grid = {}
        for name, (start, stop, step) in param_ranges.items():
            param_grid[name] = list(np.arange(start, stop + step, step))

        # 默认用前两个参数做热力图
        p1_name, p2_name = param_names[0], param_names[1]
        p1_values = param_grid[p1_name]
        p2_values = param_grid[p2_name]

        # 基础参数 (取中间值)
        base_params = {}
        for name, values in param_grid.items():
            base_params[name] = float(np.median(values))

        # 计算基础指标
        base_equity = strategy_fn(**base_params, data=self.data)
        base_metrics = self._calc_metrics(base_equity)
        base_sharpe = base_metrics.get(metric, 0)
        base_return = base_metrics.get('return', 0)
        base_mdd = base_metrics.get('max_drawdown', 0)

        # 扫描
        sharpe_surface = []
        return_surface = []
        mdd_surface = []
        param_decay = {}

        total = len(p1_values) * len(p2_values)
        count = 0

        print(f"\n{'='*60}")
        print(f"参数敏感度扫描")
        print(f"  参数: {p1_name} × {p2_name}")
        print(f"  网格: {len(p1_values)} × {len(p2_values)} = {total} 个组合")
        print(f"{'='*60}\n")

        for p1 in p1_values:
            sharpe_row = []
            return_row = []
            mdd_row = []
            for p2 in p2_values:
                params = {**base_params, p1_name: p1, p2_name: p2}
                try:
                    equity = strategy_fn(**params, data=self.data)
                    metrics = self._calc_metrics(equity)
                    sharpe_row.append(metrics.get(metric, -10))
                    return_row.append(metrics.get('return', -1))
                    mdd_row.append(metrics.get('max_drawdown', -1))
                except Exception as e:
                    sharpe_row.append(-10)
                    return_row.append(-1)
                    mdd_row.append(-1)

                count += 1
                if count % 50 == 0:
                    print(f"  进度: {count}/{total}")

            sharpe_surface.append(sharpe_row)
            return_surface.append(return_row)
            mdd_surface.append(mdd_row)

        # 计算收益衰减率 (参数扰动 ±20%)
        print(f"\n计算收益衰减率...")
        for param_name in param_names:
            base_val = base_params[param_name]
            perturbed_values = [base_val * 0.8, base_val * 1.2]

            perturbed_returns = []
            for pv in perturbed_values:
                params = {**base_params, param_name: pv}
                try:
                    equity = strategy_fn(**params, data=self.data)
                    metrics = self._calc_metrics(equity)
                    perturbed_returns.append(metrics.get('return', 0))
                except:
                    perturbed_returns.append(0)

            # 衰减率 = 1 - min(扰动后收益) / base_return
            if base_return != 0 and len(perturbed_returns) > 0:
                decay = 1 - min(perturbed_returns) / base_return
            else:
                decay = float('inf')

            param_decay[param_name] = decay
            print(f"  {param_name}: base={base_val}, decay={decay:.2%}")

        report = SensitivityReport(
            strategy_name='2d_scan',
            base_params=base_params,
            base_sharpe=base_sharpe,
            base_return=base_return,
            base_mdd=base_mdd,
            param_grid={p1_name: p1_values, p2_name: p2_values},
            sharpe_surface=sharpe_surface,
            return_surface=return_surface,
            mdd_surface=mdd_surface,
            param_decay_rates=param_decay,
        )

        self._print_report(report, metric)
        return report

    def walk_forward(
        self,
        strategy_fn: Callable[..., pd.Series],
        param_ranges: Dict[str, Tuple[float, float, float]],
        window_size: int = 252 * 3,  # 3年
        step_size: int = 252,        # 每年滚动
        metric: str = 'sharpe',
    ) -> pd.DataFrame:
        """
        Walk-Forward 步进法分析

        Args:
            strategy_fn: 策略函数
            param_ranges: 参数扫描范围
            window_size: 训练窗口大小 (数据点数)
            step_size: 滚动步长
            metric: 优化指标

        Returns:
            DataFrame 每期的样本内/外表现
        """
        n = len(self.data)
        windows = []
        start = 0

        while start + window_size < n:
            windows.append((start, start + window_size))
            start += step_size

        if not windows:
            print("数据量不足, 无法进行 Walk-Forward 分析")
            return pd.DataFrame()

        results = []
        print(f"\n{'='*60}")
        print(f"Walk-Forward 步进分析")
        print(f"  窗口数: {len(windows)}")
        print(f"  训练窗口: {window_size} 个数据点")
        print(f"{'='*60}\n")

        for i, (train_start, train_end) in enumerate(windows):
            train_data = self.data.iloc[train_start:train_end]
            test_start = train_end
            test_end = min(train_end + step_size, n)
            test_data = self.data.iloc[test_start:test_end]

            if len(test_data) < 10:
                continue

            # 扫描最优参数
            best_params = self._brute_force_optimize(train_data, strategy_fn, param_ranges, metric)
            best_metric = best_params.get(f'opt_{metric}', 0)

            # 样本外测试
            try:
                test_equity = strategy_fn(data=test_data, **best_params['params'])
                test_metrics = self._calc_metrics(test_equity)
                test_metric = test_metrics.get(metric, 0)
                test_return = test_metrics.get('return', 0)
                test_mdd = test_metrics.get('max_drawdown', 0)
            except:
                test_metric = 0
                test_return = 0
                test_mdd = 0

            # 衰减率
            decay = 1 - (test_metric / best_metric) if best_metric != 0 else 1

            results.append({
                'window': i + 1,
                'train_start': train_start,
                'train_end': train_end,
                'test_start': test_start,
                'test_end': test_end,
                'opt_params': str(best_params['params']),
                f'opt_{metric}': best_metric,
                f'test_{metric}': test_metric,
                'test_return': test_return,
                'test_mdd': test_mdd,
                'decay_rate': decay,
            })

            print(f"  窗口 {i+1}: 最优参数={best_params['params']}, "
                  f"训练{metric}={best_metric:.3f}, "
                  f"测试{metric}={test_metric:.3f}, "
                  f"衰减={decay:.2%}")

        df = pd.DataFrame(results)
        avg_decay = df['decay_rate'].mean()

        print(f"\n平均衰减率: {avg_decay:.2%}")
        if avg_decay > 0.5:
            print("  🚨 平均衰减率超过 50%! 策略过拟合风险极高")
        elif avg_decay > 0.3:
            print("  ⚠️  平均衰减率超过 30%, 建议简化参数或增加正则化")
        else:
            print("  ✅ 衰减率在可接受范围内")

        return df

    def _brute_force_optimize(
        self,
        train_data: pd.DataFrame,
        strategy_fn: Callable,
        param_ranges: Dict,
        metric: str,
    ) -> Dict:
        """暴力扫描最优参数"""
        param_names = list(param_ranges.keys())
        param_values = []
        for name in param_names:
            start, stop, step = param_ranges[name]
            param_values.append(list(np.arange(start, stop + step, step)))

        best_metric = -float('inf')
        best_params = {}

        for combo in itertools.product(*param_values):
            params = dict(zip(param_names, combo))
            try:
                equity = strategy_fn(data=train_data, **params)
                metrics = self._calc_metrics(equity)
                val = metrics.get(metric, -10)
                if val > best_metric:
                    best_metric = val
                    best_params = params
            except:
                continue

        return {'params': best_params, f'opt_{metric}': best_metric}

    def _calc_metrics(self, equity: pd.Series) -> Dict[str, float]:
        """计算策略指标"""
        if equity is None or len(equity) < 2:
            return {'return': 0, 'sharpe': 0, 'max_drawdown': 0}

        total_return = (equity.iloc[-1] / equity.iloc[0]) - 1 if equity.iloc[0] != 0 else 0
        returns = equity.pct_change().dropna()

        sharpe = 0
        if len(returns) > 0 and returns.std() > 0:
            sharpe = (returns.mean() / returns.std()) * np.sqrt(252)

        # 最大回撤
        rolling_max = equity.cummax()
        drawdown = (equity - rolling_max) / rolling_max
        max_drawdown = drawdown.min()

        return {
            'return': total_return,
            'sharpe': sharpe,
            'max_drawdown': max_drawdown,
        }

    def _print_report(self, report: SensitivityReport, metric: str):
        """打印敏感度报告"""
        print(f"\n{'='*60}")
        print(f"参数敏感度分析报告")
        print(f"{'='*60}\n")

        print(f"基础参数: {report.base_params}")
        print(f"基础 {metric}: {report.base_sharpe:.3f}")
        print(f"基础收益率: {report.base_return:.2%}")
        print(f"基础最大回撤: {report.base_mdd:.2%}")

        print(f"\n参数衰减率:")
        for param, decay in report.param_decay_rates.items():
            flag = "🚨" if decay > 0.5 else ("⚠️" if decay > 0.3 else "✅")
            print(f"  {flag} {param}: 衰减 {decay:.2%}")

        print(f"\n{'='*60}\n")


def generate_heatmap(report: SensitivityReport, output_path: str = 'sensitivity_heatmap.png'):
    """生成 3D 热力图"""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        from mpl_toolkits.mplot3d import Axes3D

        if not report.param_grid or not report.sharpe_surface:
            print("无热力图数据")
            return

        p1_name = list(report.param_grid.keys())[0]
        p2_name = list(report.param_grid.keys())[1]
        p1_values = report.param_grid[p1_name]
        p2_values = report.param_grid[p2_name]
        surface = np.array(report.sharpe_surface)

        fig = plt.figure(figsize=(16, 6))

        # 3D 曲面图
        ax1 = fig.add_subplot(121, projection='3d')
        X, Y = np.meshgrid(p2_values, p1_values)
        surf = ax1.plot_surface(X, Y, surface, cmap='RdYlGn', alpha=0.9)
        ax1.set_xlabel(p2_name)
        ax1.set_ylabel(p1_name)
        ax1.set_zlabel('Sharpe')
        ax1.set_title('参数空间 — 3D 曲面', fontsize=14)
        fig.colorbar(surf, ax=ax1, shrink=0.5)

        # 2D 热力图
        ax2 = fig.add_subplot(122)
        im = ax2.imshow(surface, aspect='auto', cmap='RdYlGn', interpolation='bilinear',
                        extent=[p2_values[0], p2_values[-1], p1_values[-1], p1_values[0]])
        ax2.set_xlabel(p2_name)
        ax2.set_ylabel(p1_name)
        ax2.set_title('参数空间 — 2D 热力图\n(红色=高原区, 蓝色=孤岛峰)', fontsize=14)
        fig.colorbar(im, ax=ax2, shrink=0.8)

        plt.tight_layout()
        plt.savefig(output_path, dpi=150)
        print(f"热力图已保存到: {output_path}")

    except ImportError:
        print("matplotlib 未安装, 跳过热力图")


def main():
    parser = argparse.ArgumentParser(description="参数敏感度分析")
    parser.add_argument("--data", "-d", help="历史数据文件 (CSV)")
    parser.add_argument("--param_ranges", "-p", help="参数范围 JSON")
    parser.add_argument("--output", "-o", default="sensitivity_report.json", help="输出报告路径")
    parser.add_argument("--heatmap", action="store_true", help="生成热力图")

    args = parser.parse_args()

    if not args.param_ranges:
        # 示例: 双均线参数
        param_ranges = {
            'fast_ma': (5, 50, 5),
            'slow_ma': (10, 100, 10),
        }
    else:
        param_ranges = json.loads(args.param_ranges)

    # 使用示例数据运行演示
    if not args.data:
        print("未提供数据文件, 运行示例演示...")
        # 生成模拟价格数据
        np.random.seed(42)
        n = 2000
        returns = np.random.randn(n) * 0.02
        price = 100 * np.exp(np.cumsum(returns))
        data = pd.DataFrame({
            'close': price,
            'timestamp': pd.date_range('2020-01-01', periods=n, freq='H'),
        })
        data['high'] = data['close'] * 1.01
        data['low'] = data['close'] * 0.99
    else:
        data = pd.read_csv(args.data)

    # 示例策略: 双均线交叉
    def sma_crossover(fast_ma: int, slow_ma: int, data: pd.DataFrame) -> pd.Series:
        closes = data['close']
        fast = closes.rolling(window=max(fast_ma, 2)).mean()
        slow = closes.rolling(window=max(slow_ma, 5)).mean()

        if fast.isna().all() or slow.isna().all():
            return pd.Series(index=closes.index, data=100.0)

        position = pd.Series(0, index=closes.index)
        position[fast > slow] = 1
        position[fast <= slow] = -1

        # 计算权益曲线
        returns = closes.pct_change().fillna(0)
        strategy_returns = position.shift(1) * returns
        equity = 100 * (1 + strategy_returns).cumprod()
        equity.iloc[0] = 100
        return equity

    analyzer = ParameterSensitivityAnalyzer(data)

    # 运行 2D 扫描
    report = analyzer.scan_2d(param_ranges, sma_crossover)

    # 输出报告
    with open(args.output, 'w') as f:
        json.dump(report.to_dict(), f, indent=2)
    print(f"报告已保存到: {args.output}")

    # 生成热力图
    if args.heatmap:
        generate_heatmap(report)

    # 运行 Walk-Forward
    wf_results = analyzer.walk_forward(sma_crossover, param_ranges)
    if len(wf_results) > 0:
        wf_path = Path(args.output).with_suffix('.walk_forward.csv')
        wf_results.to_csv(wf_path, index=False)
        print(f"Walk-Forward 结果已保存到: {wf_path}")


if __name__ == "__main__":
    main()
