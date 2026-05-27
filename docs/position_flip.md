# 仓位翻转逻辑 (Position Flip)

## 修改时间
2026-05-27

## 修改文件
- src/ts-engine/src/types.ts — RiskCheckInput 增加 side 字段
- src/ts-engine/src/risk-engine.ts — 风控计算支持翻转
- src/ts-engine/src/signal-router.ts — 信号处理支持翻转

## 问题
当已有 LONG 仓位时，AI 发出 SHORT 信号（或反之），风控将 SHORT 视为"新加仓"。
信号逻辑上应该被理解为"平旧仓 + 开新仓"的翻转操作。

## 修改内容

### types.ts
currentPositions 增加 side 字段，让风控知道仓位方向。

### risk-engine.ts
翻转时旧仓位不计算在总敞口中（因为会被平掉）：
- isFlip = 已有仓位 && 方向相反
- effectiveRealSize = isFlip ? 0 : realSize
- totalExposure = currentShadow + effectiveRealSize + newSize

### signal-router.ts
检测到方向相反时（long → short 或 short → long），不再拒绝，
放行让 DEX 适配器处理翻转（先平旧仓，再开新仓）。

## 效果
- LONG + SHORT → DEX 自动平 LONG + 开 SHORT
- 风控仅计算新仓位的敞口
- 高置信度（70%+）的翻转信号不再被拒绝
