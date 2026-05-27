#!/bin/bash
# ============================================================
# 架构图先行 — TUI 检查工具
# 在编写新策略代码前必须调用此脚本输出数据流向图
# ============================================================

set -e

echo ""
echo "╔══════════════════════════════════════════════════════════╗"
echo "║        📐 架构图先行 — 请先完成数据流设计              ║"
echo "╚══════════════════════════════════════════════════════════╝"
echo ""
echo "在编写策略代码之前，请确认以下数据流向已设计完成:"
echo ""

echo "┌─────────────────────────────────────────────────────────┐'
echo "│                                                         │'
echo '│  🌐 数据源层                                            │'
echo '│   WebSocket (Hyperliquid/Lighter)                       │'
echo '│       │                                                 │'
echo '│       ▼                                                 │'
echo '│  📥 DataEngine                                          │'
echo '│   ├─ OrderBook 维护 (增量更新 + 快照校验)               │'
echo '│   ├─ K线聚合 (Trade → 1s/1m K线)                       │'
echo '│   ├─ Ticker/Bbo 广播                                    │'
echo '│   └─ FundingRate 监听                                   │'
echo '│       │                                                 │'
echo '│       ▼                                                 │'
echo '│  🧠 SignalEngine                                        │'
echo '│   ├─ 因子计算 (TA-Lib / Pandas)                         │'
echo '│   ├─ 策略逻辑 (纯函数, 不含状态)                        │'
echo '│   └─ 信号输出: BUY/SELL/HOLD + metadata                 │'
echo '│       │                                                 │'
echo '│       ▼                                                 │'
echo '│  🛡️ RiskManager                                         │'
echo '│   ├─ 仓位限制检查                                       │'
echo '│   ├─ 滑点计算                                           │'
echo '│   ├─ 保证金健康检查                                     │'
echo '│   ├─ 资金费率检查                                       │'
echo '│   ├─ 频率限制                                           │'
echo '│   └─ Kill Switch 状态                                   │'
echo '│       │                                                 │'
echo '│       ▼                                                 │'
echo '│  ⚡ ExecutionEngine                                     │'
echo '│   ├─ place_order (幂等)                                  │'
echo '│   ├─ cancel_order                                       │'
echo '│   ├─ get_position                                       │'
echo '│   └─ 协议适配 (Hyperliquid / Lighter)                    │'
echo '│                                                         │'
echo '└─────────────────────────────────────────────────────────┘'
echo ""
echo "┌─ 辅助层 ───────────────────────────────────────────────┐'
echo '│  📊 对账服务 (Reconciliation API :8920)                │'
echo '│  📝 Mem0 持久化记忆                                    │'
echo '│  🔔 告警系统 (Telegram/Discord)                        │'
echo '│  📀 TimescaleDB + Redis + Kafka                        │'
echo '└─────────────────────────────────────────────────────────┘'
echo ""
echo "═══════════════════════════════════════════════════════════"
echo "请确认: "
echo "  1. 数据流向是否清晰?"
echo "  2. 每一步的输入/输出类型是否定义?"
echo "  3. 错误处理路径 (断连/超时/空深度) 是否标记?"
echo "  4. 新策略的 SignalEngine 是否纯函数?"
echo ""

read -p "确认架构设计完成? (yes/NO): " answer
if [ "$answer" != "yes" ]; then
    echo "❌ 请先完成架构设计再编写代码"
    exit 1
fi

echo "✅ 架构确认完成, 可以开始编码"
