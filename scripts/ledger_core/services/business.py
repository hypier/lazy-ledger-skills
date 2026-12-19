"""Local JSON business boundary. The caller selects the book, never the payload."""
import uuid
from copy import deepcopy
from types import SimpleNamespace

from ..domain import vocabulary, work_funds
from ..domain.model import SCHEMA_VERSION
from ..domain.money import decimal_amount
from ..storage import change_history, repository
from ..storage.documents import ledger_lock
from . import analysis, common, habits, history, imports, mutations, proposals
from .analysis import affected_balances
from .interpretation import likely_duplicate_candidates, work_split_draft

READS = {"accounts", "transactions", "summary", "checkup", "month_check", "group", "overview", "todos", "rules",
         "preview", "work_funds", "workbench", "bill", "full_summary", "habits", "parse"}
WRITES = {"record", "resume", "update", "delete", "undo", "import", "set_rule", "set_budget",
          "add_account", "update_account", "delete_budget", "delete_rule", "set_category", "save_bill"}
GUARDS = {"operation_id", "expected_revision", "context_token", "background_history"}
TX_FIELDS = {"amount", "type", "category", "merchant", "note", "date", "occurred_at",
             "method", "account", "to_account", "excluded_from_totals"} | work_funds.FIELDS
ROW_FIELDS = ("id", "type", "source", "amount", "currency", "occurred_at", "category", "merchant", "note", "method",
              "account", "account_id", "to_account", "to_account_id", "advance", "excluded_from_totals",
              "relation", "related_transaction_id", "line", "splits", "custody_settlements")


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
    result = {key: row[key] for key in ROW_FIELDS if key in row}
    if work_funds.FIELDS & row.keys():
        from .evidence import sources_for
        result["sources"] = sources_for(row)
    return result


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


def _require_guards(revision, token):
    if type(revision) is not int or revision < 0:
        raise ValueError("expected_revision_required")
    if not isinstance(token, str) or not token:
        raise ValueError("context_token_required")


def _preview_change(ledger, params):
    """Run the normal validators on a disposable read-only snapshot. Never reserve a write ID."""
    revision, token = params.get("expected_revision"), params.get("context_token")
    _require_guards(revision, token)
    if revision != ledger["revision"] or token != repository.write_token(ledger):
        raise RequestError("stale_revision", 409, revision=ledger["revision"])
    target = params.get("target", "record")
    fields = {k: v for k, v in params.items() if k not in {"target", "expected_revision", "context_token"}}
    draft = deepcopy(ledger)
    draft.strict_accounts = draft.preview_only = True
    draft.background_history = False
    if target == "record":
        _only(fields, {"items", "original", "allow_duplicate"})
        result = _record(ledger.location, draft, target, fields, uuid.uuid4().hex, "preview")
        # The transaction ID is assigned on commit. Only part IDs are stable before then.
        for row in result["added"]:
            row.pop("id", None)
        return {"saved": False, "rows": result["added"], "batch_totals": result["batch_totals"]}
    if target == "update":
        result = _edit(draft, target, fields)
        return {"saved": False, "rows": [result["updated"]]}
    if target == "update_account" and "role" in fields:
        _only(fields, {"id", "role"})
        return {"saved": False, **_configure(draft, target, fields)}
    raise ValueError("unsupported_preview")


def _preview(ledger, params):
    if "target" in params or "items" in params:
        return _preview_change(ledger, params)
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
    return {**result, "revision": ledger["revision"], "write_token": repository.write_token(ledger),
            "snapshot_pending": history.pending(path)}


def _transaction_args(fields):
    args = dict.fromkeys(TX_FIELDS | {"currency", "confidence", "tags", "attachment", "source",
                                     "related_transaction_id", "relation", "id", "text", "advance"})
    args.update(remember=False, not_mine=False, exclude_from_totals=False, include_in_totals=False,
                allow_duplicate=False)
    args.update(fields)
    return SimpleNamespace(**args)


def _record(path, ledger, action, params, operation_id, request_hash, cli_args=None):
    if not cli_args and action == "resume":
        _only(params, {"resume_operation", "answers", "corrections"})
        if not _identity(params.get("resume_operation")):
            raise ValueError("resume_operation_required")
    elif not cli_args:
        _only(params, {"items", "original", "text", "save_clear", "allow_duplicate"})
        _strings(params, {"original", "text"})
        _flags(params, {"save_clear", "allow_duplicate"})
        if ("text" in params) == ("items" in params) or ("text" in params and not params["text"].strip()):
            raise ValueError("provide_items_or_text")
    args = cli_args or _transaction_args(params)
    if not cli_args:
        args.ledger = str(path)
        args.operation_id = operation_id
        args.expected_revision = ledger["revision"]
        args.context_token = repository.write_token(ledger)
        args.background_history = ledger.background_history
    result = mutations.add_to_ledger(args, ledger, request_hash=request_hash, compact=not cli_args)
    if cli_args:
        return result
    for key in ("added", "pending", "corrected"):
        if key in result:
            result[key] = [_row(row) for row in result[key]]
    return result


