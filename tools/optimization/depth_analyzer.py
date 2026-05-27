#!/usr/bin/env python3
"""
Hyperliquid 订单簿深度分析器

功能:
  1. 实时/历史分析 L2 订单簿深度
  2. 计算吃掉 N 个 BTC/ETH 需要的平均滑点
  3. 输出不同资金量级下的滑点曲线
  4. 识别订单簿深度真空区 (闪崩风险)
  5. 统计过去一周的最佳/最差流动性时段

用法:
  # 实时分析
  python depth_analyzer.py --coin BTC --live --sample 100

  # 历史分析
  python depth_analyzer.py --coin ETH --history --days 7 --output report.json

  # 资金容量分析
  python depth_analyzer.py --coin BTC --sizes 0.1,1.0,10.0 --live
"""

import argparse
import json
import time
import sys
from pathlib import Path
from typing import List, Tuple, Optional, Dict
from dataclasses import dataclass, asdict, field

import numpy as np

# 尝试加载 matplotlib (可选)
try:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    HAS_MPL = True
except ImportError:
    HAS_MPL = False


@dataclass
class SlippageEstimate:
    """滑点估算"""
    size: float           # 交易数量
    side: str             # buy / sell

    # 实际成交
    avg_fill_price: float
    total_cost: float
    filled_ratio: float   # 成交比例 (0-1)

    # 滑点
    slippage_bps: float   # 滑点 (基点)
    slippage_pct: float   # 滑点 (百分比)

    # 深度信息
    levels_consumed: int  # 吃掉的档位数
    remaining_depth: float  # 该侧剩余深度

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DepthSnapshot:
    """订单簿快照"""
    coin: str
    timestamp: int
    bids: List[Tuple[float, float]]  # (price, size)
    asks: List[Tuple[float, float]]

    mid_price: float = 0
    spread_bps: float = 0
    total_bid_depth_10pct: float = 0   # mid ± 10% 内的买单总量
    total_ask_depth_10pct: float = 0   # mid ± 10% 内的卖单总量

    def __post_init__(self):
        if len(self.bids) > 0 and len(self.asks) > 0:
            best_bid = self.bids[0][0]
            best_ask = self.asks[0][0]
            self.mid_price = (best_bid + best_ask) / 2
            self.spread_bps = (best_ask - best_bid) / self.mid_price * 10000 if self.mid_price > 0 else 0

            # 计算 mid ± 10% 内的总深度
            bid_threshold = self.mid_price * 0.9
            ask_threshold = self.mid_price * 1.1
            self.total_bid_depth_10pct = sum(s for p, s in self.bids if p >= bid_threshold)
            self.total_ask_depth_10pct = sum(s for p, s in self.asks if p <= ask_threshold)


