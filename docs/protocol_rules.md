# Protocol Rules & API Specification

> 重要：本文件是 Pi 交易系统的权威知识库。任何涉及 Hyperliquid 或 Lighter 的代码编写，必须严格遵循以下规则。严禁 LLM 凭空"杜撰"API 细节。

---

## 一、Hyperliquid 永续合约协议

### 1.1 网络端点

| 环境 | URL | 用途 |
|------|-----|------|
| **主网** | `https://api.hyperliquid.xyz` | 生产交易 |
| **测试网** | `https://api.hyperliquid-testnet.xyz` | 开发测试 |
| **本地** | `http://localhost:3001` | 本地开发 |
| **WebSocket** | `wss://api.hyperliquid.xyz/ws` | 实时行情 |

### 1.2 API 限频规则 (Critical)

- **POST /exchange**: 每个钱包地址每 **1 秒最多 10 次** 请求，超限返回 `429 Too Many Requests`
- **POST /info**: 每个 IP 每 **1 秒最多 300 次** 请求
- **WebSocket**: 连接建立后每 **50 秒** 发送一次 `{"method": "ping"}`，否则断开
- **scheduleCancel**: 每天最多触发 **10 次**，在 00:00 UTC 重置计数

> 🔴 **红线**：下单操作超频会被限流，所有下单必须实现退避重试 (exponential backoff)

### 1.3 EIP-712 签名机制 (Critical)

Hyperliquid 所有交易操作使用 **EIP-712 类型化数据签名**，结构如下：

#### L1 Action 签名（下单/取消/修改杠杆）

```
Domain:
  name: "Exchange"
  version: "1"
  chainId: 1337
  verifyingContract: "0x0000000000000000000000000000000000000000"

Types - "Agent":
  source: string    ("a" = 主网, "b" = 测试网)
  connectionId: bytes32

签名流程:
  1. msgpack.packb(action)  → 序列化 Action
  2. 拼接 nonce (8字节大端)
  3. 拼接 vaultAddress (1字节标记 + 20字节地址)
  4. 拼接 expiresAfter (1字节标记 + 8字节)
  5. keccak256 → connectionId
  6. 构造 Agent 类型消息 → EIP-712 签名 → {r, s, v}
```

#### User Signed Action 签名（转账/提现）

```
Domain:
  name: "HyperliquidSignTransaction"
  version: "1"
  chainId: 0x66eee  (421614)
  verifyingContract: "0x0000000000000000000000000000000000000000"

不同交易类型的 primaryType:
  - USD转账: "HyperliquidTransaction:UsdSend"
  - Spot转账: "HyperliquidTransaction:SpotSend"  
  - 提现: "HyperliquidTransaction:Withdraw"
  - USD类别转账: "HyperliquidTransaction:UsdClassTransfer"
  - 代理授权: "HyperliquidTransaction:ApproveAgent"
  - 多签: "HyperliquidTransaction:SendMultiSig"
```

> 🔴 **红线**：`hyperliquidChain` 字段会自动填入 "Mainnet" 或 "Testnet"，`signatureChainId` 固定为 `0x66eee`

### 1.4 订单类型

| 类型 | Time-in-Force | 说明 |
|------|---------------|------|
| Limit GTC | `"limit": {"tif": "Gtc"}` | 一直有效直到成交或取消 |
| Limit IoC | `"limit": {"tif": "Ioc"}` | 立即成交或取消（市价单用此实现） |
| Limit Alo | `"limit": {"tif": "Alo"}` | 仅做 Maker，不成交则挂单 |
| Trigger | `"trigger": {"triggerPx": ..., "isMarket": bool, "tpsl": "tp"\|"sl"}` | 止盈/止损触发单 |

#### 市价单实现

Hyperliquid **没有原生市价单**。市价单通过 `limit_px` 设为**激进价格** + `tif: "Ioc"` 实现。SDK 中 `market_open()` 的默认滑点为 **5%**。

