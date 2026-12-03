"""Authenticated loopback HTTP API. One-time tickets bind execution to a preview."""

import hmac
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files

from . import __version__
from .protocol import decode, instructions, parse_request


class RequestError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class DeskServer(ThreadingHTTPServer):
    # Let an approved command finish or reach its timeout when the user closes the Desk.
    daemon_threads = False
    ttl = 300
    max_pending = 12

    def __init__(self, engine, root, tasks, port=0):
        self.engine = engine
        self.token = secrets.token_urlsafe(32)
        self.session_info = {"workspace": str(root), "tasks": sorted(tasks),
                             "version": __version__, "prompt": instructions(tasks)}
        self.pending = {}
        self.work_lock = threading.Lock()
        static = files("localdesk").joinpath("static")
        self.assets = {}
        for route, name, mime in (("/", "index.html", "text/html"),
                                  ("/app.js", "app.js", "text/javascript"),
                                  ("/style.css", "style.css", "text/css")):
            self.assets[route] = (static.joinpath(name).read_bytes(), mime + "; charset=utf-8")
        super().__init__(("127.0.0.1", port), DeskHandler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.authority

    def dispatch(self, route, body):
        shapes = {"/api/session": set(), "/api/preview": {"text"},
                  "/api/cancel": {"id"}, "/api/execute": {"id"}}
        if route not in shapes:
            raise RequestError(404, "未知接口。")
        if not isinstance(body, dict) or set(body) != shapes[route]:
            raise RequestError(400, "请求字段不正确。")
        if route == "/api/session":
            return self.session_info
        # Serialize local operations so two Desk tabs cannot interleave approved writes.
        with self.work_lock:
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            if route == "/api/preview":
                request = parse_request(body["text"])
                if len(self.pending) >= self.max_pending:
                    raise RequestError(429, "待确认请求过多，请取消已有预览或等待五分钟。")
                public, state = self.engine.preview(request)
                ticket = secrets.token_urlsafe(24)
                self.pending[ticket] = (time.monotonic() + self.ttl, state, request["tool"])
                return {**public, "id": ticket, "tool": request["tool"]}
            ticket = body["id"]
            if not isinstance(ticket, str) or ticket not in self.pending:
                raise RequestError(409, "预览已过期、已取消或已执行，请重新预览。")
            _, state, tool = self.pending.pop(ticket)
            if route == "/api/cancel":
                return {"ok": True}
            return {"result": {"tool": tool, **self.engine.execute(state)}}


class DeskHandler(BaseHTTPRequestHandler):
    server_version = "GeminiLocalDesk"

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, fmt, *args):
        # Do not persist paths, prompts, or decisions.
        pass

    def reply(self, status, data, mime="application/json; charset=utf-8"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=True).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                         "style-src 'self'; connect-src 'self'; img-src 'self' data:; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") != self.server.authority:
            self.reply(403, {"error": "仅允许指定的本机地址。"})
        elif self.path in self.server.assets:
            self.reply(200, *self.server.assets[self.path])
        else:
            self.reply(404, {"error": "找不到这个页面。"})

    def do_POST(self):
        try:
            body = self.read_authenticated_body()
            payload = self.server.dispatch(self.path, body)
        except RequestError as exc:
            self.reply(exc.status, {"error": str(exc)})
        except (ValueError, OSError) as exc:
            self.reply(400, {"error": str(exc)})
        else:
            self.reply(200, payload)

    def read_authenticated_body(self):
        if (self.headers.get("Host") != self.server.authority
                or self.headers.get("Origin") != self.server.origin):
            raise RequestError(403, "请在本机工作台操作。")
        token = self.headers.get("X-Desk-Token", "")
        if not token.isascii() or not hmac.compare_digest(token, self.server.token):
            raise RequestError(403, "连接已失效，请从终端重新打开完整地址。")
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "请求需要 application/json。")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError as exc:
            raise RequestError(411, "请求缺少有效长度。") from exc
        if not 1 <= size <= 1024 * 1024:
            raise RequestError(413, "请求大小必须介于 1 字节与 1 MiB 之间。")
        return decode(self.rfile.read(size).decode("utf-8"))
