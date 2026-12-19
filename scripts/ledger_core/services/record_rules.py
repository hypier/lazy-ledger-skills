"""Resolve missing fields on a structured event without splitting its evidence."""
import re

from ..domain.sources import transfer_hint
from ..domain.vocabulary import CARD_SUFFIX_RE, INCOME_ONLY_CATEGORIES, METHOD_LABELS, MISSING_AMOUNT_RE
from . import common, habits, interpretation


def resolve(ledger, item, index):
    row = dict(item)
    note = common.apply_aliases_to_text(ledger, row.get("note", ""))
    merchant = common.apply_aliases_to_text(ledger, row.get("merchant", ""))
    if merchant:
        row["merchant"] = merchant
    rule = habits.match_habit(ledger, note, merchant) or {}
    decision = interpretation.classify_event_detailed(note)
    implied = decision["type"]
    if decision["event"] == "unconfirmed_repayment":
        raise ValueError("repayment_confirmation_required")
    if "type" not in row:
        if row.get("category") in INCOME_ONLY_CATEGORIES:
            implied = "income"
        elif row.get("category") == "转账":
            implied = "transfer"
        elif decision["event"] in {"spending", "unknown_spending"}:
            implied = rule.get("type", implied)
        if decision["event"] == "unknown_spending" and not (row.get("category") or rule.get("type") or rule.get("category")):
            raise ValueError(f"Item {index} needs a confirmed type")
        row["type"] = implied
    if transfer_hint(note) and row["type"] != "transfer":
        raise ValueError("transfer_confirmation_required")
    if row["type"] == "transfer" and not (item.get("account") and item.get("to_account")):
        raise ValueError("transfer_accounts_required")
    # A note such as 代付 must not invent an advance on an explicit custody payment.
    if row["type"] == "expense" and decision["flags"].get("advance") and not row.get("custody_settlements"):
        row.setdefault("advance", "open")
    if "method" in row:
        row["method"] = {v: k for k, v in METHOD_LABELS.items()}.get(row["method"], row["method"])
    if rule.get("type", "expense") != row["type"] or row.get("advance") or row["type"] == "transfer":
        rule = {}
    used = []
    if "amount" not in row:
        if not rule.get("amount_locked") or not rule.get("amount") or MISSING_AMOUNT_RE.search(note):
            raise ValueError("amount_confirmation_required")
        row["amount"] = rule["amount"]
        used.append("amount")
    if "merchant" not in row and rule.get("merchant"):
        row["merchant"] = rule["merchant"]
        used.append("merchant")
    if not row.get("category"):
        preferred = common.preferred_category(ledger, row.get("merchant"), None)
        if rule.get("category"):
            row["category"] = rule["category"]
            used.append("category")
        elif preferred and row["type"] == "expense":
            row.update(category=preferred, _merchant_category=True)
        elif row["type"] == implied == "expense" and decision["category"]:
            row["category"] = decision["category"]
    suffixes = CARD_SUFFIX_RE.findall(note)
    if not row.get("account") and suffixes:
        digits = re.search(r"\d{4}", suffixes[0])[0]
        candidates = [a for a in common.visible_accounts(ledger) if a["type"] in ("bank", "credit")
                      and digits in re.findall(r"(?<!\d)\d{4}(?!\d)", a["name"])]
        if len(suffixes) != 1 or len(candidates) != 1:
            raise ValueError("account_confirmation_required")
        row["account"] = candidates[0]["id"]
    if not row.get("account") and not row.get("method"):
        if rule.get("account_id") or rule.get("account"):
            row["account"] = rule.get("account_id") or rule["account"]
            used.append("account_id")
        if rule.get("method"):
            row["method"] = rule["method"]
            used.append("method")
    if used:
        row["_habit"] = {"id": rule["id"], "phrase": rule["phrase"], "fields": used,
                         "amount_from_habit": "amount" in used}
    return row
