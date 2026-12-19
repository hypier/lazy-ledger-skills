#!/usr/bin/env python3
"""Local localhost server for the live ledger app."""
from __future__ import annotations

import json
import socket
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

from ledger_core.adapters import commands
from ledger_core.services import analysis
from ledger_core.services import business
from ledger_core.services import common
from ledger_core.services import habits
from ledger_core.services import interpretation
from ledger_core.services import presentation
from ledger_core.services.mutations import DuplicateTransaction
from ledger_core.storage.repository import write_token
from ledger_core.storage.documents import ledger_lock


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
TRANSACTION_EDITS = business.TX_FIELDS
BUSINESS_GET = {"/api/" + action.replace("_", "-"): action for action in business.READS - {"group", "summary"}}
BUSINESS_POST = {"/api/record": "record", "/api/record/resume": "resume", "/api/undo": "undo",
                 "/api/group": "group", "/api/import": "import", "/api/rules": "set_rule"}
LEGACY_SUMMARY = {"month", "range", "start", "end", "query", "type", "category", "method", "account", "compare"}
REQUEST_FIELDS = business.GUARDS | {"request_id", "write_token"}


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


def _invoke(func, args, *, revision=None):
    try:
        if revision is None:
            result = func.result(args)
        else:
            with ledger_lock(args.ledger):
                ledger = common.load_ledger(args.ledger, create=True)
                if revision != ledger["revision"]:
                    return 409, {"error": "stale_revision", "revision": ledger["revision"]}
                result = func.result(args)
        from ledger_core.services.history import flush_auto_sync
        flush_auto_sync(args.ledger)
        return 200, result if result is not None else {"ok": True}
    except DuplicateTransaction as exc:
        return 409, {"error": "likely_duplicate", "candidates": exc.candidates}
    except SystemExit as exc:
        return (409 if exc.code == 2 else 400), {"error": str(exc.code)}
    except ValueError as exc:
        return 400, {"error": str(exc)}


def _add_args(ledger_path, body):
    return SimpleNamespace(
        ledger=str(ledger_path),
        operation_id=body.get("operation_id"),
        expected_revision=body.get("expected_revision"),
        text=body.get("text"),
        amount=body.get("amount"),
        type=body.get("type"),
        currency=body.get("currency"),
        category=body.get("category"),
        merchant=body.get("merchant"),
        note=body.get("note"),
        date=body.get("date"),
        occurred_at=body.get("occurred_at"),
        source=body.get("source") or ("text" if body.get("text") else "manual"),
        confidence=body.get("confidence"),
        tags=body.get("tags"),
        attachment=body.get("attachment"),
        method=body.get("method"),
        account=body.get("account"),
        to_account=body.get("to_account"),
        related_transaction_id=body.get("related_transaction_id") or body.get("related_id"),
        relation=body.get("relation"),
        remember=bool(body.get("remember")),
        exclude_from_totals=bool(body.get("exclude_from_totals") or body.get("excluded_from_totals")),
        include_in_totals=bool(body.get("include_in_totals")),
        id=body.get("id"),
        allow_duplicate=bool(body.get("allow_duplicate")),
    )


def _update_args(ledger_path, tx_id, body):
    return SimpleNamespace(
        ledger=str(ledger_path),
        id=tx_id,
        amount=body.get("amount"),
        type=body.get("type"),
        currency=body.get("currency"),
        category=body.get("category"),
        merchant=body.get("merchant"),
        note=body.get("note"),
        date=body.get("date"),
        occurred_at=body.get("occurred_at"),
        source=body.get("source"),
        confidence=body.get("confidence"),
        tags=body.get("tags"),
        attachment=body.get("attachment"),
        method=body.get("method"),
        account=body.get("account"),
        to_account=body.get("to_account"),
        related_transaction_id=body.get("related_transaction_id") or body.get("related_id"),
        relation=body.get("relation"),
        remember=bool(body.get("remember")),
        exclude_from_totals=bool(body.get("exclude_from_totals"))
        or ("excluded_from_totals" in body and bool(body.get("excluded_from_totals"))),
        include_in_totals=bool(body.get("include_in_totals"))
        or ("excluded_from_totals" in body and not bool(body.get("excluded_from_totals"))),
        excluded_from_totals=body.get("excluded_from_totals"),
    )


def _valid_transaction_fields(body, fields):
    field_types = {"amount": (str, int, float), "excluded_from_totals": (bool,)}
    return all(type(body[key]) in field_types.get(key, (str,)) for key in fields)