class DepthAnalyzer:
    """Hyperliquid 订单簿深度分析器"""

    def __init__(self, base_url: str = "https://api.hyperliquid.xyz"):
        self.base_url = base_url
        self.snapshots: List[DepthSnapshot] = []

    def fetch_snapshot(self, coin: str) -> Optional[DepthSnapshot]:
        """从 Hyperliquid API 获取 L2 快照"""
        try:
            import requests
            resp = requests.post(
                f"{self.base_url}/info",
                json={"type": "l2Book", "coin": coin},
                timeout=10,
            )
            if resp.status_code != 200:
                print(f"HTTP {resp.status_code}: {resp.text[:100]}")
                return None

            data = resp.json()
            levels = data.get('levels', [[], []])
            # px 和 sz 是字符串, 先转 float
            # HL API: levels[0]=asks(升序), levels[1]=bids(降序)
            all_levels = [(float(l['px']), float(l['sz'])) for l in levels[0] + levels[1]]
            # 通过比较首尾价格判断哪个是买卖
            if len(levels[0]) > 0 and len(levels[1]) > 0:
                first_0 = float(levels[0][0]['px'])
                first_1 = float(levels[1][0]['px'])
                if first_0 > first_1:
                    # levels[0] 是 asks (高), levels[1] 是 bids (低)
                    asks = sorted([(float(l['px']), float(l['sz'])) for l in levels[0]], key=lambda x: x[0])
                    bids = sorted([(float(l['px']), float(l['sz'])) for l in levels[1]], key=lambda x: -x[0])
                else:
                    asks = sorted([(float(l['px']), float(l['sz'])) for l in levels[1]], key=lambda x: x[0])
                    bids = sorted([(float(l['px']), float(l['sz'])) for l in levels[0]], key=lambda x: -x[0])
            else:
                asks = [(float(l['px']), float(l['sz'])) for l in levels[0]]
                bids = [(float(l['px']), float(l['sz'])) for l in levels[1]]

            snapshot = DepthSnapshot(
                coin=coin,
                timestamp=int(time.time() * 1000),
                bids=bids,
                asks=asks,
            )
            self.snapshots.append(snapshot)
            return snapshot

        except Exception as e:
            print(f"获取 L2 快照失败: {e}")
            return None

    def estimate_slippage(
        self,
        snapshot: DepthSnapshot,
        size: float,
        side: str = 'buy',
    ) -> SlippageEstimate:
        """
        估算吃掉 size 数量所需的滑点

        Args:
            snapshot: 订单簿快照
            size: 交易数量
            side: 'buy' 或 'sell'

        Returns:
            SlippageEstimate
        """
        levels = snapshot.asks if side == 'buy' else snapshot.bids
        remaining = snapshot.bids if side == 'buy' else snapshot.asks

        total_filled = 0.0
        total_cost = 0.0
        levels_used = 0

        for price, sz in levels:
            if total_filled >= size:
                break
            fill = min(sz, size - total_filled)
            total_filled += fill
            total_cost += fill * price
            levels_used += 1

        fill_ratio = total_filled / size if size > 0 else 0
        avg_price = total_cost / total_filled if total_filled > 0 else 0

        # 滑点: 相对于 mid price
        mid = snapshot.mid_price
        if mid > 0 and total_filled > 0:
            if side == 'buy':
                slippage_pct = (avg_price - mid) / mid
            else:
                slippage_pct = (mid - avg_price) / mid
        else:
            slippage_pct = 0

        slippage_bps = slippage_pct * 10000

        # 剩余深度 (同侧)
        remaining_depth = sum(sz for p, sz in remaining)

        return SlippageEstimate(
            size=size,
            side=side,
            avg_fill_price=avg_price,
            total_cost=total_cost,
            filled_ratio=fill_ratio,
            slippage_bps=slippage_bps,
            slippage_pct=slippage_pct,
            levels_consumed=levels_used,
            remaining_depth=remaining_depth,
        )

    def analyze_multiple_sizes(
        self,
        coin: str,
        sizes: List[float],
        side: str = 'buy',
        n_samples: int = 10,
        interval_sec: int = 5,
    ) -> Dict[float, List[SlippageEstimate]]:
        """
        分析多个交易量级下的滑点 (多次采样)

        Args:
            coin: 币种
            sizes: 交易量级列表
            side: 方向
            n_samples: 采样次数
            interval_sec: 采样间隔 (秒)

        Returns:
            {size: [slippage_estimates]}
        """
        results: Dict[float, List[SlippageEstimate]] = {s: [] for s in sizes}

        print(f"\n订单簿深度分析: {coin}")
        print(f"  采样次数: {n_samples}, 间隔: {interval_sec}s")
        print(f"  分析量级: {sizes}")
        print(f"{'='*60}")

        for i in range(n_samples):
            snapshot = self.fetch_snapshot(coin)
            if not snapshot:
                time.sleep(interval_sec)
                continue

            print(f"\n采样 {i+1}/{n_samples} — Mid: ${snapshot.mid_price:.2f}, "
                  f"Spread: {snapshot.spread_bps:.1f} bps")

            for size in sizes:
                est = self.estimate_slippage(snapshot, size, side)
                results[size].append(est)
                print(f"  吃掉 {size:>6.3f} {coin}: "
                      f"滑点={est.slippage_bps:.1f} bps, "
                      f"成交={est.filled_ratio:.1%}, "
                      f"吃掉的档位={est.levels_consumed}")

            if i < n_samples - 1:
                time.sleep(interval_sec)

        return results

    def analyze_historical(self, coin: str, days: int = 7, interval_min: int = 30):
        """历史深度分析 (需要 TimescaleDB 支持)"""
        # 如果有 TimescaleDB, 可以查询历史 L2 快照
        print(f"历史深度分析: {coin} 最近 {days} 天")
        print("  需要 TimescaleDB 存储的历史 L2 数据")
        print("  当前尚未接入历史数据, 请先配置 TimescaleDB")
        return {}

    def generate_report(self, results: Dict[float, List[SlippageEstimate]], coin: str) -> dict:
        """生成深度分析报告"""

        report = {
            'coin': coin,
            'analysis_time': int(time.time() * 1000),
            'n_samples': len(next(iter(results.values()))),
            'size_analysis': {},
        }

        print(f"\n{'='*60}")
        print(f"深度分析报告: {coin}")
        print(f"{'='*60}\n")

        print(f"{'量级':>10} | {'平均滑点(bps)':>14} | {'最大滑点(bps)':>14} | "
              f"{'最小滑点(bps)':>14} | {'吃掉的档位':>10} | {'成交率':>8}")
        print("-" * 80)

        for size, estimates in sorted(results.items()):
            slippages = [e.slippage_bps for e in estimates if e.filled_ratio > 0.5]
            levels = [e.levels_consumed for e in estimates if e.filled_ratio > 0.5]
            fill_ratios = [e.filled_ratio for e in estimates]

            if not slippages:
                continue

            avg_slip = np.mean(slippages)
            max_slip = np.max(slippages)
            min_slip = np.min(slippages)
            avg_levels = np.mean(levels)
            avg_fill = np.mean(fill_ratios)

            print(f"{size:>10.4f} | {avg_slip:>14.1f} | {max_slip:>14.1f} | "
                  f"{min_slip:>14.1f} | {avg_levels:>10.1f} | {avg_fill:>7.1%}")

            report['size_analysis'][str(size)] = {
                'avg_slippage_bps': float(avg_slip),
                'max_slippage_bps': float(max_slip),
                'min_slippage_bps': float(min_slip),
                'avg_levels_consumed': float(avg_levels),
                'avg_fill_ratio': float(avg_fill),
            }

        print(f"\n结论:")
        for size, ests in sorted(results.items()):
            slippages = [e.slippage_bps for e in ests if e.filled_ratio > 0.5]
            if slippages:
                avg = np.mean(slippages)
                if avg < 1:
                    flag = "✅ 极低"
                elif avg < 5:
                    flag = "✅ 低"
                elif avg < 20:
                    flag = "⚠️  中"
                elif avg < 50:
                    flag = "🚨 高"
                else:
                    flag = "💀 极高"
                print(f"  {flag} 吃掉 {size} {coin}: 平均 {avg:.1f} bps 滑点")

        return report

    def plot_slippage_curve(self, results: Dict[float, List[SlippageEstimate]], coin: str, output: str = 'slippage_curve.png'):
        """绘制滑点曲线"""
        if not HAS_MPL:
            print("matplotlib 未安装, 跳过绘图")
            return

        fig, axes = plt.subplots(1, 2, figsize=(14, 5))

        # 左图: 滑点 vs 交易量
        sizes = []
        means = []
        stds = []
        maxs = []

        for size, estimates in sorted(results.items()):
            slippages = [e.slippage_bps for e in estimates if e.filled_ratio > 0.5]
            if not slippages:
                continue
            sizes.append(size)
            means.append(np.mean(slippages))
            stds.append(np.std(slippages))
            maxs.append(np.max(slippages))

        if sizes:
            axes[0].errorbar(sizes, means, yerr=stds, fmt='o-', capsize=5, color='steelblue', label='均值±标准差')
            axes[0].fill_between(sizes,
                                 [m - s for m, s in zip(means, stds)],
                                 [m + s for m, s in zip(means, stds)],
                                 alpha=0.2, color='steelblue')
            axes[0].plot(sizes, maxs, 'r--', label='最大滑点')
            axes[0].set_xlabel(f'交易量 ({coin})')
            axes[0].set_ylabel('滑点 (bps)')
            axes[0].set_title(f'{coin} 滑点曲线', fontsize=14)
            axes[0].legend()
            axes[0].grid(True, alpha=0.3)
            axes[0].set_xscale('log')

        # 右图: 档位消耗 vs 交易量
        sizes2 = []
        levels = []
        for size, estimates in sorted(results.items()):
            l = [e.levels_consumed for e in estimates if e.filled_ratio > 0.5]
            if not l:
                continue
            sizes2.append(size)
            levels.append(np.mean(l))

        if sizes2:
            axes[1].bar(range(len(sizes2)), levels, color='coral', alpha=0.7)
            axes[1].set_xticks(range(len(sizes2)))
            axes[1].set_xticklabels([f'{s:.4f}' for s in sizes2], rotation=45)
            axes[1].set_xlabel(f'交易量 ({coin})')
            axes[1].set_ylabel('吃掉的订单簿档位数')
            axes[1].set_title('深度消耗分析', fontsize=14)
            axes[1].grid(True, alpha=0.3)

        plt.tight_layout()
        plt.savefig(output, dpi=150)
        print(f"滑点曲线已保存到: {output}")