```python
# 等价实现
order_type = {"limit": {"tif": "Ioc"}}
# limit_px = mark_price * (1 + slippage) for buy
# limit_px = mark_price * (1 - slippage) for sell
```

### 1.5 价格精度规则

- 价格统一用**字符串**传输，保留 **8 位小数**
- `float_to_wire()`: 用 `Decimal` 规范化，舍入误差超过 `1e-12` 则抛异常
- `float_to_usd_int()`: USD 金额用 **6 位小数精度** (`x * 10^6`)
- `float_to_int_for_hashing()`: 通用价格用 **8 位小数精度** (`x * 10^8`)
- Spot 资产 szDecimals 固定从 `spot_meta` 获取
- Perp 资产 szDecimals 从 `meta["universe"]` 获取

### 1.6 订单簿维护

**WebSocket 推送类型**:
- `l2Book`: 全量 Level2 快照，包含 `levels[0]`(asks) 和 `levels[1]`(bids)，每个 Level 有 `{px, sz, n}`(价格、数量、订单数)
- `bbo`: 最优买卖价，`bbo: [best_bid_level, best_ask_level]`
- `trades`: 逐笔成交，包含 `{coin, side, px, sz, hash, time}`
- `allMids`: 所有币种的最新中间价

**订阅标识符**:
```
l2Book:{coin}.lower()
trades:{coin}.lower()  
candle:{coin}.lower(),{interval}
bbo:{coin}.lower()
activeAssetCtx:{coin}.lower()
```

> 🔴 **红线**：WebSocket 连接可能会断开，必须实现自动重连 + 重订阅 + 快照校验

### 1.7 交易对映射

- `name_to_coin`: 将用户可读名称 (如 "BTC") 映射到系统内部名称
- `coin_to_asset`: 将币种名映射到 asset ID（Perp 从 0 开始，Spot 从 10000 开始，Builder DEX 从 110000 开始）
- 每个 asset 有 `szDecimals` (数量精度)

### 1.8 其他关键 API

| Info 类型 | 描述 | 频率 |
|-----------|------|------|
| `clearinghouseState` | 用户持仓/保证金 | 策略启动+每 tick |
| `allMids` | 所有币种中间价 | 每 tick |
| `metaAndAssetCtxs` | 市场元数据+资金费率 | 每分钟 |
| `l2Book` | L2 订单簿快照 | 下单前 |
| `orderStatus` | 查询订单状态 | 下单后确认 |
| `userFills` | 成交记录 | 订单成交后 |
| `fundingHistory` | 资金费率历史 | 策略引擎 |
| `userRateLimit` | 查看自己的限频状态 | DEBUG |

### 1.9 资金费率

- 每 **1 小时** 结算一次
- 通过 `funding_history()` 查询历史费率
- 通过 `metaAndAssetCtxs()` 获取当前资金费率（返回字段中的 `funding`）

---

## 二、Lighter DEX 协议

### 2.1 网络端点

| 环境 | URL | 用途 |
|------|-----|------|
| **主网** | `https://mainnet.zklighter.elliot.ai` | 生产交易 |
| **API 文档** | `https://apidocs.lighter.xyz` | API 参考 |

### 2.2 订单簿架构（与 AMM 的核心区别）

Lighter 是 **纯订单簿模型 DEX**，采用 **ZK-SNARKs 驱动的可验证撮合引擎**。

核心特性：
- **Price-Time Priority**: 价格优先 → 时间优先
- **存证证明**: 每一笔撮合都通过 SNARK 生成密码学证明
- **无需做市商池**: 纯链下订单簿 + 链上状态根

撮合流程：
1. Taker 下单 → 系统找到最优对手方
2. 同价格级别用最早挂单的 Maker
3. 以 Maker 的价格成交
4. 产生 ZK 证明 → 批量提交至 Ethereum