def _valid_answer(item):
    if not isinstance(item, dict) or type(item.get("line")) is not int or item["line"] < 1:
        return False
    if set(item) == {"line", "skip"}:
        return item["skip"] is True
    return set(item) == {"line", "amount"} and type(item["amount"]) in (int, float, str)


def _workbench_transaction_args(ledger_path, body):
    """Keep the normal HTTP request fingerprint unchanged for old receipts."""
    args = _add_args(ledger_path, body)
    args.background_history = True
    args.context_token = body.get("context_token")
    if type(body.get("allow_duplicate", False)) is not bool or (
            "context_token" in body and not isinstance(args.context_token, str)):
        raise ValueError("invalid_confirmation")
    fields = set(body) - {"expected_revision", "operation_id", "context_token"}
    if fields.intersection({"save_clear", "resume_operation", "answers"}):
        if not args.context_token:
            raise ValueError("请先刷新账本，重新核对待记内容")
        if fields == {"text", "save_clear"} and body["save_clear"] is True and isinstance(args.text, str) and args.text.strip():
            args.save_clear = True
        elif fields == {"resume_operation", "answers"} and isinstance(body["resume_operation"], str) and body["resume_operation"]:
            answers = body["answers"]
            if not isinstance(answers, list) or not answers or not all(_valid_answer(item) for item in answers):
                raise ValueError("请逐笔填写金额或勾选不用记的项目")
            args.resume_operation = body["resume_operation"]
            args.answers = answers
            args.source = None  # Preserve each pending line's original source.
        else:
            raise ValueError("请单独确认待补项目")
    else:
        fields.discard("allow_duplicate")
        if fields - (TRANSACTION_EDITS | {"text"}) or not _valid_transaction_fields(body, fields):
            raise ValueError("unsupported_transaction_fields")
    return args


