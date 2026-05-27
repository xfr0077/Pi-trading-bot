"""轻量级 Dashboard 服务 — 端口 8080"""
from flask import Flask, send_file
app = Flask(__name__)

@app.route("/")
def index():
    return send_file("/opt/trading-system/dashboard.html")

app.run(host="0.0.0.0", port=8080)