**与 AMM 的关键差异**:
| 特性 | Lighter (订单簿) | 传统 AMM (Uniswap) |
|------|-----------------|-------------------|
| 定价 | 买卖双方挂单 | 恒定乘积公式 |
| 流动性来源 | 做市商/用户 | LP 资金池 |
| 滑点 | 取决于订单簿深度 | 取决于池子大小 |
| 可验证性 | ZK-SNARKs 证明 | 链上执行 |

### 2.3 订单类型

| 类型 | 说明 | 特殊选项 |
|------|------|---------|
| Market | 立即按市场价成交 | Reduce-Only, 可设均价限制 |
| Limit | 指定价格挂单 | Post-Only, Reduce-Only, GTT, IoC |
| SL/TP | 止损/止盈触发单 | Reduce-Only, GTT, Limit 变体 |
| TWAP | 时间加权平均价格 | 每 30 秒拆分子订单, Reduce-Only |

**Order Margin 机制**:
- 每个限价单消耗 Order Margin，防止不可执行的订单堆积
- Order Margin 计算考虑：订单价值、杠杆、是否同向
- Order Margin **不影响**持仓保证金和清算

**Fat Finger 检查**:
- Ask 订单价格 >= `max(MarkPrice, bestBid) × 0.95`
- Bid 订单价格 <= `min(MarkPrice, bestAsk) × 1.05`
- SL/TP 限价单用 TriggerPrice 代替 MarkPrice

### 2.4 杠杆与保证金

**三层保证金体系**:
| 等级 | 条件 | 行为 |
|------|------|------|
| 健康 | AV >= IMR | 可自由操作 |
| 预清算 | IMR > AV >= MMR | 只可减仓 |
| 部分清算 | MMR > AV > CMR | 取消订单 → 零价格 IoC 平仓 |
| 全额清算 | CMR > AV | LLP 接管仓位 |
| ADL | 破产+LLP不足 | 自动去杠杆 |

**关键公式**:
- `zeroPrice_long = markPrice × (1 - M_i × TAV / MMR)`
- `zeroPrice_short = markPrice × (1 + M_i × TAV / MMR)`

### 2.5 链上美股/原油指数 (RWA) 定价

#### 美股指数 (US100 / US500 等)
- **数据源**: PythLazer 期货价格 (如 NMM6 对应 US100)
- **交易时间**: 23/5（跟踪传统期货市场）
- **收盘后**: 用内部定价
- **基差调整**: 每日采样期货→现货的 premium，用 **BPs/day** 斜率调整
- **合约换月**: 周五收盘统一切换
- **端点**: `GET /api/v1/syntheticSpotInfo?symbol=US100`

```
/syntheticSpotInfo 返回:
{
  "symbol": "NMM6",
  "source": "pythlazer",
  "expiry_time_ms": 1781812800000,
  "spot_close_ms": 1779134400000,
  "bps_per_day": 1.0464340212413688
}

价格公式:
  IndexPrice = pythPrice / ((1 + BPsPerDay/10^4) × (expiryTime - now) / 86400000)
```

#### 原油/商品指数
- 同样基于期货价格 + 基差调整
- PythLazer 作为主要预言机

### 2.6 滑点特性 (RWA 特有)

| 资产类型 | 典型滑点 | 说明 |
|----------|---------|------|
| BTC/ETH | 0.01-0.05% | 流动性最好 |
| 主流山寨 | 0.05-0.2% | 中等流动性 |
| 美股指数 | 0.1-0.5% | 非交易时段滑点增大 |
| 原油 | 0.2-1.0% | 受期货到期日影响 |
| 外汇 | 0.05-0.3% | 取决于具体货币对 |
| 小众币 | 1-5%+ | 流动性极差 |

> 🔴 **红线**：RWA 资产在传统市场休市期间（周末/节假日）滑点会显著放大，策略需做特殊处理

### 2.7 API 密钥与签名

- 每个账户最多 **256 个 API 密钥**
- 通过连接以太坊钱包注册主账户 → 签名消息关联地址
- 可创建多个 **Sub-Account** 关联同一钱包

### 2.8 公平价格标记 (Lighter)