def make_handler(ledger_path):
    ledger_path = Path(ledger_path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

        def _mutation_allowed(self):
            host = urlparse("//" + (self.headers.get("Host") or "")).hostname
            if host not in {"127.0.0.1", "localhost", "::1"}:
                return False
            origin = self.headers.get("Origin")
            if origin:
                parsed = urlparse(origin)
                if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
                    return False
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                return False
            return True

        def _workbench_origin(self):
            host = self.headers.get("Host")
            port = self.server.server_port
            if host not in {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}:
                return False
            origin = self.headers.get("Origin")
            return (not origin or origin == f"http://{host}") and self.headers.get("Sec-Fetch-Site") != "cross-site"

        def _workbench_revision(self, body):
            revision = body.get("expected_revision")
            if type(revision) is not int or revision < 0:
                _send(self, 400, {"error": "expected_revision_required"})
                return None
            return revision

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

        def _workbench_read(self, path, query):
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
            from ledger_core.services import workbench

            try:
                ledger = common.load_ledger(ledger_path, create=True, read_only=True)
                token = write_token(ledger) if ledger.file_digest else None
                if path in WORKBENCH_ANALYSIS:
                    from ledger_core.services import checkup
                    month = query.get("month")
                    month = None if month == "all" else month
                    if path.endswith("/group"):
                        filters = {name: query[name] for name in ("start", "end", "tag", "merchant", "member",
                                                                 "query", "include", "exclude") if name in query}
                        result = checkup.group(ledger, month=month, **filters)
                    elif path.endswith("/month-check"):
                        if not month:
                            return _send(self, 400, {"error": "请选择要比较的月份"})
                        result = checkup.month_check(ledger, month=month, exclude=query.get("exclude", ()), details=True)
                    else:
                        result = checkup.checkup(ledger, month=month)
                    return _send(self, 200, {**result, "write_token": token})
                rows_only = bool(token and self.headers.get("X-Ledger-Version") == token)
                payload = workbench.payload(ledger, query, rows_only=rows_only)
                payload["write_token"] = token
                if not payload.get("rows_only"):
                    from ledger_core.services.continuations import pending_entries
                    payload["pending_entries"] = pending_entries(ledger)
            except (ValueError, SystemExit) as exc:
                return _send(self, 400, {"error": str(exc)})
            return _send(self, 200, payload)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = {key: values if key in {"include", "exclude"} else values[-1]
                     for key, values in parse_qs(parsed.query).items()}
            if path in BUSINESS_GET:
                return self._business(BUSINESS_GET[path], query)
            if path == "/api/summary" and query.keys() - LEGACY_SUMMARY:
                return self._business("summary", query)
            if path in {"/app", "/api/workbench"} or path in WORKBENCH_ANALYSIS or path in WORKBENCH_ASSETS:
                return self._workbench_read(path, query)
            if path in {"/", "/settings"}:
                from ledger_core.services import reports
                from datetime import date
                ledger = common.load_ledger(ledger_path, create=True)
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
                ledger = common.load_ledger(ledger_path, create=True)
                _pack, html_path = presentation.render_bill_html(ledger, ledger_path, month)
                _send(self, 200, body=html_path.read_bytes(), content_type="text/html; charset=utf-8")
                return
            if path == "/api/health":
                _send(self, 200, {"ok": True, "ledger": str(ledger_path.resolve())})
                return
            if path == "/api/ledger":
                ledger = common.load_ledger(ledger_path, create=True)
                _send(self, 200, ledger)
                return
            if path == "/api/habits":
                ledger = common.load_ledger(ledger_path, create=True)
                _send(self, 200, habits.habits_payload(ledger))
                return
            if path == "/api/summary":
                ledger = common.load_ledger(ledger_path, create=True)
                args = SimpleNamespace(
                    month=query.get("month"),
                    range=query.get("range") or None,
                    start=query.get("start"),
                    end=query.get("end"),
                    query=query.get("query"),
                    type=query.get("type"),
                    category=query.get("category"),
                    method=query.get("method"),
                    account=query.get("account"),
                    compare=query.get("compare") in {"1", "true", "yes"},
                )
                default_range = None if (args.month or args.start or args.end or args.range) else "this-month"
                _send(self, 200, analysis.build_summary(ledger, args, default_range=default_range))
                return
            if path == "/api/bill":
                ledger = common.load_ledger(ledger_path, create=True)
                try:
                    payload = presentation.build_bill_pack(ledger, query.get("month"))
                except SystemExit as exc:
                    _send(self, 400, {"error": exc.code or "invalid_month"})
                    return
                _send(self, 200, payload)
                return
            _send(self, 404, {"error": "not_found"})

        def do_POST(self):
            if not self._mutation_allowed():
                _send(self, 403, {"error": "forbidden_origin"})
                return
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            try:
                body = _read_json(self)
            except (json.JSONDecodeError, ValueError):
                _send(self, 400, {"error": "invalid_json"})
                return
            if path in BUSINESS_POST:
                return self._business(BUSINESS_POST[path], body)
            if not isinstance(body, dict):
                return _send(self, 400, {"error": "invalid_json"})
            if path in {"/api/accounts", "/api/budgets"} and body.keys() & REQUEST_FIELDS:
                return self._business("add_account" if path.endswith("/accounts") else "set_budget", body)
            if path == "/api/parse":
                text = (body.get("text") or "").strip()
                if not text:
                    _send(self, 400, {"error": "Text is required"})
                    return
                ledger = common.load_optional_ledger(ledger_path)
                proposals = interpretation.parse_text_transactions(text, ledger=ledger)
                payload = proposals[0] if len(proposals) == 1 else {"count": len(proposals), "proposals": proposals}
                _send(self, 200, payload)
                return
            if path == "/api/workbench/preview":
                from ledger_core.services.continuations import can_save_clear
                if not self._workbench_origin():
                    return _send(self, 403, {"error": "forbidden_origin"})
                if not isinstance(body, dict) or not isinstance(body.get("text"), str) or not body["text"].strip():
                    return _send(self, 400, {"error": "请填写记账内容"})
                try:
                    ledger = common.load_ledger(ledger_path, create=True, read_only=True)
                    rows = interpretation.parse_text_transactions(
                        body["text"], ledger=ledger, currency=ledger["currency"], require_amount=False)
                    if not rows:
                        return _send(self, 400, {"error": "请填写记账内容"})
                except (ValueError, SystemExit) as exc:
                    return _send(self, 400, {"error": str(exc)})
                fields = ("amount", "category", "type", "merchant", "occurred_at", "advance", "note",
                          "account", "to_account", "account_reason")
                return _send(self, 200, {"revision": ledger["revision"],
                             "write_token": write_token(ledger) if ledger.file_digest else None,
                             "can_save_clear": bool(ledger.file_digest and can_save_clear(body["text"], rows)),
                             "rows": [{key: row.get(key) for key in fields} for row in rows]})
            if path in {"/api/workbench/transactions", "/api/workbench/budgets"}:
                if not self._workbench_origin():
                    return _send(self, 403, {"error": "forbidden_origin"})
                if not isinstance(body, dict):
                    return _send(self, 400, {"error": "invalid_json"})
                revision = self._workbench_revision(body)
                if revision is None:
                    return
                if path.endswith("/transactions"):
                    operation_id = body.get("operation_id")
                    if not isinstance(operation_id, str) or not operation_id or len(operation_id) > 100:
                        return _send(self, 400, {"error": "operation_id_required"})
                    try:
                        args = _workbench_transaction_args(ledger_path, body)
                    except ValueError as exc:
                        return _send(self, 400, {"error": str(exc)})
                    # Confirmation of one candidate must never bypass duplicate checks on a whole batch.
                    if args.text and args.allow_duplicate:
                        try:
                            ledger = common.load_ledger(ledger_path, create=True, read_only=True)
                            if operation_id not in ledger.get("operations", {}):
                                if ledger.file_digest and args.context_token != write_token(ledger):
                                    return _send(self, 409, {"error": "stale_revision"})
                                rows = interpretation.parse_text_transactions(
                                    args.text, ledger=ledger, currency=ledger["currency"])
                                if len(rows) != 1:
                                    return _send(self, 400, {"error": "请单独确认重复的那一笔"})
                        except (ValueError, SystemExit) as exc:
                            return _send(self, 400, {"error": str(exc)})
                    status, payload = _invoke(commands.add_transaction, args)
                    if status == 400 and payload.get("error") in {
                            "Stale proposal revision; reload context", "Ledger or rules changed; reload context"}:
                        status, payload = 409, {"error": "stale_revision"}
                else:
                    if (set(body) - {"expected_revision", "amount", "month", "category"}
                            or type(body.get("amount")) not in (str, int, float)
                            or any(body.get(key) is not None and not isinstance(body[key], str)
                                   for key in ("month", "category"))):
                        return _send(self, 400, {"error": "invalid_budget_fields"})
                    args = SimpleNamespace(ledger=str(ledger_path), amount=body.get("amount"),
                                           month=body.get("month"), category=body.get("category"))
                    status, payload = _invoke(commands.budget_set_command, args, revision=revision)
                return _send(self, status, payload)
            if path == "/api/transactions":
                status, payload = _invoke(commands.add_transaction, _add_args(ledger_path, body))
                _send(self, status, payload)
                return
            if path == "/api/accounts":
                args = SimpleNamespace(
                    ledger=str(ledger_path),
                    name=body.get("name"),
                    type=body.get("type"),
                    opening=body.get("opening", "0"),
                    id=body.get("id"),
                    default=bool(body.get("default")),
                )
                status, payload = _invoke(commands.account_add_command, args)
                _send(self, status, payload)
                return
            if path == "/api/budgets":
                args = SimpleNamespace(
                    ledger=str(ledger_path),
                    amount=body.get("amount"),
                    month=body.get("month"),
                    category=body.get("category"),
                )
                status, payload = _invoke(commands.budget_set_command, args)
                _send(self, status, payload)
                return
            if path == "/api/habits":
                args = SimpleNamespace(
                    ledger=str(ledger_path),
                    phrase=body.get("phrase"),
                    id=body.get("id"),
                    amount=body.get("amount"),
                    clear_amount=bool(body.get("clear_amount")),
                    category=body.get("category"),
                    merchant=body.get("merchant"),
                    account=body.get("account"),
                    type=body.get("type"),
                    method=body.get("method"),
                    pin=bool(body.get("pin")),
                    unpin=bool(body.get("unpin")),
                )
                status, payload = _invoke(commands.habit_set_command, args)
                _send(self, status, payload)
                return
            if path == "/api/bills":
                args = SimpleNamespace(
                    ledger=str(ledger_path),
                    month=body.get("month"),
                    title=body.get("title"),
                    body=body.get("body"),
                )
                status, payload = _invoke(commands.bill_save_command, args)
                _send(self, status, payload)
                return
            if path == "/api/categories":
                args = SimpleNamespace(
                    ledger=str(ledger_path),
                    name=body.get("name"),
                    icon=body.get("icon"),
                    parent=body.get("parent"),
                    old_name=None,
                )
                status, payload = _invoke(commands.category_set_command, args)
                _send(self, status, payload)
                return
            _send(self, 404, {"error": "not_found"})

        def do_PATCH(self):
            if not self._mutation_allowed():
                _send(self, 403, {"error": "forbidden_origin"})
                return
            parsed = urlparse(self.path)
            parts = [part for part in parsed.path.split("/") if part]
            try:
                body = _read_json(self)
            except (json.JSONDecodeError, ValueError):
                _send(self, 400, {"error": "invalid_json"})
                return
            if not isinstance(body, dict):
                return _send(self, 400, {"error": "invalid_json"})
            if len(parts) == 3 and parts[:2] == ["api", "transactions"] and body.keys() & REQUEST_FIELDS:
                return self._business("update", body, identity=parts[2])
            if len(parts) == 3 and parts[:2] == ["api", "accounts"] and body.keys() & REQUEST_FIELDS:
                return self._business("update_account", body, identity=parts[2])
            if len(parts) == 4 and parts[:3] == ["api", "workbench", "transactions"]:
                if body.keys() & (REQUEST_FIELDS - {"expected_revision"}):
                    return self._business("update", body, identity=parts[3])
                if not self._workbench_origin():
                    return _send(self, 403, {"error": "forbidden_origin"})
                if not isinstance(body, dict):
                    return _send(self, 400, {"error": "invalid_json"})
                revision = self._workbench_revision(body)
                if revision is None:
                    return
                fields = set(body) - {"expected_revision"}
                if not fields or fields - TRANSACTION_EDITS or not _valid_transaction_fields(body, fields):
                    return _send(self, 400, {"error": "unsupported_transaction_fields"})
                args = _update_args(ledger_path, unquote(parts[3]), body)
                status, payload = _invoke(commands.update_command, args, revision=revision)
                return _send(self, status, payload)
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "transactions":
                status, payload = _invoke(commands.update_command, _update_args(ledger_path, parts[2], body))
                _send(self, status, payload)
                return
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "accounts":
                args = SimpleNamespace(
                    ledger=str(ledger_path),
                    id=parts[2],
                    name=body.get("name"),
                    type=body.get("type"),
                    opening=body.get("opening"),
                    archive=bool(body.get("archive")),
                    unarchive=bool(body.get("unarchive")),
                    default=bool(body.get("default")),
                )
                status, payload = _invoke(commands.account_update_command, args)
                _send(self, status, payload)
                return
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "habits":
                args = SimpleNamespace(
                    ledger=str(ledger_path),
                    id=parts[2],
                    phrase=body.get("phrase"),
                    amount=body.get("amount"),
                    clear_amount=bool(body.get("clear_amount")),
                    category=body.get("category"),
                    merchant=body.get("merchant"),
                    account=body.get("account"),
                    type=body.get("type"),
                    method=body.get("method"),
                    pin=bool(body.get("pin")),
                    unpin=bool(body.get("unpin")),
                )
                status, payload = _invoke(commands.habit_set_command, args)
                _send(self, status, payload)
                return
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "categories":
                args = SimpleNamespace(
                    ledger=str(ledger_path),
                    old_name=unquote(parts[2]),
                    name=body.get("name"),
                    icon=body.get("icon"),
                    parent=body.get("parent"),
                )
                status, payload = _invoke(commands.category_set_command, args)
                _send(self, status, payload)
                return
            _send(self, 404, {"error": "not_found"})

        def do_DELETE(self):
            if not self._mutation_allowed():
                _send(self, 403, {"error": "forbidden_origin"})
                return
            parsed = urlparse(self.path)
            parts = [part for part in parsed.path.split("/") if part]
            if parts[:-1] in (["api", "transactions"], ["api", "workbench", "transactions"]):
                if not self._workbench_origin():
                    return _send(self, 403, {"error": "forbidden_origin"})
                try:
                    body = _read_json(self)
                except ValueError:
                    return _send(self, 400, {"error": "invalid_json"})
                return self._business("delete", body, identity=parts[-1])
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "budgets":
                args = SimpleNamespace(ledger=str(ledger_path), id=parts[2])
                status, payload = _invoke(commands.budget_delete_command, args)
                _send(self, status, payload)
                return
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "habits":
                args = SimpleNamespace(ledger=str(ledger_path), id=parts[2], phrase=None)
                status, payload = _invoke(commands.habit_delete_command, args)
                _send(self, status, payload)
                return
            _send(self, 404, {"error": "not_found"})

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
