"""Local JSON business boundary. The caller selects the book, never the payload."""
from types import SimpleNamespace

from ..domain import vocabulary
from ..domain.model import SCHEMA_VERSION
from ..domain.money import decimal_amount
from ..storage import change_history, repository
from ..storage.documents import ledger_lock
from . import common, habits, history, imports, mutations, proposals
from .analysis import affected_balances
from .interpretation import likely_duplicate_candidates

READS = {"accounts", "transactions", "summary", "checkup", "month_check", "group", "overview", "todos", "rules"}
WRITES = {"record", "resume", "update", "delete", "undo", "import", "set_rule", "set_budget",
          "add_account", "update_account"}
GUARDS = {"operation_id", "expected_revision", "context_token", "background_history"}
TX_FIELDS = {"amount", "type", "category", "merchant", "note", "date", "occurred_at",
             "method", "account", "to_account", "excluded_from_totals"}
ROW_FIELDS = ("id", "type", "amount", "currency", "occurred_at", "category", "merchant", "note", "method",
              "account", "account_id", "to_account", "to_account_id", "advance", "excluded_from_totals",
              "relation", "related_transaction_id", "line")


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


def _flags(params, fields):
    if any(type(params[key]) is not bool for key in params.keys() & fields):
        raise ValueError("invalid_confirmation")


