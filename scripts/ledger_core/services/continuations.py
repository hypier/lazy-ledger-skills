"""Partial records and corrections scoped to one immutable operation receipt."""
import copy
import hashlib
import re

from ..domain.metrics import summarize
from ..domain.model import now_iso
from ..domain.money import decimal_amount
from ..domain.sources import source_ids
from ..domain.vocabulary import (ADVANCE_KEYWORDS, INCOME_ONLY_CATEGORIES, MISSING_AMOUNT_RE,
                                 REIMBURSE_EXPECTED_KEYWORDS, REIMBURSE_INCOME_KEYWORDS,
                                 REPAYMENT_INCOME_KEYWORDS, VALID_METHODS)
from . import reporting_basis
from .common import apply_account_fields, validate_category, validate_confidence
from .interpretation import extract_amount, likely_duplicate_candidates
from .proposals import mark_corrections

_DEPENDENT = re.compile(r"合计|总计|一共|总价|共计|总额|合共|总共|加起来|一起[花用付]|共[花用付]|还差|剩下|"
                        r"共\s*[¥￥\d一二三四五六七八九十]|找零|其中|分摊|平摊|拆分|"
                        r"垫[付款]|退款|还款|还我|偿还|转账|调拨|冲销|(?<![a-z])AA(?![a-z])", re.I)
_SETTLEMENTS = ADVANCE_KEYWORDS + REIMBURSE_EXPECTED_KEYWORDS + REIMBURSE_INCOME_KEYWORDS + REPAYMENT_INCOME_KEYWORDS
_FIELDS = ("type", "note", "merchant", "occurred_at", "category", "currency", "source",
           "method", "account_id", "account", "account_reason", "confidence", "tags")


def _note(row):
    return MISSING_AMOUNT_RE.sub("", row.get("note") or "").strip(" ，,。")


def can_save_clear(text, rows):
    """Preview and commit use the same conservative rule for splitting a batch."""
    missing = [row for row in rows if row.get("amount") is None]
    evidence = " ".join([text or "", *(row.get(key) or "" for row in rows for key in ("note", "merchant"))])
    return (0 < len(missing) < len(rows) and not _DEPENDENT.search(evidence)
            and not any(word in evidence for word in _SETTLEMENTS)
            and all(_note(row) or row.get("merchant") for row in missing)
            and all(row.get("type") in ("expense", "income")
                    and not any(row.get(k) for k in ("advance", "related_transaction_id", "relation",
                                                     "excluded_from_totals", "_unresolved_card", "to_account"))
                    for row in rows))


def validate_request(args):
    """Require a versioned intent. Global edits must not override any other line."""
    if not getattr(args, "operation_id", None) or args.expected_revision is None or not getattr(args, "context_token", None):
        raise SystemExit("Follow-up recording requires an operation ID, revision and context token")
    fields = ("amount", "type", "category", "merchant", "note", "method", "account", "to_account",
              "date", "occurred_at", "tags", "confidence", "advance", "attachment", "id", "currency",
              "related_transaction_id", "relation")
    if any(getattr(args, key, None) is not None for key in fields) or any(
            getattr(args, key, False) for key in ("remember", "allow_duplicate", "exclude_from_totals",
                                                  "include_in_totals", "not_mine")):
        raise SystemExit("Do not override fields across a partial batch")
    if getattr(args, "resume_operation", None):
        if args.text or args.source or hasattr(args, "items") or getattr(args, "save_clear", False):
            raise SystemExit("Resume a receipt without new text, source or items")
    elif (not getattr(args, "save_clear", False) or not (args.text or hasattr(args, "items"))
          or hasattr(args, "answers") or hasattr(args, "corrections")):
        raise SystemExit("Use --save-clear with text or items, or --resume-operation with answers or corrections")


def separate(ledger, text, proposals, source):
    if not can_save_clear(text, proposals):
        raise SystemExit("Only independent purchases or income with missing amounts can be saved separately")
    ready, pending = [], []
    for line, row in enumerate(proposals, 1):
        if row.get("amount") is not None:
            ready.append((line, row))
            continue
        validate_category(ledger, row.get("category"))
        validate_confidence(row.get("confidence"))
        if row.get("method") and row["method"] not in VALID_METHODS:
            raise SystemExit("Invalid pending payment method")
        row = apply_account_fields(dict(row), ledger, infer_route=False)
        row["source"] = source or row.get("source") or "text"
        pending.append({"line": line, **{k: row[k] for k in _FIELDS if row.get(k) is not None}})
    return ready, pending


def _receipts(ledger):
    return {key: op["result"] for key, op in ledger.get("operations", {}).items()
            if isinstance(op, dict) and isinstance(op.get("result"), dict)
            and isinstance(op["result"].get("added"), list)}


def pending_entries(ledger):
    """Project unresolved lines from original receipts without mutating retry results."""
    receipts = _receipts(ledger)
    roots = {key: result for key, result in receipts.items()
             if result.get("pending") and not result.get("continued_from")}
    if not roots:
        return []
    live = {tx["id"] for tx in ledger["transactions"]}
    live.update(key for key, target in ledger.get("identity_aliases", {}).items() if target in live)
    reopened = {op["result"]["reopened_skips_for"] for op in ledger["operations"].values()
                if isinstance(op, dict) and isinstance(op.get("result"), dict) and op["result"].get("reopened_skips_for")}
    answered = set()
    for key, result in receipts.items():
        parent = result.get("continued_from")
        if parent in roots:
            if key not in reopened:
                answered.update((parent, line) for line in result.get("skipped_lines", []))
            # Undo removes the new row but leaves its original retry receipt intact.
            answered.update((parent, line) for line, tx in zip(result["saved_lines"], result["added"])
                            if tx["id"] in live)
    entries = []
    for key, root in roots.items():
        if not any(tx["id"] in live for tx in root["added"]):
            continue  # The original operation was undone or removed.
        pending = [p for p in root["pending"] if (key, p["line"]) not in answered]
        if pending:
            entries.append({"operation_id": key, "pending": pending})
    return entries


