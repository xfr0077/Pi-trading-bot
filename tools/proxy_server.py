"""Dashboard 代理服务 — 端口 8080
同时提供 HTML 和 API 代理，避免跨域问题"""
import http.server
import urllib.request
import os

API_UPSTREAM = "http://127.0.0.1"  # TS Engine API 在端口 80
HTML_FILE = "/opt/trading-system/dashboard.html"

class ProxyHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/" or self.path == "/dashboard.html":
            # 返回 HTML
            if os.path.exists(HTML_FILE):
                with open(HTML_FILE, "rb") as f:
                    html = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html)
            else:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"dashboard.html not found")
        elif self.path.startswith("/api/"):
            # 代理到 TS Engine API
            upstream = f"{API_UPSTREAM}{self.path}"
            try:
                req = urllib.request.Request(upstream)
                resp = urllib.request.urlopen(req, timeout=5)
                data = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(data)
            except Exception as e:
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(f'{{"error":"proxy error: {str(e)}"}}'.encode())
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not found")
    
    def log_message(self, format, *args):
        pass  # 不打印日志

server = http.server.HTTPServer(("0.0.0.0", 8080), ProxyHandler)
server.serve_forever()