def _edit(ledger, action, params, cli_args=None):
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
        return {"deleted": before if cli_args else _row(before), "balances": affected_balances(ledger, [before])}
    fields = params.keys() - {"id"}
    if not fields or (not cli_args and fields - TX_FIELDS) or {"date", "occurred_at"} <= fields:
        raise ValueError("unsupported_transaction_fields")
    if not cli_args:
        _strings(params, fields - {"excluded_from_totals", "amount"} - work_funds.FIELDS)
    if any(not isinstance(params[key], list) for key in work_funds.FIELDS & fields):
        raise ValueError("invalid_allocation_list")
    _flags(params, {"excluded_from_totals"})
    if "amount" in params:
        decimal_amount(params["amount"])
    if fields & {"method", "account", "to_account", "excluded_from_totals"} and (
            current.get("related_transaction_id") or current.get("advance_settlements")
            or any(tx.get("related_transaction_id") == current["id"] for tx in ledger["transactions"])):
        raise ValueError("linked_transaction")
    args = cli_args or _transaction_args(params)
    if not cli_args:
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
    return {"updated": updated if cli_args else _row(updated), "balances": affected_balances(ledger, [before, updated])}


def _configure(ledger, action, params, cli_args=None):
    if action in {"delete_budget", "delete_rule"}:
        _only(params, {"id", "confirm"})
        if not _identity(params.get("id")) or params.get("confirm") is not True:
            raise ValueError("confirmation_required")
        if action == "delete_rule":
            matches = [h for h in ledger.get("habits", []) if params["id"] in (h.get("id"), h.get("phrase"))]
            if len(matches) != 1 or (not cli_args and matches[0].get("id") != params["id"]):
                raise ValueError("unknown_or_ambiguous_rule")
        change = mutations.delete_budget if action == "delete_budget" else mutations.delete_habit
        return {"deleted_" + action[7:]: change(ledger, SimpleNamespace(id=params["id"], phrase=None))}
    if action in {"save_bill", "set_category"}:
        fields = {"month", "title", "body"} if action == "save_bill" else {"id", "name", "icon", "parent"}
        _only(params, fields)
        _strings(params, fields)
        args = SimpleNamespace(**{**dict.fromkeys(fields), **params})
        if action == "save_bill":
            return {"bill": mutations.save_bill(ledger, args)}
        args.old_name = args.id
        return mutations.set_category(ledger, args)
    if action == "set_rule":
        fields = {"phrase", "amount", "category", "merchant", "account", "method", "type"}
        flags = {"pin", "unpin", "clear_amount"}
        _only(params, fields | flags | {"id", "confirm"})
        _flags(params, flags)
        _strings(params, (fields | {"id"}) - {"amount"})
        if (params.get("pin") and params.get("unpin") or params.get("clear_amount") and "amount" in params):
            raise ValueError("conflicting_rule_fields")
        if "id" in params and not any(h.get("id") == params["id"] for h in ledger.get("habits", [])):
            raise ValueError("unknown_rule")
        if params.get("confirm") is not True:
            raise ValueError("confirmation_required")
        if (not (params.keys() & (fields - {"phrase"}) or any(params.get(f) for f in flags))
                or not params.keys() & {"phrase", "id"}
                or any(not params[k].strip() for k in params.keys() & (fields - {"amount"}))):
            raise ValueError("rule_fields_required")
        if "method" in params and params["method"] not in vocabulary.VALID_METHODS:
            raise ValueError("invalid_method")
        if "type" in params and params["type"] not in vocabulary.VALID_TYPES:
            raise ValueError("invalid_type")
        common.validate_category(ledger, params.get("category"))
        if "amount" in params:
            params = {**params, "amount": float(decimal_amount(params["amount"]))}
        args = SimpleNamespace(**{**dict.fromkeys(fields | flags | {"id"}), **params})
        rule = mutations.set_habit(ledger, args)
        if cli_args:
            return {"rule": rule}
        return {"rule": {key: rule[key] for key in fields | {"id", "account_id", "amount_locked"} if key in rule}}
    if action == "set_budget":
        fields = {"category", "amount", "month"}
        _only(params, fields)
        _strings(params, fields - {"amount"})
        args = SimpleNamespace(**{**dict.fromkeys(fields), **params})
        args.amount = float(decimal_amount(args.amount))
        return {"budget": mutations.set_budget(ledger, args)}
    fields = {"id", "name", "type", "opening", "default", "role"}
    if action == "update_account":
        fields.update({"archive", "unarchive"})
        if not _identity(params.get("id")):
            raise ValueError("account_id_required")
    _only(params, fields)
    _flags(params, {"archive", "unarchive", "default"})
    _strings(params, {"id", "name", "type", "role"})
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
    if ledger["operations"][target]["result"].keys() & {"rule", "deleted_rule", "account", "category"}:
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


