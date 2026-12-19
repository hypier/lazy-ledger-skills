#!/usr/bin/env python3
"""Local localhost server for the live ledger app."""
from __future__ import annotations

import json
import socket
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from ledger_core.services import business, common, presentation


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent



MAX_BODY_BYTES = 5_000_000
WORKBENCH_ASSETS = {
    "/app/workbench.js": ("workbench.js", "text/javascript; charset=utf-8"),
    "/app/workbench.css": ("workbench.css", "text/css; charset=utf-8"),
}
WORKBENCH_ANALYSIS = {"/api/workbench/checkup", "/api/workbench/group", "/api/workbench/month-check"}
WORKBENCH_HTML = """<!doctype html><html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>懒人记账</title><link rel="stylesheet" href="/app/workbench.css">
<script defer src="/app/workbench.js"></script></head>
<body><div id="ledger-workbench"><p>正在打开账本…</p></div>
<noscript>请启用 JavaScript 以使用交互账本。</noscript></body></html>"""
WORKBENCH_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
                    "form-action 'none'; frame-ancestors 'none'")
BUSINESS_GET = {"/api/" + action.replace("_", "-"): action for action in
                ("accounts", "transactions", "work_funds", "checkup", "month_check", "overview", "todos", "rules", "bill", "habits")}
BUSINESS_GET.update({"/api/view": "workbench", "/api/workbench": "workbench"})
BUSINESS_POST = {"/api/record": "record", "/api/record/resume": "resume", "/api/undo": "undo",
                 "/api/record/preview": "preview", "/api/group": "group", "/api/import": "import",
                 "/api/rules": "set_rule", "/api/accounts": "add_account", "/api/budgets": "set_budget",
                 "/api/bills": "save_bill", "/api/categories": "set_category", "/api/parse": "parse",
                 "/api/habits": "set_rule", "/api/workbench/preview": "preview",
                 "/api/workbench/budgets": "set_budget"}
BUSINESS_PATCH = {"transactions": "update", "accounts": "update_account", "categories": "set_category",
                  "rules": "set_rule", "habits": "set_rule"}
BUSINESS_DELETE = {"transactions": "delete", "budgets": "delete_budget", "rules": "delete_rule",
                   "habits": "delete_rule"}
LEGACY_SUMMARY = {"month", "range", "start", "end", "query", "type", "category", "method", "account", "compare"}


