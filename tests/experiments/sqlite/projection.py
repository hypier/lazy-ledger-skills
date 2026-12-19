"""Two derived statistics. Store cents only, leave accounting decisions to the core."""
from decimal import Decimal

from ledger_core.domain.metrics import account_balances, month_key
from ledger_core.domain.money import decimal_amount
from ledger_core.domain.semantics import counts_as
from ledger_core.services.analysis import month_trend
from ledger_core.storage.repository import fingerprint

VERSION = 1
FIELDS = ("balance", "inflow", "outflow")


def cents(value):
    return int(decimal_amount(value) * 100)


def adjust(result, ledger, rows, sign):
    # A zero opening lets the same core handle account names, transfers, writeoffs,
    # excluded rows and repayments on both sides of an edit.
    zero = [dict(a, opening_balance=0) for a in ledger["accounts"]]
    for account in account_balances(dict(ledger, accounts=zero, transactions=rows)):
        amounts = result["cash"].setdefault(account["id"], dict.fromkeys(FIELDS, 0))
        for field in FIELDS:
            amounts[field] += sign * cents(account[field])
    for row in rows:
        amount = decimal_amount(row["amount"])
        result["gross"] += sign * int(amount * 100)
        if Decimal(str(row["amount"])) != amount:
            return False
        if counts_as(row, "expense"):
            key = month_key(row["occurred_at"])
            values = result["expense"]
            values[key] = values.get(key, 0) + sign * int(amount * 100)
            if not values[key]:
                del values[key]
    # The public balance projection emits floats and the legacy trend adds
    # them. Fall back to those functions for outsize or sub-cent legacy books.
    return result["gross"] * (len(ledger["transactions"]) + 1) < 10**15


def rebuild(ledger):
    result = {"cash": {}, "expense": {}, "gross": 0}
    if any(abs(cents(a.get("opening_balance", 0))) >= 10**15 for a in ledger["accounts"]):
        return None
    if adjust(result, ledger, ledger["transactions"], 1):
        return result


def update(result, ledger, edits):
    if result is None or any(edit["collection"] == "accounts" for edit in edits):
        return rebuild(ledger)
    for side, sign in (("before", -1), ("after", 1)):
        rows = [e[side] for e in edits if e["collection"] == "transactions" and e[side]]
        if rows and not adjust(result, ledger, rows, sign):
            return None
    return result


def key(ledger, generation, profile_token, runtime_token):
    return fingerprint([VERSION, generation, ledger["ledger_id"], ledger["revision"],
                        ledger["currency"], ledger["accounts"], profile_token, runtime_token])


def balances(ledger, result):
    accounts = account_balances(dict(ledger, transactions=[]))
    for account in accounts:
        for field, value in result["cash"][account["id"]].items():
            account[field] = (cents(account[field]) + value) / 100
    return accounts


def trend(result, end_date=None, months=6):
    skeleton = month_trend([], end_date, months)
    return [dict(row, expense=result["expense"].get(row["month"], 0) / 100) for row in skeleton]