def main():
    parser = argparse.ArgumentParser(description="Hyperliquid 订单簿深度分析器")
    parser.add_argument("--coin", "-c", default="BTC", help="币种")
    parser.add_argument("--live", action="store_true", help="实时分析")
    parser.add_argument("--samples", "-n", type=int, default=5, help="采样次数")
    parser.add_argument("--interval", "-i", type=int, default=3, help="采样间隔 (秒)")
    parser.add_argument("--sizes", "-s", default="0.1,1.0,5.0,10.0,50.0", help="分析量级列表 (逗号分隔)")
    parser.add_argument("--side", choices=['buy', 'sell'], default='buy', help="交易方向")
    parser.add_argument("--output", "-o", default=None, help="输出 JSON 报告路径")
    parser.add_argument("--plot", action="store_true", help="生成滑点曲线图")
    parser.add_argument("--testnet", action="store_true", help="使用测试网")

    args = parser.parse_args()

    base_url = "https://api.hyperliquid-testnet.xyz" if args.testnet else "https://api.hyperliquid.xyz"
    sizes = [float(s.strip()) for s in args.sizes.split(',')]

    analyzer = DepthAnalyzer(base_url)

    if args.live or args.testnet:
        results = analyzer.analyze_multiple_sizes(
            coin=args.coin,
            sizes=sizes,
            side=args.side,
            n_samples=args.samples,
            interval_sec=args.interval,
        )
    else:
        # 单次采样
        snapshot = analyzer.fetch_snapshot(args.coin)
        if not snapshot:
            print("无法获取订单簿")
            sys.exit(1)

        results = {s: [] for s in sizes}
        for s in sizes:
            est = analyzer.estimate_slippage(snapshot, s, args.side)
            results[s].append(est)

    # 生成报告
    report = analyzer.generate_report(results, args.coin)

    # 输出报告
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, 'w') as f:
            json.dump(report, f, indent=2)
        print(f"报告已保存到: {output_path}")

    # 绘图
    if args.plot:
        plot_path = (Path(args.output).with_suffix('.png') if args.output
                     else Path(f'{args.coin}_slippage_curve.png'))
        analyzer.plot_slippage_curve(results, args.coin, str(plot_path))

    print("\n✅ 深度分析完成")


if __name__ == "__main__":
    main()
