"""
📊 Trading Bot Dashboard 服务 — 端口 8080
=========================================
既提供前端 HTML，也提供模拟/代理 API 数据。
当 TS Engine API (8000) 可用时自动转发，否则返回模拟数据便于开发。
"""
import os
import json
import time
import random
import threading
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError

from flask import Flask, jsonify, request, send_file

app = Flask(__name__, static_folder=None)

# ── 配置 ──────────────────────────────────────────────
DASHBOARD_DIR = Path(__file__).parent.resolve()
DASHBOARD_HTML = DASHBOARD_DIR / "dashboard_sma_obi.html"
TS_API_UPSTREAM = os.environ.get("TS_API_URL", "http://127.0.0.1:8000")
API_TIMEOUT = 3  # 秒

# ── 缓存 ──────────────────────────────────────────────
_cache = {}
_cache_lock = threading.Lock()
CACHE_TTL = 3  # 秒


def _proxy_or_mock(path):
    """尝试从 TS Engine 获取数据，失败则返回模拟数据"""
    cached = _cache.get(path)
    if cached and time.time() - cached["ts"] < CACHE_TTL:
        return cached["data"]

    url = f"{TS_API_UPSTREAM}{path}"
    try:
        req = Request(url, headers={"Accept": "application/json"})
        resp = urlopen(req, timeout=API_TIMEOUT)
        data = json.loads(resp.read().decode())
        with _cache_lock:
            _cache[path] = {"data": data, "ts": time.time()}
        return data
    except (URLError, json.JSONDecodeError, ConnectionRefusedError):
        return None


# ══════════════════════════════════════════════════════
#  模拟数据生成（仅当上游不可用时）
# ══════════════════════════════════════════════════════

def _mock_summary():
    tp = round(random.uniform(-50, 150), 2)
    unrealized = round(random.uniform(-20, 40), 2)
    today_pnl = round(random.uniform(-15, 35), 2)
    total_trades = random.randint(20, 80)
    wins = random.randint(int(total_trades * 0.3), int(total_trades * 0.7))
    return {
        "totalPnlInclUnrealized": tp,
        "totalPnl": round(tp - unrealized, 2),
        "unrealizedPnl": unrealized,
        "todayPnl": today_pnl,
        "todayTrades": random.randint(1, 8),
        "openPositions": random.randint(0, 4),
        "balance": round(random.uniform(500, 3000), 2),
        "winRate": round(wins / total_trades * 100, 1) if total_trades else 0,
        "totalTrades": total_trades,
        "profitRatio": round(random.uniform(0.8, 2.5), 2),
    }


def _mock_signals(limit=50):
    coins = ["BTC", "ETH", "SOL", "ARB", "OP", "LINK", "AVAX", "MATIC"]
    actions = ["long", "short"]
    signals = []
    now = int(time.time() * 1000)
    for i in range(min(limit, 30)):
        is_sma = random.random() < 0.5
        ts = now - random.randint(0, 86400000)
        action = random.choice(actions)
        signals.append({
            "signalId": f"{'sma' if is_sma else 'orderbook'}_{i}_{ts}",
            "timestamp": ts,
            "symbol": random.choice(coins),
            "action": action,
            "confidence": round(random.uniform(40, 95), 1),
            "signalPrice": round(random.uniform(100, 70000), 2),
            "accepted": random.random() < 0.6,
        })
    return signals


def _mock_positions():
    coins = ["ETH", "SOL", "ARB"]
    sides = ["long", "short"]
    positions = []
    for c in coins:
        if random.random() < 0.5:
            continue
        side = random.choice(sides)
        entry = round(random.uniform(100, 4000), 2)
        mark = round(entry * (1 + random.uniform(-0.05, 0.05)), 2)
        size = round(random.uniform(0.1, 5), 3)
        positions.append({
            "symbol": c,
            "side": side,
            "size": size,
            "entryPrice": entry,
            "markPrice": mark,
            "currentPrice": mark,
            "unrealizedPnl": round((mark - entry) * size * (1 if side == "long" else -1), 4),
        })
    return {"positions": positions}


def _mock_trades(limit=200):
    coins = ["BTC", "ETH", "SOL", "ARB", "OP", "LINK", "AVAX", "MATIC"]
    sides = ["long", "short"]
    now = int(time.time() * 1000)
    trades = []
    for i in range(min(limit, random.randint(15, 40))):
        is_long = random.random() < 0.5
        side = "long" if is_long else "short"
        entry = round(random.uniform(100, 70000), 2)
        # 盈亏概率 ~55% 赢
        won = random.random() < 0.55
        exit_price = round(
            entry * (1 + random.uniform(0.002, 0.05) * (1 if (is_long == won) else -1)), 2
        )
        pnl = round((exit_price - entry) * (1 if is_long else -1), 4)
        fee = round(abs(pnl) * random.uniform(0.001, 0.005), 4)
        slippage = round(random.uniform(0.1, 3.0), 1)
        trades.append({
            "timestamp": now - random.randint(0, 7 * 86400000),
            "symbol": random.choice(coins),
            "side": side,
            "size": round(random.uniform(0.01, 3), 3),
            "entryPrice": entry,
            "price": entry,
            "exitPrice": exit_price,
            "pnl": pnl,
            "fee": fee,
            "slippageBps": slippage,
        })
    trades.sort(key=lambda t: t["timestamp"], reverse=True)
    return trades


def _mock_data(path):
    """返回模拟数据"""
    if path == "/api/summary":
        return _mock_summary()
    elif path.startswith("/api/signals"):
        limit = request.args.get("limit", 50, type=int)
        return _mock_signals(limit)
    elif path == "/api/positions":
        return _mock_positions()
    elif path.startswith("/api/trades"):
        limit = request.args.get("limit", 200, type=int)
        return _mock_trades(limit)
    return None


# ══════════════════════════════════════════════════════
#  路由
# ══════════════════════════════════════════════════════

@app.route("/")
def index():
    if DASHBOARD_HTML.exists():
        return send_file(str(DASHBOARD_HTML))
    return "Dashboard HTML not found", 404


@app.route("/api/summary")
def api_summary():
    data = _proxy_or_mock("/api/summary")
    if data is None:
        data = _mock_data("/api/summary")
    return jsonify(data)


@app.route("/api/signals")
def api_signals():
    path = f"/api/signals?{request.query_string.decode()}" if request.query_string else "/api/signals"
    data = _proxy_or_mock(path)
    if data is None:
        data = _mock_data("/api/signals")
    return jsonify(data)


@app.route("/api/positions")
def api_positions():
    data = _proxy_or_mock("/api/positions")
    if data is None:
        data = _mock_data("/api/positions")
    return jsonify(data)


@app.route("/api/trades")
def api_trades():
    path = f"/api/trades?{request.query_string.decode()}" if request.query_string else "/api/trades"
    data = _proxy_or_mock(path)
    if data is None:
        data = _mock_data("/api/trades")
    return jsonify(data)


# ══════════════════════════════════════════════════════
#  启动
# ══════════════════════════════════════════════════════

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    debug = os.environ.get("DEBUG", "").lower() in ("1", "true", "yes")

    print(f"╔══════════════════════════════════════════╗")
    print(f"║  📊 Trading Bot Dashboard               ║")
    print(f"║  http://localhost:{port}                  ║")
    print(f"║  上游: {TS_API_UPSTREAM}                ║")
    print(f"╚══════════════════════════════════════════╝")

    app.run(host="0.0.0.0", port=port, debug=debug)
