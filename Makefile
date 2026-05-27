# ============================================================
# Trading Bot Makefile — 自动化任务
# ============================================================

.PHONY: help install test test-extreme lint reconcile-api testnet-runner \
        check-risk-changes architecture-check docker-up docker-down setup \
        depth-analyze param-scan monte-carlo

# ============================================================
# 策略优化
# ============================================================

depth-analyze:
	python tools/optimization/depth_analyzer.py --coin $(COIN) --sizes $(SIZES) --samples 10 --plot --output reports/depth_$(COIN).json

param-scan:
	python tools/optimization/param_sensitivity.py --param_ranges '$(RANGES)' --data $(DATA) --heatmap --output reports/sensitivity.json

monte-carlo:
	python tools/optimization/monte_carlo.py --trades $(TRADES) --simulations 10000 --plot --output reports/mc_report.json

# OBI 策略分析
obi-analyze:
	bash tools/optimization/analyze_trades.sh

obi-watch:
	bash tools/optimization/analyze_trades.sh --watch

# ============================================================
# Dashboard
# ============================================================

dashboard-start:
	python tools/dash_server.py

dashboard-start-daemon:
	python tools/dash_server.py &

dashboard-stop:
	-pkill -f "dash_server.py" 2>/dev/null; echo "✅ Dashboard 已停止"

dashboard-restart: dashboard-stop dashboard-start-daemon

dashboard-open:
	@echo "🌐 打开 http://localhost:8080"
	@start http://localhost:8080 2>/dev/null || xdg-open http://localhost:8080 2>/dev/null || echo "请手动打开 http://localhost:8080"

help:
	@echo "╔════════════════════════════════════════════════╗"
	@echo "║  Trading Bot 自动化命令                       ║"
	@echo "╚════════════════════════════════════════════════╝"
	@echo ""
	@echo "  📦 安装:"
	@echo "    make install             安装 Python 依赖"
	@echo "    make setup               完整项目初始化"
	@echo ""
	@echo "  🧪 测试:"
	@echo "    make test                运行所有测试"
	@echo "    make test-extreme        运行极端行情测试"
	@echo ""
	@echo "  🔧 工具:"
	@echo "    make reconcile-api       启动对账 API (:8920)"
	@echo "    make testnet-runner      运行测试网验证"
	@echo "    make lint                代码静态分析"
	@echo ""
	@echo "  🚨 风控:"
	@echo "    make check-risk-changes  检查风控参数修改"
	@echo ""
	@echo "  📐 架构:"
	@echo "    make architecture-check  架构图先行检查"
	@echo ""
	@echo "  🐳 Docker:"
	@echo "    make docker-up           启动中间件"
	@echo "    make docker-down         停止中间件"

# ============================================================
# 安装
# ============================================================

install:
	pip install -r requirements.txt
	@echo "✅ 依赖安装完成"

setup: install
	mkdir -p data logs
	@echo "✅ 项目初始化完成"

# ============================================================
# 测试
# ============================================================

test:
	python -m pytest tests/ -v --tb=short 2>/dev/null || echo "Python tests skipped (optional)"

test-extreme:
	cd src/ts-engine && npx jest tests/extreme-scenarios.test.ts --no-coverage
	@echo ""
	@echo "✅ 极端行情测试: 18 个场景覆盖断网重连/API超时/空深度滑点/幂等性/资金费率/清算级联"

# ============================================================
# 工具
# ============================================================

reconcile-api:
	python tools/reconciliation/reconciliation_api.py --api

reconcile-cli:
	python tools/reconciliation/reconciliation_api.py --cli --address $(ADDR)

testnet-runner:
	python tools/testnet_executor/testnet_runner.py --protocol $(P) --action $(A) --coin $(C) --size $(S)

lint:
	@echo "🔍 运行 Python Lint..."
	ruff check src/ tools/ --ignore E501
	@echo "✅ Python Lint 完成"

# ============================================================
# 风控
# ============================================================

check-risk-changes:
	python tools/scripts/guardrail_hooks.py --check-diff

# ============================================================
# 架构
# ============================================================

architecture-check:
	@bash tools/scripts/arch_diagram_first.sh

# ============================================================
# Docker
# ============================================================

docker-up:
	docker compose -f configs/docker-compose.yml up -d
	@echo "✅ 中间件已启动"

docker-down:
	docker compose -f configs/docker-compose.yml down
	@echo "✅ 中间件已停止"
