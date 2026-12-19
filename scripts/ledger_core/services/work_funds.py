"""Read-only work income for a period and custody still held at its close."""
from collections import defaultdict
from decimal import Decimal

from ..domain.metrics import (account_balances, check_currencies, expense_amount, json_numbers,
                              remaining_payment, tx_day)
from ..domain.money import decimal_amount, money_sum
from ..domain.work_funds import canonical_split, independent_ids, independent_outflow
from . import reporting_basis
from .common import local_today
from .evidence import latest_observations


def outgoing_ids(ledger, visible):
    accounts = {item["id"]: item for item in ledger["accounts"]}
    return independent_ids(ledger["transactions"], (r for r in visible if independent_outflow(r, accounts)))


def row_fields(tx, *, outgoing=False):
    """Expose the same numeric, editable parts on transaction and checkup views."""
    result = {}
    if tx.get("splits"):
        result["splits"] = [
            {"id": part["id"], "kind": part["kind"], "amount": float(decimal_amount(part["amount"])),
             **({"member_id": part["member_id"]} if part.get("member_id") else {})}
            for part in map(canonical_split, tx["splits"])
        ]
    if outgoing or tx.get("custody_settlements"):
        result["custody_settlements"] = [
            {"incoming_id": link["incoming_id"], "split_id": link["split_id"],
             "amount": float(decimal_amount(link["amount"]))} for link in tx.get("custody_settlements") or ()
        ]
    if outgoing:
        remaining = remaining_payment(tx)
        result["custody_settled"] = float(decimal_amount(tx["amount"]) - remaining)
        result["custody_remaining"] = float(remaining)
    if tx.get("custody_settlements"):
        result["expense_effect"] = float(expense_amount(tx) or 0)
    return result


def account_rows(ledger):
    observations = latest_observations(ledger)
    accounts = []
    for item in account_balances(ledger):
        observed = observations.get(item["id"])
        cash_balance = None
        if item["type"] == "alipay" and observed and observed["scope_confirmed"]:
            cash_balance = observed["confirmed_cash_balance"]
        accounts.append({**item, "observed": observed, "cash_balance": cash_balance})
    return accounts


def household_totals(accounts):
    balances = [decimal_amount(a["balance"]) for a in accounts if a.get("role") != "work"]
    return {"assets": money_sum(b for b in balances if b > 0),
            "liabilities": money_sum(-b for b in balances if b < 0), "net_assets": money_sum(balances)}


def through(ledger, as_of):
    """Bound the cash movements and the observations before choosing the latest."""
    if not as_of:
        return ledger
    return {**ledger,
            "transactions": [r for r in ledger["transactions"] if tx_day(r) <= as_of],
            "imports": [r for r in ledger.get("imports") or [] if isinstance(r, dict)
                        and str(r.get("observed_on") or "")[:10] <= as_of]}


def _custody(rows, household_ids):
    links = defaultdict(list)
    for row in rows:
        for link in row.get("custody_settlements") or ():
            links[link["incoming_id"], link["split_id"]].append({
                "outgoing_id": row["id"], "occurred_at": row["occurred_at"],
                "amount": decimal_amount(link["amount"]),
            })
    details = []
    held = Decimal(0)
    for row in rows:
        for part in row.get("splits") or ():
            if part["kind"] != "custody":
                continue
            settlements = links.pop((row["id"], part["id"]), [])
            settlements.sort(key=lambda s: (s["occurred_at"], s["outgoing_id"]))
            settled = sum((s["amount"] for s in settlements), Decimal(0))
            amount = decimal_amount(part["amount"])
            pending = amount - settled
            if pending < 0:
                raise ValueError("Custody settlements exceed split")
            details.append({"incoming_id": row["id"], "split_id": part["id"], "amount": amount,
                            "settled": settled, "pending": pending, "settlements": settlements})
            if row.get("to_account_id") in household_ids:
                held += pending
    if links:
        raise ValueError("Unknown custody split")
    return details, held


def project(ledger, *, start=None, as_of=None, accounts=None):
    """Include prior receipts and payments in balances, never in this period's earnings."""
    book = through(ledger, as_of)
    rows = book["transactions"]
    check_currencies(book["accounts"], book["currency"])
    check_currencies(rows, book["currency"])
    if accounts is None:
        accounts = account_rows(book)
    if not as_of:
        # The existing unbounded account view includes all recorded movements.
        today = local_today().date().isoformat()
        as_of = max(today, max((tx_day(row) for row in rows), default=today))
    profile = getattr(ledger, "profile", {})
    rules = reporting_basis.work_rule_ids(profile)
    by_member = defaultdict(Decimal)
    period = (row for row in rows if not start or tx_day(row) >= start)
    for row, item in reporting_basis.income_entries(period, profile):
        if reporting_basis.is_work_income(row, item, rules):
            if row.get("splits"):
                member = item["member_id"]
            else:
                member = item["member"] if item["rule_id"] else row.get("x_member")
            by_member[member] += item["contribution"]
    household_ids = {a["id"] for a in accounts if a.get("role") != "work"}
    custody, held = _custody(rows, household_ids)
    balance = household_totals(accounts)["net_assets"]
    return json_numbers({
        "as_of": as_of, "work_accounts": [a for a in accounts if a.get("role") == "work"],
        "by_income_member": [{"member_id": member, "amount": value} for member, value in by_member.items()],
        "income": money_sum(by_member.values()), "custody": custody,
        "pending": money_sum(part["pending"] for part in custody),
        "household_balance": balance, "available": decimal_amount(balance) - held,
    })