def _write(path, ledger, action, body, require_context, cli_args=None):
    creating = cli_args and ledger.file_digest is None
    if (ledger["schema_version"] != SCHEMA_VERSION or not ledger.get("ledger_id")
            or not creating and (not ledger.profile_token or not ledger.runtime_token)):
        raise ValueError("migration_required")
    # Only a trusted, local argparse invocation can bind legacy flags inside
    # this lock. Never infer a missing guard from JSON or HTTP input.
    if cli_args:
        body = {"operation_id": "op_" + uuid.uuid4().hex, "background_history": False,
                "expected_revision": ledger["revision"], "context_token": repository.write_token(ledger), **body}
    _flags(body, {"background_history", "apply"})
    operation_id = body.get("operation_id")
    if not _identity(operation_id):
        raise ValueError("operation_id_required")
    params = {key: value for key, value in body.items() if key not in GUARDS}
    revision, token = body.get("expected_revision"), body.get("context_token")
    if (require_context or action != "record" or params.get("allow_duplicate")
            or body.keys() & {"expected_revision", "context_token"}):
        _require_guards(revision, token)
    flag_record = cli_args and action in {"record", "resume"}
    request_hash = repository.fingerprint(mutations.record_input(cli_args) if flag_record
                                          else [action, params, revision, token])
    previous = ledger.get("operations", {}).get(operation_id)
    if previous:
        if previous["request_hash"] != request_hash:
            raise RequestError("operation_id_conflict", 409)
        if action not in {"record", "resume"}:
            return {**previous["result"], "replayed": True}
    elif revision is not None and (revision != ledger["revision"] or token != repository.write_token(ledger)):
        if flag_record:
            raise ValueError("Ledger or rules changed; reload context")
        raise RequestError("stale_revision", 409, revision=ledger["revision"])
    ledger.strict_accounts = True
    ledger.background_history = body.get("background_history", True)
    ledger.durable_history = True
    ledger.operation = {"id": operation_id, "reason": action, "evidence": {"kind": "request", "input": params,
                        "revision": ledger["revision"], "profile_token": ledger.profile_token}}
    if action in {"record", "resume"}:
        return _record(path, ledger, action, params, operation_id, request_hash, cli_args)
    if action in {"update", "delete"}:
        result = _edit(ledger, action, params, cli_args)
    elif action == "undo":
        result = _undo(path, ledger, params)
    elif action == "import":
        result = _import(ledger, params)
    else:
        result = _configure(ledger, action, params, cli_args)
    if action in {"undo", "import"} and (not params.get("apply") or result.get("saved") is False):
        return {**result, "saved": False, "revision": ledger["revision"], "write_token": repository.write_token(ledger)}
    receipt = {**result, "operation_id": operation_id, "revision": ledger["revision"] + 1, "saved": True}
    ledger.setdefault("operations", {})[operation_id] = {"request_hash": request_hash, "result": receipt}
    common.save_ledger(path, ledger)
    if cli_args and action in {"update", "set_rule"}:
        habits.write_habit_memory(path, ledger, force=action == "set_rule")
    return {**receipt, "history": ledger.history_status}


def execute(path, action, params, *, require_context=False, cli_args=None):
    """Return a JSON-compatible result or raise RequestError. No CLI parsing or server needed."""
    if not isinstance(params, dict) or not isinstance(action, str) or action not in READS | WRITES:
        raise RequestError("unsupported_request")
    if cli_args and (require_context or str(cli_args.ledger) != str(path)):
        raise RequestError("invalid_command_context")
    if params.keys() & {"sql", "ledger", "ledger_path", "path", "filename"}:
        raise RequestError("unsupported_fields")
    try:
        if action in READS:
            return _read(path, action, params, cli_args)
        with ledger_lock(path):
            options = {}
            if cli_args:
                options["currency"] = getattr(cli_args, "currency", None) or "CNY"
            create = bool(cli_args and action in {"record", "set_budget", "set_category", "add_account", "save_bill", "set_rule"})
            ledger = repository.load(path, create=create, current_only=True, **options)
            result = _write(path, ledger, action, params, require_context, cli_args)
            if cli_args and cli_args.command == "record":
                cli_args.result_ledger = ledger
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
