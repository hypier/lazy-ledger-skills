#!/usr/bin/env python3
"""Local localhost server for the live ledger app."""
from __future__ import annotations

import json
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote_to_bytes, urlsplit

from ledger_core.adapters import commands


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent

WORKBENCH_ASSETS = {
    "/app/workbench.js": ("workbench.js", "text/javascript; charset=utf-8"),
    "/app/workbench.css": ("workbench.css", "text/css; charset=utf-8"),
}
WORKBENCH_HTML = """<!doctype html><html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>懒人记账</title><link rel="stylesheet" href="/app/workbench.css">
<script defer src="/app/workbench.js"></script></head>
<body><div id="ledger-workbench"><p>正在打开账本…</p></div>
<noscript>请启用 JavaScript 以使用交互账本。</noscript></body></html>"""
WORKBENCH_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
                    "form-action 'none'; frame-ancestors 'none'")


def _send(handler, status, payload=None, body=None, content_type="application/json; charset=utf-8", csp=None):
    if body is None:
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    if csp:
        handler.send_header("Content-Security-Policy", csp)
    handler.send_header("Content-Length", str(len(body)))
    try:
        handler.end_headers()
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):
        # Changing tabs can cancel an outstanding projection while it is being built.
        handler.close_connection = True


def _params(query):
    pairs = parse_qsl(query, strict_parsing=True, keep_blank_values=True, max_num_fields=12)
    if len(dict(pairs)) != len(pairs):
        commands.reject()
    return dict(pairs)


def make_handler(ledger_path):
    database = commands.isolated_db(ledger_path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # The request line can contain private query filters.
            pass

        def _local(self):
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return False
            port = self.server.server_port
            host = self.headers.get("Host")
            if host not in {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}:
                return False
            if any(len(self.headers.get_all(key, [])) > 1 for key in
                   ("Host", "Origin", "Sec-Fetch-Site", "Content-Length", "Content-Type", "X-Ledger-Options")):
                return False
            origin = self.headers.get("Origin")
            if origin != f"http://{host}" and (origin is not None or self.command != "GET"):
                return False
            return self.headers.get("Sec-Fetch-Site") in (None, "same-origin", "none")

        def _read(self, mime):
            if "Transfer-Encoding" in self.headers or self.headers.get_content_type() != mime:
                commands.reject()
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= commands.MAX_BODY_BYTES:
                commands.reject()
            raw = self.rfile.read(size)
            if len(raw) != size:
                commands.reject()
            return raw

        def _dispatch(self):
            if not self._local():
                return _send(self, 403, {"error": "forbidden_origin"})
            try:
                url = urlsplit(self.path)
                if url.scheme or url.netloc or url.fragment or not self.path.startswith("/"):
                    commands.reject("unsafe_path")
                path = url.path
                if self.command == "GET":
                    if path == "/api/query":
                        return _send(self, 200, commands.query_request(database, _params(url.query)))
                    if url.query:
                        commands.reject()
                    if path == "/api/session":
                        # Fixed metadata only. The HTTP client never provides SQL.
                        meta, = commands.read_sql(database, """
                            SELECT book_id, currency, tz, settings, default_account_id,
                                   COALESCE((SELECT MAX(revision) FROM operations),0) AS revision,
                                   (SELECT MIN(day) FROM transactions) AS first_day,
                                   (SELECT MAX(day) FROM (SELECT MAX(day) AS day FROM transactions
                                          UNION ALL SELECT MAX(recognized_on) FROM allocations)) AS last_day
                            FROM meta
                        """)
                        return _send(self, 200, meta)
                    if path in ("/", "/app", "/app/"):
                        return _send(self, 200, body=WORKBENCH_HTML.encode(), content_type="text/html; charset=utf-8",
                                     csp=WORKBENCH_POLICY)
                    if path in WORKBENCH_ASSETS:
                        asset, mime = WORKBENCH_ASSETS[path]
                        data = (SKILL_DIR / "assets" / "openui" / asset).read_bytes()
                        return _send(self, 200, body=data, content_type=mime)
                if self.command == "POST":
                    if path == "/api/write" and not url.query:
                        body = commands.decode(self._read("application/json"))
                        result = commands.write_request(database, body)
                        return _send(self, 400 if result["conflicts"] else 200, result)
                    if path == "/api/parse":
                        params = _params(url.query)
                        if set(params) != {"format", "provider"}:
                            commands.reject()
                        raw = self._read("application/octet-stream")
                        header = self.headers.get("X-Ledger-Options")
                        options = commands.decode(unquote_to_bytes(header)) if header is not None else None
                        return _send(self, 200, commands.parse_request(database, raw, options=options, **params))
                return _send(self, 404, {"error": "not_found"})
            except Exception as error:
                return _send(self, 400 if isinstance(error, ValueError) else 500, commands.failure(error))

        do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = _dispatch

    return Handler


def run_server(ledger_path, host="127.0.0.1", port=8765, block=True):
    if host not in {"127.0.0.1", "localhost", "::1"}:
        commands.reject("unsafe_path")

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if host == "::1" else socket.AF_INET

    address = "127.0.0.1" if host == "localhost" else host
    server = Server((address, port), make_handler(ledger_path))
    display_host = f"[{host}]" if host == "::1" else host
    print(json.dumps({"url": f"http://{display_host}:{server.server_port}/app"}), flush=True)
    if not block:
        import threading

        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