def _by_line(items, fields):
    if not isinstance(items, list):
        raise SystemExit("Provide a list of answers or corrections")
    result = {}
    for item in items:
        if not isinstance(item, dict) or not set(item) <= fields | {"line"} or not set(item) & fields:
            raise SystemExit("Invalid answer or correction fields")
        line = item.get("line")
        if type(line) is not int or line <= 0 or line in result:
            raise SystemExit("Each receipt line must be a unique positive integer")
        result[line] = item
    return result


def _correction(ledger, original, fields, parent, line):
    row = next((tx for tx in ledger["transactions"] if tx["id"] == original["id"]), None)
    if row != original:
        raise SystemExit("Receipt row was edited or removed. Review the current transaction before correcting it")
    if (row["type"] not in ("expense", "income") or row.get("advance") or row.get("sources") or source_ids(row)
            or row.get("related_transaction_id") or row.get("source") == "import"
            or any(tx.get("related_transaction_id") == row["id"] for tx in ledger["transactions"])):
        raise SystemExit("Linked or imported transactions need a coordinated correction")
    updated = copy.deepcopy(row)
    if "amount" in fields:
        try:
            amount = decimal_amount(fields["amount"])
        except ValueError as exc:
            raise SystemExit("Invalid corrected amount") from exc
        if amount <= 0:
            raise SystemExit("Corrected amount must be positive")
        updated["amount"] = float(amount)
    if "category" in fields:
        category = fields["category"]
        if (not isinstance(category, str) or not category or category == "转账"
                or category in INCOME_ONLY_CATEGORIES and row["type"] != "income"):
            raise SystemExit("Invalid correction category")
        updated["category"] = validate_category(ledger, category)
    if updated == row:
        raise SystemExit("The receipt already has this value")
    mark_corrections(row, updated, {"kind": "user", "operation_id": parent, "line": line})
    updated["updated_at"] = now_iso()
    return updated


def resume(ledger, args):
    receipt = _receipts(ledger).get(args.resume_operation)
    if not receipt:
        raise SystemExit("No matching record receipt in this ledger")
    parent = receipt.get("continued_from") or args.resume_operation
    answers = _by_line(getattr(args, "answers", []), {"amount", "skip"})
    edits = _by_line(getattr(args, "corrections", []), {"amount", "category"})
    if not answers and not edits:
        raise SystemExit("Supply at least one answer or correction")
    lines = receipt.get("saved_lines", range(1, len(receipt["added"]) + 1))
    saved = dict(zip(lines, receipt["added"]))
    pending = next((entry["pending"] for entry in pending_entries(ledger) if entry["operation_id"] == parent), [])
    if answers.keys() - {p["line"] for p in pending} or edits.keys() - saved.keys():
        raise SystemExit("Receipt line is missing, already completed or outside this operation")
    ready, skipped = [], []
    for draft in pending:
        line = draft["line"]
        if line not in answers:
            continue
        answer = answers[line]
        if "skip" in answer:
            if answer["skip"] is not True or "amount" in answer:
                raise SystemExit("Choose an amount or explicitly skip this line")
            skipped.append(line)
        else:
            if type(answer["amount"]) not in (str, int, float) or answer["amount"] == "":
                raise SystemExit("A pending line needs a positive amount")
            ready.append((line, {**draft, "amount": answer["amount"], "note": _note(draft)}))
    corrections = [_correction(ledger, saved[line], fields, parent, line) for line, fields in edits.items()]
    # Check the final state, so two changes neither collide silently nor block a valid swap.
    if corrections:
        replacements = {row["id"]: row for row in corrections}
        for line, row in zip(edits, corrections):
            if row["amount"] == saved[line]["amount"]:
                continue
            others = (replacements.get(tx["id"], tx) for tx in ledger["transactions"] if tx["id"] != row["id"])
            candidate = row
            if saved[line].get("field_evidence", {}).get("amount", {}).get("kind") == "parsed_text":
                # The original text still has the old amount, e.g. 打车12 and 打车36.
                _, label = extract_amount(row.get("note") or "")
                if label.strip():
                    candidate = {**row, "note": label.strip()}
            if likely_duplicate_candidates(others, candidate):
                raise SystemExit("Correction may duplicate another transaction. Review the two rows first")
    return parent, ready, [p for p in pending if p["line"] not in answers], corrections, skipped


def answer_id(ledger, parent, line, when):
    # Two devices resolving the same missing line must conflict on a common ID.
    key = f"{ledger['ledger_id']}/{parent}/{line}".encode()
    return "tx_" + when[:10].replace("-", "") + "_" + hashlib.sha256(key).hexdigest()[:20]


def batch_totals(ledger, added, parent=None):
    if not parent:
        return reporting_basis.apply(summarize(added), added, getattr(ledger, "profile", {}))["totals"]
    ids = {row["id"] for row in added}
    for key, result in _receipts(ledger).items():
        if key == parent or result.get("continued_from") == parent:
            ids.update(tx["id"] for tx in result["added"])
    ids = {ledger.get("identity_aliases", {}).get(key, key) for key in ids}
    rows = [tx for tx in ledger["transactions"] if tx["id"] in ids]
    return reporting_basis.apply(summarize(rows), rows, getattr(ledger, "profile", {}))["totals"]