def _read_json(handler):
    content_type = (handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if content_type and content_type != "application/json":
        raise ValueError("unsupported_content_type")
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_content_length") from exc
    if length <= 0:
        return {}
    if length > MAX_BODY_BYTES:
        raise ValueError("request_too_large")
    raw = handler.rfile.read(length)
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise ValueError("invalid_json") from exc


def _send(handler, status, payload=None, body=None, content_type="application/json; charset=utf-8", csp=None):
    if body is None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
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


def _record_alias(body):
    """Map older flat transaction forms without inventing a guard or confirmation."""
    if "resume_operation" in body:
        return "resume", body
    if "text" not in body and "items" not in body:
        fields = {key: body.pop(key) for key in business.TX_FIELDS & body.keys()}
        body["items"] = [fields]
    return "record", body


def make_handler(ledger_path):
    ledger_path = Path(ledger_path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

        def _workbench_origin(self):
            host = self.headers.get("Host")
            port = self.server.server_port
            if host not in {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}:
                return False
            origin = self.headers.get("Origin")
            return (not origin or origin == f"http://{host}") and self.headers.get("Sec-Fetch-Site") != "cross-site"

        def _business(self, action, body, *, identity=None):
            if not self._workbench_origin():
                return _send(self, 403, {"error": "forbidden_origin"})
            if not isinstance(body, dict):
                return _send(self, 400, {"error": "invalid_json"})
            if identity is not None:
                if "id" in body:
                    return _send(self, 400, {"error": "unsupported_fields"})
                body["id"] = unquote(identity)
            for alias, key in (("request_id", "operation_id"), ("write_token", "context_token")):
                if alias in body and action in business.WRITES:
                    if key in body:
                        return _send(self, 400, {"error": "conflicting_request_fields"})
                    body[key] = body.pop(alias)
            try:
                result = business.execute(ledger_path, action, body, require_context=True)
            except business.RequestError as exc:
                return _send(self, exc.status, exc.payload)
            return _send(self, 200, result)

        def _workbench_read(self, path):
            if not self._workbench_origin():
                return _send(self, 403, {"error": "forbidden_origin"})
            if path == "/app":
                if not all((SKILL_DIR / "assets" / "openui" / asset).is_file() for asset, _ in WORKBENCH_ASSETS.values()):
                    return _send(self, 503, {"error": "workbench_assets_missing"})
                return _send(self, 200, body=WORKBENCH_HTML.encode(), content_type="text/html; charset=utf-8",
                             csp=WORKBENCH_POLICY)
            if path in WORKBENCH_ASSETS:
                asset, content_type = WORKBENCH_ASSETS[path]
                try:
                    content = (SKILL_DIR / "assets" / "openui" / asset).read_bytes()
                except FileNotFoundError:
                    return _send(self, 404, {"error": "workbench_asset_missing"})
                return _send(self, 200, body=content, content_type=content_type)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = {key: values if key in {"include", "exclude"} else values[-1]
                     for key, values in parse_qs(parsed.query).items()}
            if path in BUSINESS_GET:
                action = BUSINESS_GET[path]
                if action == "workbench":
                    query["rows_token"] = self.headers.get("X-Ledger-Version")
                return self._business(action, query)
            if path == "/api/summary":
                action = "full_summary" if query.keys() <= LEGACY_SUMMARY else "summary"
                return self._business(action, query)
            if path in WORKBENCH_ANALYSIS:
                action = path.rsplit("/", 1)[-1].replace("-", "_")
                if action != "checkup":
                    query.setdefault("details", True)
                return self._business(action, query)
            if path == "/app" or path in WORKBENCH_ASSETS:
                return self._workbench_read(path)
            if path in {"/", "/settings"}:
                from ledger_core.services import reports
                from datetime import date
                ledger = common.load_ledger(ledger_path, create=True, read_only=True)
                days = [tx["occurred_at"][:10] for tx in ledger["transactions"]]
                start, end = (min(days), max(days)) if days else (date.today().isoformat(), date.today().isoformat())
                report = reports.from_ledger(ledger, start=start, end=end)
                _send(self, 200, body=reports.render(report, "html").encode(), content_type="text/html; charset=utf-8")
                return
            if path == "/bill" or path.startswith("/bill/"):
                month = None if path == "/bill" else path.rsplit("/", 1)[-1]
                if month:
                    try:
                        common.validate_month(month)
                    except SystemExit:
                        _send(self, 404, {"error": "not_found"})
                        return
                ledger = common.load_ledger(ledger_path, create=True, read_only=True)
                _pack, html_path = presentation.render_bill_html(ledger, ledger_path, month)
                _send(self, 200, body=html_path.read_bytes(), content_type="text/html; charset=utf-8")
                return
            if path == "/api/ledger":
                # Existing raw export only. Keep it out of structured requests.
                if not self._workbench_origin():
                    return _send(self, 403, {"error": "forbidden_origin"})
                return _send(self, 200, common.load_ledger(ledger_path, create=True, read_only=True))
            if path == "/api/health":
                _send(self, 200, {"ok": True, "ledger": str(ledger_path.resolve())})
                return
            _send(self, 404, {"error": "not_found"})

        def _dispatch_json(self):
            if not self._workbench_origin():
                return _send(self, 403, {"error": "forbidden_origin"})
            path = urlparse(self.path).path.rstrip("/")
            try:
                body = _read_json(self)
            except ValueError:
                return _send(self, 400, {"error": "invalid_json"})
            if not isinstance(body, dict):
                return _send(self, 400, {"error": "invalid_json"})
            if self.command == "POST":
                if path in BUSINESS_POST:
                    return self._business(BUSINESS_POST[path], body)
                if path in {"/api/transactions", "/api/workbench/transactions"}:
                    return self._business(*_record_alias(body))
            else:
                if path.startswith("/api/workbench/transactions/"):
                    path = path.replace("/api/workbench/", "/api/", 1)
                parts = path.split("/")
                routes = BUSINESS_PATCH if self.command == "PATCH" else BUSINESS_DELETE
                if len(parts) == 4 and parts[1] == "api" and parts[2] in routes:
                    return self._business(routes[parts[2]], body, identity=parts[3])
            return _send(self, 404, {"error": "not_found"})

        do_POST = do_PATCH = do_DELETE = _dispatch_json

    return Handler


def run_server(ledger_path, host="127.0.0.1", port=8765, open_browser=False, block=True):
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("Serve only on localhost. Pass 127.0.0.1.")

    class Server(ThreadingHTTPServer):
        allow_reuse_address = True
        address_family = socket.AF_INET6 if host == "::1" else socket.AF_INET

    last_error = None
    server = None
    for candidate in range(port, port + 12):
        try:
            server = Server((host, candidate), make_handler(ledger_path))
            break
        except OSError as exc:
            last_error = exc
    if server is None:
        raise OSError(last_error or f"No free port near {port}")
    display_host = f"[{host}]" if host == "::1" else host
    url = f"http://{display_host}:{server.server_port}/" + ("app" if open_browser else "")
    print(json.dumps({"url": url, "ledger": str(Path(ledger_path).resolve())}, ensure_ascii=False), flush=True)
    if open_browser:
        webbrowser.open(url)
    if not block:
        import threading

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return server
