"""Loopback-only, token-authenticated application and its local lifecycle."""
from __future__ import annotations

import hmac
import json
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, build_opener, ProxyHandler

from ledger_core.services import profile, proposals, web_app
from ledger_core.storage import repository
from ledger_core.storage.documents import atomic_write_json, ledger_lock, read_json

ASSETS = Path(__file__).resolve().parent.parent / "assets" / "app"
MAX_BODY = 32_768


def session_path(path):
    return profile.runtime_dir(path) / "work" / "web-session.json"


def request_session(session, route="session", *, stop=False):
    # Session files are local hints, never arbitrary network destinations.
    port = session.get("port")
    if type(port) is not int or not 0 < port < 65536 or not isinstance(session.get("token"), str):
        raise ValueError("Invalid local application session")
    request = Request(f"http://127.0.0.1:{port}/api/{route}", data=b"{}" if stop else None,
                      headers={"X-Ledger-Token": session["token"], "Content-Type": "application/json"})
    with build_opener(ProxyHandler({})).open(request, timeout=2) as response:
        return json.load(response)


def status(path):
    target = session_path(path)
    if not target.exists():
        return {"state": "stopped"}
    try:
        session = read_json(target)
        health = request_session(session)
        if health.get("ledger") != str(Path(path).resolve()):
            return {"state": "stopped"}
        return {"state": "running", "url": session["url"], "ledger": health["ledger"]}
    except (OSError, URLError, ValueError, KeyError):
        return {"state": "stopped"}


class AppServer(ThreadingHTTPServer):
    daemon_threads = False  # Finish in-flight core writes before closing.
    allow_reuse_address = True

    def server_close(self):
        super().server_close()
        if not hasattr(self, "ledger_path"):
            return  # Binding may fail before a session is created.
        target = session_path(self.ledger_path)
        with ledger_lock(target):
            if target.exists() and read_json(target).get("token") == self.token:
                target.unlink()


def handler_class():
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *_args):
            pass  # No transaction data, capability URLs or tokens in access logs.

        def send(self, status_code, payload, content_type="application/json; charset=utf-8"):
            body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status_code)
            for key, value in {
                "Content-Type": content_type, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            }.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def allowed(self, *, private=False):
            authority = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != authority:
                self.send(403, {"error": "forbidden_host", "message": "请使用启动命令给出的本机地址。"})
                return False
            origin = self.headers.get("Origin")
            if (origin and origin != "http://" + authority) or self.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin"):
                self.send(403, {"error": "forbidden_origin", "message": "不允许来自其他网页的访问。"})
                return False
            if private and not hmac.compare_digest(self.headers.get("X-Ledger-Token", "").encode(), self.server.token.encode()):
                self.send(401, {"error": "unauthorized", "message": "连接已失效，请通过 app 命令重新打开网站。"})
                return False
            return True

        def do_GET(self):
            parsed = urlsplit(self.path)
            if not self.allowed(private=parsed.path.startswith("/api/")):
                return
            try:
                if parsed.path == "/api/session":
                    self.send(200, {"ledger": str(self.server.ledger_path)})
                elif parsed.path == "/api/health":
                    ledger = repository.load(self.server.ledger_path, create=False)
                    self.send(200, {"ledger": str(self.server.ledger_path), "context": proposals.context_token(ledger)})
                elif parsed.path == "/api/state":
                    query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
                    self.send(200, web_app.snapshot(self.server.ledger_path, query))
                elif parsed.path in {"/", "/app.js", "/app.css"}:
                    name, mime = {"/": ("index.html", "text/html; charset=utf-8"),
                                  "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                                  "/app.css": ("app.css", "text/css; charset=utf-8")}[parsed.path]
                    self.send(200, (ASSETS / name).read_bytes(), mime)
                else:
                    self.send(404, {"error": "not_found", "message": "页面不存在。"})
            except (ValueError, SystemExit, OSError) as exc:
                self.error(exc)

        def error(self, exc):
            self.send(getattr(exc, "status", 400), {"error": getattr(exc, "code", "invalid_request"),
                      "message": str(exc) or "请求未完成，请检查输入。"})

        def do_POST(self):
            if not self.allowed(private=True):
                return
            try:
                if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                    raise web_app.AppError("content_type", "需要 JSON 请求。", 415)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise web_app.AppError("invalid_body", "请求长度不正确。") from exc
                if not 0 < length <= MAX_BODY or self.headers.get("Transfer-Encoding"):
                    raise web_app.AppError("invalid_body", "请求大小不正确。", 413)
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise web_app.AppError("invalid_body", "请求必须为对象。")
                if self.path == "/api/mutate":
                    result = web_app.mutate(self.server.ledger_path, body)
                    from ledger_core.services.history import flush_auto_sync
                    try:
                        result["sync"] = flush_auto_sync(self.server.ledger_path)
                    except (ValueError, OSError):
                        result["sync"] = {"state": "pending"}
                    self.send(200, result)
                elif self.path == "/api/stop":
                    self.send(200, {"state": "stopped"})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                else:
                    self.send(404, {"error": "not_found", "message": "操作不存在。"})
            except (ValueError, SystemExit, OSError) as exc:
                self.error(exc)

    return Handler


def start(path, *, port=0):
    path = Path(path).resolve()
    if not 0 <= port < 65536:
        raise ValueError("Port must be between 0 and 65535")
    # Never initialize a ledger, choose history mode, or migrate it implicitly.
    repository.load(path, create=False)
    if not web_app.capabilities()["available"]:
        raise ValueError("Application assets are missing; reinstall the complete skill")
    target = session_path(path)
    with ledger_lock(target):
        current = status(path)
        if current["state"] == "running":
            return None, {**current, "reused": True}
        server = AppServer(("127.0.0.1", port), handler_class())
        server.ledger_path, server.token = path, secrets.token_urlsafe(32)
        url = f"http://127.0.0.1:{server.server_port}/#token={server.token}"
        try:
            atomic_write_json(target, {"port": server.server_port, "token": server.token, "url": url})
        except BaseException:
            server.server_close()
            raise
        return server, {"state": "running", "url": url, "ledger": str(path), "reused": False}


def dispatch(args):
    try:
        if args.action == "status":
            print(json.dumps(status(args.ledger), ensure_ascii=False))
            return
        if args.action == "stop":
            if status(args.ledger)["state"] == "running":
                request_session(read_json(session_path(args.ledger)), "stop", stop=True)
            print(json.dumps({"state": "stopped"}))
            return
        server, result = start(args.ledger, port=args.port)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if args.open:
            webbrowser.open(result["url"])
        if server:
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc
