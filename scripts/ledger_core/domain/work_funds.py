"""Work allocations belong to cash rows. Only outgoing rows own settlement links."""
from datetime import datetime
from decimal import Decimal

from .money import decimal_amount
from .sources import REFERENCE_FIELDS, source_ids


FIELDS = {"splits", "custody_settlements"}
CASH_FIELDS = ("type", "amount", "currency", "occurred_at", "account_id", "to_account_id",
               "source", "excluded_from_totals", *REFERENCE_FIELDS)


def _identity(value):
    return isinstance(value, str) and value == value.strip() and 0 < len(value) <= 100


def _amount(value):
    """Do not round a split into balance or silently lose cents at the JSON boundary."""
    amount = decimal_amount(value)
    if amount <= 0 or amount != Decimal(str(value)) or decimal_amount(float(amount)) != amount:
        raise ValueError("Work fund amounts must be positive and exact to cents")
    return amount


def _parts(field, items):
    if not isinstance(items, list) or not items:
        raise ValueError(f"{field} must be a nonempty list")
    seen = set()
    for part in items:
        if not isinstance(part, dict):
            raise ValueError(f"Invalid {field} item")
        if field == "splits":
            key = part.get("id")
            if (not _identity(key) or part.get("kind") not in ("income", "custody")
                    or part.keys() - {"id", "kind", "amount", "member_id"}):
                raise ValueError("Invalid split identity or kind")
            if "member_id" in part and (part["kind"] != "income" or not _identity(part["member_id"])):
                raise ValueError("Only income can have an explicit member")
        else:
            key = (part.get("incoming_id"), part.get("split_id"))
            if not all(map(_identity, key)) or part.keys() != {"incoming_id", "split_id", "amount"}:
                raise ValueError("Invalid custody settlement")
        if key in seen:
            raise ValueError(f"Duplicate {field} identity")
        seen.add(key)
        yield part, _amount(part.get("amount"))


def normalize(row, aliases):
    """Normalize only explicit new fields, without deriving attribution from the parent."""
    for field in FIELDS & row.keys():
        _amount(row.get("amount"))
        parts = [{**part, "amount": float(amount)} for part, amount in _parts(field, row[field])]
        if field == "custody_settlements":
            for part in parts:
                part["incoming_id"] = aliases.get(part["incoming_id"], part["incoming_id"])
        row[field] = parts


def validate_role(role):
    if role not in ("household", "work"):
        raise ValueError("Invalid account role")


def validate_allocations(accounts, rows):
    """Validate both caps across the whole book, independent of row order or month."""
    for account in accounts.values():
        validate_role(account.get("role", "household"))
    annotated = [r for r in rows if not FIELDS.isdisjoint(r)]
    if not annotated:
        return
    # An imported reference may also occur on an older row under bank_statement_ref
    # or another provider-specific key. Never allocate a second copy of that movement.
    owners = {key: row["id"] for row in annotated for key in source_ids(row)}
    if owners and any(owners[key] != row["id"] for row in rows for key in source_ids(row) if key in owners):
        raise ValueError("Work fund source identifies multiple transactions")
    referenced = {r.get("related_transaction_id") for r in rows if r.get("related_transaction_id")}
    remaining = {}
    outgoing = []
    for row in annotated:
        if (row.get("related_transaction_id") or row.get("relation") or row.get("advance")
                or row["id"] in referenced or row.get("balance_effect") is False):
            raise ValueError("Work allocations need an independent cash movement")
        source = accounts.get(row.get("account_id"))
        target = accounts.get(row.get("to_account_id"))
        if not source or source.get("archived") or (target and target.get("archived")):
            raise ValueError("Work allocations require active accounts")
        if "splits" in row:
            total = _amount(row["amount"])
            if (row["type"] != "transfer" or source.get("role") != "work" or not target
                    or target.get("role") == "work" or "custody_settlements" in row):
                raise ValueError("Splits require a work to household transfer")
            for part, amount in _parts("splits", row["splits"]):
                total -= amount
                if part["kind"] == "custody":
                    remaining[row["id"], part["id"]] = (row, amount)
            if total:
                raise ValueError("Split amounts must equal the cash movement")
        else:
            if not ((row["type"] == "expense" and not target)
                    or (row["type"] == "transfer" and target and target.get("role") == "work")):
                raise ValueError("Custody must leave the household")
            outgoing.append(row)
    for row in outgoing:
        available = _amount(row["amount"])
        paid_at = datetime.fromisoformat(row["occurred_at"]).astimezone()
        for part, amount in _parts("custody_settlements", row["custody_settlements"]):
            key = (part["incoming_id"], part["split_id"])
            if key not in remaining:
                raise ValueError("Unknown incoming custody split")
            incoming, pending = remaining[key]
            if row["account_id"] != incoming["to_account_id"]:
                raise ValueError("Custody must leave the receiving account")
            if paid_at < datetime.fromisoformat(incoming["occurred_at"]).astimezone():
                raise ValueError("Settlement precedes its receipt")
            if amount > pending or amount > available:
                raise ValueError("Settlement exceeds pending custody or outgoing amount")
            available -= amount
            remaining[key] = (incoming, pending - amount)


def protect_changes(rows, changes, *, undo_of=None, history=()):
    """Check before images as well as the final graph. Links are append-only until undo."""
    linked = None
    for change in changes:
        if change.get("collection", "transactions") != "transactions":
            continue
        before, after = change.get("before"), change.get("after") or {}
        if not before or not (FIELDS & (before.keys() | after.keys())):
            continue
        old = before.get("custody_settlements", [])
        if old and after.get("custody_settlements", [])[:len(old)] != old:
            # A client-supplied undo_of on a proposal is not itself proof of reversal.
            if not undo_of or not any(
                event.get("id") == undo_of and any(
                    delta.get("collection") == "transactions" and delta.get("after") == before
                    and (delta.get("before") or {}) == after for delta in event["changes"])
                for event in history
            ):
                raise ValueError("Undo the settlement before removing or changing it")
        if before.get("splits") != after.get("splits"):
            if linked is None:
                linked = {part["incoming_id"] for row in rows for part in row.get("custody_settlements", [])}
            if before["id"] in linked:
                raise ValueError("Undo linked settlements before changing splits")
        if after and (any(before.get(key) != after.get(key) for key in CASH_FIELDS)
                      or any(item not in after.get("sources", []) for item in before.get("sources", []))):
            raise ValueError("Work allocations cannot change the underlying cash movement or source")