Mark Price 是清算和盈亏计算的核心基准，通过三层计算得出：

```
Impact Notional = 500 USDC / IMR
Impact Bid = 卖出 Impact Notional 的平均成交价
Impact Ask = 买入 Impact Notional 的平均成交价
Impact Price = (Impact Bid + Impact Ask) / 2

price1 = IndexPrice + EMA_8min(clamp(ImpactPrice - IndexPrice, ±0.5%))
price2 = median(CEX mark prices)

Mark Price = median(ImpactPrice, price1, price2)
```

> Mark Price 的 EMA + 0.5% 上限机制防止了订单簿操纵

### 2.9 资金费率 (Lighter)

- 每小时结算一次
- 每分钟随机采样一次 premium
- Premium = (ImpactBid - Index 的正部 - ImpactAsk + Index 的正部) / Index
- 每小时取 60 个 premium 的 TWAP
- 最终费率公式: `fundingRate = clamp(premium + clamp(0.01% - premium, -0.05%, +0.05%), -4%, +4%) / 8`
- 当 premium 在 ±0.05% 以内时，资金费率默认为 0.01%/8h
- 最大资金费率: 4% 每 8 小时 = 0.5%/h

### 2.10 RWA 定价过渡机制

当预言机数据过时时，价格从外部预言机逐步过渡到内部定价：

- `w_oracle(t) = w_oracle(t-1) × e^(-Δt/τ)`
- τ_mark = 1 分钟
- τ_index = 1 分钟
- 外部价格恢复时**瞬间**切回

**内部定价**:
- EMA 平滑: `EMA_t = α × P_t + (1-α) × EMA_t-1`
- α = 1 - e^(-Δt/τ)
- Index 的 τ = 30 分钟
- Mark 的 τ = 2 分钟
- 内部价格限制在 `[P_oracle × (1-1/L), P_oracle × (1+1/L)]`

### 2.11 清算机制 (Lighter)

- **清算定价**: 零价格（Zero Price）机制，确保清算不恶化账户健康
- **LLP (流动性提供者保险基金)**: 承接全额清算的仓位
- **ADL**: 按杠杆率+未实现盈亏排序，选择反向持仓的对手方
- **隔离保证金**: Isolated 模式下视为独立账户

---

## 三、通用规则

### 3.1 私钥管理 (致命红线)

- ❌ **绝对禁止**在代码中硬编码私钥
- ✅ 必须通过环境变量注入: `HYPERLIQUID_PRIVATE_KEY`, `LIGHTER_PRIVATE_KEY`
- ✅ 推荐使用加密 Vault (HashiCorp Vault / AWS Secrets Manager)
- ✅ 私钥只允许在内存中存在，用完立即清零

### 3.2 幂等性设计 (致命红线)

- 每个订单必须包含 `client_order_id` / `cloid`，用于去重
- `cloid` 生成规则: `uuid4().hex` 或 `timestamp + random_nonce`
- 网络超时重试必须检查订单是否已成交，**严禁重复开仓**

### 3.3 精度计算 (致命红线)

- **禁止**使用 `float`/`double` 进行资金运算
- Python 使用 `Decimal`
- Rust 使用 `rust_decimal`
- 价格序列化统一用 **8 位小数字符串**

### 3.4 异常处理

- 遇到未预期的 API 报错、深度异常、余额对不上 → 触发 `Kill Switch`
- 不允许"尝试修复继续跑"
- Kill Switch 触发后：全部撤单 → 平仓 → 断开连接 → 日志报警

---

## 四、参考资料

- Hyperliquid SDK: `https://github.com/hyperliquid-dex/hyperliquid-python-sdk`
- Hyperliquid 测试网: `https://app.hyperliquid-testnet.xyz`
- Lighter 官网: `https://lighter.xyz`
- Lighter 文档: `https://docs.lighter.xyz`
- Lighter API: `https://apidocs.lighter.xyz`
- Lighter 白皮书: `https://assets.lighter.xyz/whitepaper.pdf`
