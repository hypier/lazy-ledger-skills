"""Legacy read projections. Only ledger_core.write accepts business writes."""
from types import SimpleNamespace

from ..storage import repository
from . import analysis, common, habits
from .interpretation import likely_duplicate_candidates, work_split_draft

READS = {"accounts", "transactions", "summary", "checkup", "month_check", "group", "overview", "todos", "rules",
         "preview", "work_funds", "workbench", "bill", "full_summary", "habits", "parse"}


class RequestError(ValueError):
    def __init__(self, code, status=400, **details):
        self.status = status
        self.payload = {"error": code, **details}
        super().__init__(code)


def _only(params, allowed):
    if params.keys() - allowed:
        raise ValueError("unsupported_fields")


def _strings(params, fields):
    if any(not isinstance(params[key], str) for key in params.keys() & fields):
        raise ValueError("invalid_text_field")


def parse_proposals(ledger, text, *, currency=None, source="text"):
    """Parser compatibility output, also available before a book exists."""
    from .interpretation import parse_text_transactions
    draft = work_split_draft(text)
    if draft:
        return draft
    rows = parse_text_transactions(text, ledger=ledger, currency=currency or ledger["currency"], source=source)
    for row in rows:
        duplicates = likely_duplicate_candidates(ledger["transactions"], row)
        if duplicates:
            row["possible_duplicates"] = duplicates
    return rows[0] if len(rows) == 1 else {"count": len(rows), "proposals": rows}


def _preview(ledger, params):
    from .continuations import can_save_clear
    from .interpretation import parse_text_transactions
    _only(params, {"text"})
    _strings(params, {"text"})
    text = params.get("text", "")
    if not text.strip():
        raise ValueError("请填写记账内容")
    draft = work_split_draft(text)
    if draft:
        return {"saved": False, "needs_confirmation": True, "can_save_clear": False, "rows": [draft]}
    ledger.strict_accounts = True
    ledger.preview_only = True
    rows = parse_text_transactions(text, ledger=ledger, currency=ledger["currency"], require_amount=False)
    if not rows:
        raise ValueError("请填写记账内容")
    fields = ("amount", "category", "type", "merchant", "occurred_at", "advance", "note",
              "account", "to_account", "account_reason")
    return {"can_save_clear": can_save_clear(text, rows),
            "rows": [{**{key: row.get(key) for key in fields},
                      "needs_account": bool(row.get("_unresolved_card"))} for row in rows]}


def _read(path, action, params, cli_args=None):
    ledger = repository.load(path, create=False, read_only=True, current_only=action not in {
        "overview", "todos", "workbench", "full_summary", "habits", "bill"})
    if cli_args and action == "transactions":
        # The public list command predates pagination and returns complete rows.
        rows, period = analysis.filter_from_args(ledger["transactions"], cli_args)
        rows.sort(key=common.tx_sort_key, reverse=True)
        selected = rows[:cli_args.limit]
        return {"transactions": selected, "period": period, "count": len(selected), "total": len(rows),
                "truncated": len(rows) > len(selected), "limit": cli_args.limit}
    if action == "workbench":
        from . import workbench
        from .continuations import pending_entries
        token = repository.write_token(ledger)
        result = workbench.payload(ledger, params, rows_only=params.get("rows_token") == token)
        if not result.get("rows_only"):
            result["pending_entries"] = pending_entries(ledger)
    elif action == "preview":
        result = _preview(ledger, params)
    elif action == "parse":
        _only(params, {"text"})
        _strings(params, {"text"})
        if not params.get("text", "").strip():
            raise ValueError("Text is required")
        result = parse_proposals(ledger, params["text"])
    elif action == "bill":
        from .presentation import build_bill_pack
        _only(params, {"month"})
        _strings(params, {"month"})
        result = build_bill_pack(ledger, params.get("month"))
    elif action == "full_summary":
        fields = {"month", "range", "start", "end", "query", "type", "category", "method", "account", "member"}
        _only(params, fields | {"compare"})
        _strings(params, fields)
        args = SimpleNamespace(**{**dict.fromkeys(fields), **params})
        args.compare = params.get("compare") in (True, "1", "true", "yes")
        default = None if args.month or args.start or args.end or args.range else "this-month"
        if cli_args and cli_args.command == "summary":
            default = None
        result = analysis.build_summary(ledger, args, default_range=default)
        if cli_args:
            result["currency"] = ledger["currency"]
            if default and not result["count"]:
                result["latest_month"] = max((tx["occurred_at"][:7] for tx in ledger["transactions"]), default=None)
    elif action == "habits":
        _only(params, set())
        result = habits.habits_payload(ledger)
    elif action == "rules":
        _only(params, set())
        result = {"rules": ledger.profile["habits"], "defaults": ledger.profile["defaults"],
                  "merchant_categories": ledger.profile["merchant_categories"]}
    else:
        try:
            from .round3_reads import execute_read
        except ModuleNotFoundError as exc:
            if exc.name != __package__ + ".round3_reads":
                raise
            raise RequestError("read_service_unavailable", 503) from exc
        result = execute_read(action, params, ledger=ledger, profile=ledger.profile)
        if cli_args and action == "accounts":
            result["default_account_id"] = ledger["preferences"].get("default_account_id")
    return {**result, "revision": ledger["revision"]}


def execute(path, action, params, *, require_context=False, cli_args=None):
    if not isinstance(params, dict) or not isinstance(action, str) or action not in READS:
        raise RequestError("read_only")
    return _read(path, action, params, cli_args)
