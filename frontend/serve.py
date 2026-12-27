"""前端静态文件服务（强制 UTF-8 编码，解决 Windows 中文乱码）"""
import http.server
import mimetypes
import socketserver
import os

PORT = 5500

# 预注册需要带 charset 的 MIME 类型
MIME_WITH_CHARSET = {
    ".html": "text/html; charset=utf-8",
    ".htm":  "text/html; charset=utf-8",
    ".css":  "text/css; charset=utf-8",
    ".js":   "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".txt":  "text/plain; charset=utf-8",
}


class UTF8Handler(http.server.SimpleHTTPRequestHandler):
    def guess_type(self, path):
        ext = os.path.splitext(path)[1].lower()
        if ext in MIME_WITH_CHARSET:
            return MIME_WITH_CHARSET[ext]
        mimetype, _ = mimetypes.guess_type(path)
        if mimetype and ('text/' in mimetype or 'javascript' in mimetype or 'json' in mimetype):
            if 'charset' not in mimetype.lower():
                mimetype = f"{mimetype}; charset=utf-8"
        return mimetype or "application/octet-stream"

    def end_headers(self):
        # 禁用浏览器缓存：避免修改前端的 html/css/js 后仍加载旧文件
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()


os.chdir(os.path.dirname(os.path.abspath(__file__)))

# 允许端口复用（之前的进程残留 TIME_WAIT 时也能启动）
socketserver.TCPServer.allow_reuse_address = True

with socketserver.TCPServer(("127.0.0.1", PORT), UTF8Handler) as httpd:
    print(f"前端服务启动: http://127.0.0.1:{PORT}  (UTF-8 强制)")
    httpd.serve_forever()
