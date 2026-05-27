#!/bin/bash
# ============================================================
# OBI 策略数据分析
# 从 SQLite(Docker/本地) 导出成交 → 蒙特卡洛分析
# ============================================================
# 用法:
#   make obi-analyze              # 分析现有数据
#   make obi-watch                # 持续监控
# ============================================================

set -e

OUTPUT_DIR="reports"
WATCH_MODE=false
DOCKER_COMPOSE="docker compose -f configs/docker-compose.yml"

[ "$1" = "--watch" ] && WATCH_MODE=true
mkdir -p "$OUTPUT_DIR"

export_trades() {
    echo "=== 导出成交记录 ==="
    local count=0

    if $DOCKER_COMPOSE ps 2>/dev/null | grep -q ts-engine; then
        # Docker 容器
        $DOCKER_COMPOSE exec -T ts-engine sh -c '
            sqlite3 /data/trades.db "
                SELECT order_id, symbol, side, size, price, fee, pnl, timestamp
                FROM trade_history
                ORDER BY timestamp DESC;
            " -csv
        ' > "$OUTPUT_DIR/trades_raw.csv" 2>/dev/null

        $DOCKER_COMPOSE exec -T ts-engine sh -c '
            sqlite3 /data/trades.db "
                SELECT pnl, timestamp / 1000
                FROM trade_history
                WHERE pnl != '"'"'0'"'"'
                ORDER BY timestamp;
            " -csv
        ' > "$OUTPUT_DIR/trades_pnl.csv" 2>/dev/null
    fi

    count=$(wc -l < "$OUTPUT_DIR/trades_pnl.csv" 2>/dev/null || echo 0)
    count=$((count - 1))
    [ "$count" -lt 0 ] && count=0
    echo "   $count 笔成交"
    return $count
}

run_monte_carlo() {
    local file="$OUTPUT_DIR/trades_pnl.csv"
    [ ! -f "$file" ] && { echo "   无数据"; return; }
    local lines=$(wc -l < "$file")
    [ "$lines" -le 1 ] && { echo "   数据不足"; return; }

    echo "=== 蒙特卡洛模拟 (10,000 次) ==="
    python tools/optimization/monte_carlo.py \
        --trades "$file" \
        --simulations 10000 \
        --plot \
        --output "$OUTPUT_DIR/mc_report.json"
    echo "   报告: $OUTPUT_DIR/mc_report.json"
}

run_summary() {
    echo ""
    echo "=== 策略状态 ==="
    curl -s http://localhost:80/api/signal-stats 2>/dev/null | python -m json.tool 2>/dev/null \
        || echo "   (Dashboard 未运行)"
    echo ""
    echo "=== 最近成交 ==="
    head -5 "$OUTPUT_DIR/trades_raw.csv" 2>/dev/null | column -t -s, || echo "   无"
}

# Main
if $WATCH_MODE; then
    while true; do
        clear
        date
        export_trades
        run_summary
        sleep 60
    done
else
    export_trades
    [ $? -gt 0 ] && run_monte_carlo
    run_summary
fi
