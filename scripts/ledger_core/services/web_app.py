"""Trusted local application adapter; financial work stays in the shared core."""
import copy
import re
from datetime import date

from ..domain.money import decimal_amount
from ..storage import repository
from ..storage.documents import atomic_write_json, ledger_lock, read_json
from . import common, profile, proposals, reports


class AppError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.status = code, status


def capabilities():
    from pathlib import Path
    root = Path(__file__).resolve().parents[3] / "assets" / "app"
    return {"available": all((root / name).is_file() for name in ("index.html", "app.js", "app.css")),
            "command": "app", "local_only": True, "read_only": False,
            "requires": ["python>=3.9", "loopback_server", "browser_javascript"],
            "host_support_verified": False}


def protected(ledger, row):
    return bool(row.get("advance") or row.get("relation") or row.get("related_transaction_id")
                or row.get("writeoff_transaction_id") or row.get("advance_settlements")
                or any(r.get("related_transaction_id") == row["id"] for r in ledger["transactions"]))


def snapshot(path, query):
    ledger = repository.load(path, create=False)
    today = date.today()
    start = query.get("start") or today.replace(day=1).isoformat()
    end = query.get("end") or today.isoformat()
    report = reports.from_ledger(ledger, start=start, end=end)
    rows = report["transactions"]
    for key in ("type", "category"):
        if query.get(key):
            rows = [r for r in rows if r.get(key) == query[key]]
    if query.get("account"):
        rows = [r for r in rows if query["account"] in (r.get("account_id"), r.get("to_account_id"))]
    if query.get("query"):
        needle = query["query"].casefold()
        rows = [r for r in rows if needle in " ".join(str(r.get(k) or "") for k in
                ("id", "merchant", "note", "category", "account", "to_account")).casefold()]
    rows = sorted(rows, key=lambda r: (r["occurred_at"], r["id"]), reverse=True)
    try:
        page = max(1, int(query.get("page", 1)))
    except ValueError as exc:
        raise AppError("invalid_page", "页码不正确。") from exc
    count = len(rows)
    page = min(page, max(1, (count + 49) // 50))
    visible = []
    for row in rows[(page - 1) * 50:page * 50]:
        item = {k: row.get(k, "") for k in ("id", "type", "occurred_at", "category", "merchant", "note",
                "account_id", "account", "to_account_id", "to_account", "relation", "advance")}
        item.update(amount=f"{decimal_amount(row['amount']):.2f}", editable=not protected(ledger, row),
                    excluded=bool(row.get("excluded_from_totals")))
        visible.append(item)
    metrics = report["metrics"]
    # Overview belongs to the date range; row filters do not relabel its totals.
    return {"context": proposals.context_token(ledger), "ledger_name": path.stem,
            "currency": ledger["currency"], "period": report["period"], "generated_at": report["generated_at"],
            "coverage": {k: report["coverage"][k] for k in ("recorded_rows", "unassigned_rows", "unknown_openings", "complete")},
            "totals": {k: f"{decimal_amount(v):.2f}" for k, v in metrics["totals"].items()},
            "income_basis": metrics.get("income_basis"),
            "categories": sorted(common.known_category_names(ledger)),
            "accounts": [{"id": a["id"], "name": a["name"], "balance": f"{decimal_amount(a['balance']):.2f}",
                          "opening_confirmed": a["opening_confirmed"]} for a in metrics["accounts"]],
            "by_category": {k: f"{decimal_amount(v):.2f}" for k, v in metrics["by_category"].items()}, "transactions": visible,
            "pagination": {"page": page, "pages": max(1, (count + 49) // 50), "count": count}}


def form_fields(ledger, fields):
    allowed = {"type", "amount", "category", "merchant", "note", "date", "account", "to_account"}
    if not isinstance(fields, dict) or set(fields) - allowed or any(not isinstance(v, str) for v in fields.values()):
        raise AppError("invalid_fields", "记账字段不正确，请重新填写。")
    fields = {k: v.strip() for k, v in fields.items()}
    for key in ("account", "to_account", "merchant", "note"):
        fields.setdefault(key, "")
    if fields.get("type") not in {"expense", "income", "transfer"}:
        raise AppError("unsupported_type", "退款和往来结算请在聊天中处理。")
    if decimal_amount(fields.get("amount")) <= 0:
        raise AppError("invalid_amount", "金额必须大于零。")
    date.fromisoformat(fields.get("date", ""))
    common.validate_category(ledger, fields.get("category"))
    if any(len(fields.get(k, "")) > limit for k, limit in (("merchant", 200), ("note", 2000))):
        raise AppError("too_long", "商户或备注过长。")
    for key in ("account", "to_account"):
        if fields.get(key):
            account = common.find_account(ledger, fields[key])
            if not account or account.get("archived"):
                raise AppError("invalid_account", "账户不存在或已归档，请刷新后选择。")
            fields[key] = account["id"]
    if fields["type"] == "transfer":
        if not fields.get("account") or not fields.get("to_account") or fields["account"] == fields["to_account"]:
            raise AppError("invalid_transfer", "转账需要两个不同的账户。")
        fields["category"] = "转账"
    else:
        fields["to_account"] = ""
    return fields


def mutate(path, request):
    """Bind a retry to its exact request before committing; never overwrite stale UI."""
    if not isinstance(request, dict) or set(request) - {"operation_id", "context", "action", "fields", "id", "allow_duplicate"}:
        raise AppError("invalid_request", "请求格式不正确。")
    identity = request.get("operation_id", "")
    if not isinstance(identity, str) or not re.fullmatch(r"web_[a-zA-Z0-9_-]{16,80}", identity):
        raise AppError("invalid_operation", "缺少有效的操作编号。")
    if not isinstance(request.get("context"), dict):
        raise AppError("missing_context", "请先刷新账本。", 409)
    if not isinstance(request.get("action"), str):
        raise AppError("invalid_action", "不支持此操作。")
    if "allow_duplicate" in request and type(request["allow_duplicate"]) is not bool:
        raise AppError("invalid_request", "重复记录选项不正确。")
    target = profile.runtime_dir(path) / "work" / "web-requests" / (identity + ".json")
    digest = repository.fingerprint(request)
    with ledger_lock(path):
        ledger = repository.load(path, create=False)
        saved = read_json(target) if target.exists() else None
        if saved and saved["request_hash"] != digest:
            raise AppError("operation_reused", "操作编号已用于其他内容，请重新提交。", 409)
        previous = ledger.get("operations", {}).get(identity)
        if previous:
            if not saved:
                raise AppError("operation_reused", "该操作编号已存在，请重新提交。", 409)
            return {"saved": True, "operation_id": identity, "revision": ledger["revision"], "replayed": True}
        if proposals.context_token(ledger) != request["context"]:
            raise AppError("stale_context", "账本或记账规则已更新。请刷新并核对后重新提交，当前输入已保留。", 409)
        action = request.get("action")
        if action in {"add", "update", "delete", "undo"}:
            if saved and saved.get("proposal"):
                proposal = saved["proposal"]
            else:
                if action == "add":
                    from .interpretation import likely_duplicate_candidates
                    fields = form_fields(ledger, request.get("fields"))
                    fields["occurred_at"] = common.parse_when(fields.pop("date"))
                    row = proposals.normalize_row(ledger, fields)
                    # Form choices are explicit facts: never reinterpret notes or
                    # replace an explicitly unassigned account with a default.
                    if not request.get("allow_duplicate") and likely_duplicate_candidates(ledger["transactions"], row):
                        raise AppError("likely_duplicate", "已有相似记录。请核对是否是另一笔真实交易。", 409)
                    row["field_evidence"] = {key: {"kind": "user", "value": row[key], "source": "local_web_app"}
                        for key in ("amount", "type", "category", "merchant", "occurred_at", "account_id", "to_account_id") if row.get(key)}
                    proposal = proposals.prepare(path, {"reason": "网站记账", "operations": [{"action": "add", "after": row}],
                        "evidence": {"kind": "user", "source": "local_web_app"}}, persist=False, expected_context=request["context"])
                elif action == "undo":
                    proposal = proposals.undo(path, request.get("id"), apply=False)
                else:
                    row = next((r for r in ledger["transactions"] if r["id"] == request.get("id")), None)
                    if row is None:
                        raise AppError("not_found", "这条记录已经不存在，请刷新。", 404)
                    if protected(ledger, row):
                        raise AppError("linked_record", "这笔记录涉及退款或往来结算，请在聊天中协调修改。", 409)
                    op = {"action": action, "id": row["id"]}
                    if action == "update":
                        fields = form_fields(ledger, request.get("fields"))
                        fields["occurred_at"] = (row["occurred_at"] if fields.pop("date") == row["occurred_at"][:10]
                                                  else common.parse_when(request["fields"]["date"]))
                        # Empty account is explicit; remove the old identity as well.
                        op["unset"] = [k for name, key in (("account", "account_id"), ("to_account", "to_account_id"))
                                       if not fields[name] for k in (name, key)]
                        op["set"] = fields
                    proposal = proposals.prepare(path, {"reason": "网站" + ("修改记录" if action == "update" else "删除记录"),
                        "operations": [op], "evidence": {"kind": "user", "source": "local_web_app"}},
                        persist=False, expected_context=request["context"])
                proposal = copy.deepcopy(proposal)
                proposal["id"] = identity
                proposal["digest"] = repository.fingerprint({k: v for k, v in proposal.items() if k != "digest"})
                atomic_write_json(target, {"request_hash": digest, "proposal": proposal})
            proposals.commit(path, proposal)
        else:
            raise AppError("invalid_action", "不支持此操作。")
        return {"saved": True, "operation_id": identity, "revision": repository.load(path)["revision"], "replayed": False}