def _identity(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 100


def _row(row):
    return {key: row[key] for key in ROW_FIELDS if key in row}


def _read(path, action, params):
    ledger = repository.load(path, create=False, read_only=True, current_only=action not in {"overview", "todos"})
    if action == "rules":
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
    return {**result, "revision": ledger["revision"], "write_token": repository.write_token(ledger),
            "snapshot_pending": history.pending(path)}


def _transaction_args(fields):
    args = dict.fromkeys(TX_FIELDS | {"currency", "confidence", "tags", "attachment", "source",
                                     "related_transaction_id", "relation", "id", "text", "advance"})
    args.update(remember=False, not_mine=False, exclude_from_totals=False, include_in_totals=False,
                allow_duplicate=False)
    args.update(fields)
    return SimpleNamespace(**args)


def _record(path, ledger, action, params, operation_id, request_hash):
    if action == "resume":
        _only(params, {"resume_operation", "answers", "corrections"})
        if not _identity(params.get("resume_operation")):
            raise ValueError("resume_operation_required")
    else:
        _only(params, {"items", "original", "text", "save_clear", "allow_duplicate"})
        _strings(params, {"original", "text"})
        _flags(params, {"save_clear", "allow_duplicate"})
        if ("text" in params) == ("items" in params) or ("text" in params and not params["text"].strip()):
            raise ValueError("provide_items_or_text")
    args = _transaction_args(params)
    args.ledger = str(path)
    args.operation_id = operation_id
    args.expected_revision = ledger["revision"]
    args.context_token = repository.write_token(ledger)
    args.background_history = ledger.background_history
    result = mutations.add_to_ledger(args, ledger, request_hash=request_hash)
    for key in ("added", "pending", "corrected"):
        if key in result:
            result[key] = [_row(row) for row in result[key]]
    return result


def _edit(ledger, action, params):
    identity = params.get("id")
    if not _identity(identity):
        raise ValueError("transaction_id_required")
    _, current = common.find_transaction(ledger, identity)
    before = dict(current)
    if action == "delete":
        _only(params, {"id", "confirm"})
        if params.get("confirm") is not True:
            raise ValueError("confirmation_required")
        mutations.delete_transaction(ledger, SimpleNamespace(id=identity, yes=True))
        habits.rebuild_learned_habits(ledger, affected_rows=[before])
        return {"deleted": _row(before), "balances": affected_balances(ledger, [before])}
    fields = params.keys() - {"id"}
    if not fields or fields - TX_FIELDS or {"date", "occurred_at"} <= fields:
        raise ValueError("unsupported_transaction_fields")
    _strings(params, fields - {"excluded_from_totals", "amount"})
    _flags(params, {"excluded_from_totals"})
    if "amount" in params:
        decimal_amount(params["amount"])
    if fields & {"method", "account", "to_account", "excluded_from_totals"} and (
            current.get("related_transaction_id") or current.get("advance_settlements")
            or any(tx.get("related_transaction_id") == current["id"] for tx in ledger["transactions"])):
        raise ValueError("linked_transaction")
    args = _transaction_args(params)
    args.exclude_from_totals = args.excluded_from_totals is True
    args.include_in_totals = args.excluded_from_totals is False
    updated = mutations.update_transaction(ledger, args)
    if updated["type"] != "transfer" and (updated.get("to_account_id") or updated.get("category") == "转账"):
        raise ValueError("transfer_confirmation_required")
    if updated.get("category") in vocabulary.INCOME_ONLY_CATEGORIES and updated["type"] != "income":
        raise ValueError("category_type_mismatch")
    if any(before.get(k) != updated.get(k) for k in ("amount", "occurred_at", "type", "merchant", "note")):
        others = (tx for tx in ledger["transactions"] if tx["id"] != updated["id"])
        duplicates = likely_duplicate_candidates(others, updated)
        if duplicates:
            raise mutations.DuplicateTransaction(duplicates)
    return {"updated": _row(updated), "balances": affected_balances(ledger, [before, updated])}


def _configure(ledger, action, params):
    if action == "set_rule":
        fields = {"phrase", "amount", "category", "merchant", "account", "method", "type"}
        _only(params, fields | {"confirm"})
        _strings(params, fields - {"amount"})
        if params.get("confirm") is not True:
            raise ValueError("confirmation_required")
        if (not params.keys() & (fields - {"phrase"}) or "phrase" not in params
                or any(not params[k].strip() for k in params.keys() & (fields - {"amount"}))):
            raise ValueError("rule_fields_required")
        if "method" in params and params["method"] not in vocabulary.VALID_METHODS:
            raise ValueError("invalid_method")
        if "type" in params and params["type"] not in vocabulary.VALID_TYPES:
            raise ValueError("invalid_type")
        common.validate_category(ledger, params.get("category"))
        if "amount" in params:
            params = {**params, "amount": float(decimal_amount(params["amount"]))}
        args = SimpleNamespace(**{**dict.fromkeys(fields), **params}, id=None, pin=False, unpin=False, clear_amount=False)
        rule = mutations.set_habit(ledger, args)
        return {"rule": {key: rule[key] for key in fields | {"id", "account_id", "amount_locked"} if key in rule}}
    if action == "set_budget":
        fields = {"category", "amount", "month"}
        _only(params, fields)
        _strings(params, fields - {"amount"})
        args = SimpleNamespace(**{**dict.fromkeys(fields), **params})
        args.amount = float(decimal_amount(args.amount))
        return {"budget": mutations.set_budget(ledger, args)}
    fields = {"id", "name", "type", "opening", "default"}
    if action == "update_account":
        fields.update({"archive", "unarchive"})
        if not _identity(params.get("id")):
            raise ValueError("account_id_required")
    _only(params, fields)
    _flags(params, {"archive", "unarchive", "default"})
    _strings(params, {"id", "name", "type"})
    if "opening" in params:
        params = {**params, "opening": float(decimal_amount(params["opening"]))}
    args = SimpleNamespace(**{**dict.fromkeys(fields), **params})
    change = mutations.add_account if action == "add_account" else mutations.update_account
    return {"account": change(ledger, args)}


def _undo(path, ledger, params):
    _only(params, {"target_operation_id", "apply"})
    target = params.get("target_operation_id")
    if not _identity(target) or target not in ledger.get("operations", {}):
        raise ValueError("unknown_target_operation")
    if ledger["operations"][target]["result"].keys() & {"rule", "account"}:
        raise ValueError("profile_changes_require_explicit_correction")
    operations = proposals.reversal(change_history.hydrate(path, ledger), target)
    preview = proposals.stage(ledger, {"reason": "Undo operation " + target, "undo_of": target,
                                       "operations": operations})["preview"]
    touched = [op.get(side) for op in operations if op["collection"] == "transactions" for side in ("before", "after")]
    if touched:
        habits.rebuild_learned_habits(ledger, affected_rows=touched)
    result = {"target_operation_id": target, "changed": len(operations), "preview": preview}
    if preview.get("reopen_skipped_lines"):
        result.update(reopened_skips_for=target, reopened_lines=preview["reopen_skipped_lines"])
    ledger.operation["undo_of"] = target
    return result


def _import(ledger, params):
    options = {"provider", "account", "expected_count", "expected_total", "links", "distinct", "confirmed_image"}
    _only(params, options | {"content", "apply", "preview_token"})
    _strings(params, {"provider", "account", "content", "preview_token"})
    _flags(params, {"confirmed_image"})
    if not params.get("content", "").strip():
        raise ValueError("statement_content_required")
    if "expected_count" in params and (type(params["expected_count"]) is not int or params["expected_count"] < 0):
        raise ValueError("invalid_expected_count")
    links, distinct = params.get("links", {}), params.get("distinct", [])
    if (not isinstance(links, dict) or not all(isinstance(k, str) and k.isdigit() and _identity(v) for k, v in links.items())
            or not isinstance(distinct, list) or not all(str(n).isdigit() for n in distinct)
            or links.keys() & {str(n) for n in distinct}):
        raise ValueError("invalid_reconciliation")
    source = params["content"].encode()
    kwargs = {k: params[k] for k in params.keys() & options}
    kwargs["distinct"] = [str(line) for line in distinct]
    evidence = {"file_hash": imports.digest_bytes(source), **kwargs}
    token = repository.fingerprint([repository.write_token(ledger), evidence])
    if params.get("apply") and token != params.get("preview_token"):
        raise RequestError("stale_import_preview", 409)
    report, operations = imports.reconcile(ledger, source, **kwargs)
    result = {k: report[k] for k in ("count", "source_total", "ready", "dispositions", "review", "mismatches")}
    result.update(errors=report["source"]["errors"], changed=len(operations))
    if not params.get("apply") or not report["ready"]:
        return {**result, "preview_rows": report["preview_rows"], "preview_token": token, "saved": False}
    if not operations:
        return {**result, "saved": False}
    ledger.operation["evidence"] = evidence
    proposals.stage(ledger, {"reason": "Import statement", "operations": operations, "evidence": evidence})
    return result


def _write(path, ledger, action, body, require_context):
    if (ledger["schema_version"] != SCHEMA_VERSION or not ledger.get("ledger_id")
            or not ledger.profile_token or not ledger.runtime_token):
        raise ValueError("migration_required")
    _flags(body, {"background_history", "apply"})
    operation_id = body.get("operation_id")
    if not _identity(operation_id):
        raise ValueError("operation_id_required")
    params = {key: value for key, value in body.items() if key not in GUARDS}
    revision, token = body.get("expected_revision"), body.get("context_token")
    if (require_context or action != "record" or params.get("allow_duplicate")
            or body.keys() & {"expected_revision", "context_token"}):
        if type(revision) is not int or revision < 0:
            raise ValueError("expected_revision_required")
        if not isinstance(token, str) or not token:
            raise ValueError("context_token_required")
    request_hash = repository.fingerprint([action, params, revision, token])
    previous = ledger.get("operations", {}).get(operation_id)
    if previous:
        if previous["request_hash"] != request_hash:
            raise RequestError("operation_id_conflict", 409)
        if action not in {"record", "resume"}:
            return {**previous["result"], "replayed": True}
    elif revision is not None and (revision != ledger["revision"] or token != repository.write_token(ledger)):
        raise RequestError("stale_revision", 409, revision=ledger["revision"])
    ledger.strict_accounts = True
    ledger.background_history = body.get("background_history", True)
    ledger.durable_history = True
    ledger.operation = {"id": operation_id, "reason": action, "evidence": {"kind": "request", "input": params,
                        "revision": ledger["revision"], "profile_token": ledger.profile_token}}
    if action in {"record", "resume"}:
        return _record(path, ledger, action, params, operation_id, request_hash)
    if action in {"update", "delete"}:
        result = _edit(ledger, action, params)
    elif action == "undo":
        result = _undo(path, ledger, params)
    elif action == "import":
        result = _import(ledger, params)
    else:
        result = _configure(ledger, action, params)
    if action in {"undo", "import"} and (not params.get("apply") or result.get("saved") is False):
        return {**result, "saved": False, "revision": ledger["revision"], "write_token": repository.write_token(ledger)}
    receipt = {**result, "operation_id": operation_id, "revision": ledger["revision"] + 1, "saved": True}
    ledger.setdefault("operations", {})[operation_id] = {"request_hash": request_hash, "result": receipt}
    common.save_ledger(path, ledger)
    return {**receipt, "history": ledger.history_status}


def execute(path, action, params, *, require_context=False):
    """Return a JSON-compatible result or raise RequestError. No CLI parsing or server needed."""
    if not isinstance(params, dict) or not isinstance(action, str) or action not in READS | WRITES:
        raise RequestError("unsupported_request")
    if params.keys() & {"sql", "ledger", "ledger_path", "path", "filename"}:
        raise RequestError("unsupported_fields")
    try:
        if action in READS:
            return _read(path, action, params)
        with ledger_lock(path):
            ledger = repository.load(path, create=False, current_only=True)
            result = _write(path, ledger, action, params, require_context)
            if result.get("replayed") and history.pending(path):
                result["history"] = {"state": "pending", "remote_synced": False}
        if result.get("saved", True) and not result.get("replayed"):
            history.flush_auto_sync(path)
        return result
    except RequestError:
        raise
    except mutations.DuplicateTransaction as exc:
        raise RequestError("likely_duplicate", 409, candidates=exc.candidates) from exc
    except repository.ConflictError as exc:
        raise RequestError("stale_revision", 409) from exc
    except (ValueError, SystemExit) as exc:
        if isinstance(exc.__cause__, repository.ConflictError) or "changed; reload" in str(exc):
            raise RequestError("stale_revision", 409) from exc
        raise RequestError(str(exc)) from exc
    except FileNotFoundError as exc:
        raise RequestError("ledger_not_found", 404) from exc
    except OSError as exc:
        raise RequestError("ledger_io_error", 500) from exc
