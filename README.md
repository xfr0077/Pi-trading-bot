# Pi Trading Bot

> 量化 DeFi 交易系统 — 基于 Lighter 主网 + Hyperliquid 备用  
> 由 [Pi 编码代理](https://pi.ai) 驱动开发和运维

## 架构

```
WebSocket / REST API
       ↓
  DataEngine ──→ SignalEngine ──→ RiskManager ──→ ExecutionEngine
       ↕              ↕                 ↕                 ↕
  订单簿数据      ML / OBI 策略    风控检查(Kelly)    Lighter / HL DEX
       ↕
    Redis / SQLite
```

## 核心策略

| 策略 | 说明 | 状态 |
|------|------|------|
| **OBI** | 订单簿失衡 (Order Book Imbalance) — 监测买卖盘力量对比 | ✅ 实盘 |
| **ML 模型** | ONNX 模型推理 — 基于特征的置信度评分 | ✅ 实盘 |

## 技术栈

- **执行引擎**: TypeScript (Node.js + gRPC)
- **策略/AI**: Python 3.12 (asyncio + ONNX)
- **数据**: Redis Streams + SQLite
- **DEX 连接**: Lighter SDK / Hyperliquid SDK
- **前端**: 单页 HTML Dashboard (零依赖)

## 快速开始

```bash
# 安装依赖
make install

# 启动服务
docker compose -f configs/docker-compose.yml up -d

# 启动 Dashboard
make dashboard-start

# 浏览器打开
make dashboard-open
```

## Dashboard

`http://<host>:8080/dashboard.html`

- 实时盈亏/持仓/信号/交易记录
- 交易记录按时间线模拟配对（正确合并开/平/加仓）
- 信号拒绝原因展示

## 部署

VPS 一键部署:
```bash
python tools/deploy_vps.py
```

## 项目结构

```
├── src/
│   ├── ts-engine/          # TypeScript 执行引擎
│   │   └── src/
│   │       ├── dex/        # DEX Adapter (PaperTrading, Lighter)
│   │       ├── risk-engine.ts    # 风控 (Kelly, ATR, 波动率)
│   │       ├── signal-router.ts  # 信号路由 + 订单管理
│   │       └── dashboard.ts      # HTTP API
│   └── python-ai/          # Python AI 服务
│       └── src/
│           ├── strategies/       # OBI 策略
│           ├── main.py           # ML 推理入口
│           └── signal_client.py  # gRPC 信号客户端
├── tools/
│   ├── dashboard_sma_obi.html    # 前端 Dashboard
│   ├── dash_server.py            # Dashboard 后端服务
│   └── optimization/            # 回测/参数优化
├── tests/
│   └── test_templates/          # 极端行情测试
└── docs/                        # 协议规则/知识库
```
