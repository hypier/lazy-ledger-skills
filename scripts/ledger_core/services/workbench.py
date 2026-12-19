"""Read models for the local interactive ledger."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from heapq import nlargest
from operator import itemgetter
import re

from ..domain.metrics import (
    budget_progress, category_entries, category_parent_map, custody_paid, expense_amount,
    json_numbers, month_key, remaining_payment, summarize, tx_day,
)
from ..domain.money import decimal_amount, money_sum
from ..domain.semantics import nature_of
from ..domain.vocabulary import METHOD_LABELS
from . import reporting_basis, work_funds
from .evidence import SOURCE_LABELS, number, sources_for
from .common import known_category_names, last_day_of_month, local_today


PAGE_SIZE = 25
TRANSACTION_ORDER = itemgetter("occurred_at", "id")
SEPARATE_BALANCE_ACCOUNTS = {"acc_icbc_work", "acc_family_baobao"}
BASIS_TYPES = {"income", "expense", "refund", "transfer"}
FLOW_TYPES = ("income", "expense", "refund")
ACCOUNT_BASES = {*FLOW_TYPES, "net_expense"}
MONTHLY_TYPES = {
    "income": "家庭收入", "expense": "支出", "refund": "退款",
    "transfer": "账户转账", "balance_adjustment": "余额调整",
}
UNASSIGNED_ACCOUNT = "unassigned"
STATEMENT_PROVIDERS = {"wechat", "alipay", "bank", "credit", "image", "csv", "import"}
ISSUE_FIELDS = (
    "id", "code", "detail", "action", "transaction_id", "occurred_at",
    "amount", "merchant", "status",
)


def month_filter(value, months):
    if value == "all":
        return value
    if value:
        if not re.fullmatch(r"\d{4}-\d{2}", value) or not 1 <= int(value[-2:]) <= 12 or int(value[:4]) < 1900:
            raise ValueError("月份须为 YYYY-MM 或 all")
        return value
    current = local_today().strftime("%Y-%m")
    return current if current in months or not months else months[0]


def day_filter(value):
    if value:
        try:
            valid = date.fromisoformat(value).isoformat() == value
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("日期须为 YYYY-MM-DD")
    return value


def page_number(value):
    if not value:
        return 1
    try:
        page = int(value)
    except ValueError as exc:
        raise ValueError("页码须为正整数") from exc
    if page < 1:
        raise ValueError("页码须为正整数")
    return page


def primary_category(tx, fallback="其他"):
    return tx.get("category") or fallback


def metrics_for(rows, profile, parents):
    metrics = summarize(rows, category_parents=parents)
    return reporting_basis.apply(metrics, rows, profile)


def income_evidence(metrics, rows):
    """Collapse parts only for row counts and drilldowns, never for attribution."""
    entries = metrics.get("income_evidence")
    if entries is None:
        entries = (item for _, item in reporting_basis.income_entries(rows, {}))
    evidence = {}
    allocations = defaultdict(lambda: defaultdict(Decimal))
    for item in entries:
        key = item["transaction_id"]
        if "split_id" in item:
            allocations[key][item["member"]] += decimal_amount(item["contribution"])
        else:
            evidence[key] = {**item, "contribution": number(item["contribution"])}
    for key, amounts in allocations.items():
        evidence[key] = {"contribution": money_sum(amounts.values()), "label": "工作所得",
                         "member": next(iter(amounts)) if len(amounts) == 1 else None,
                         "allocations": amounts}
    return evidence


def income_category(tx, evidence):
    return evidence["label"] if evidence.get("rule_id") or tx.get("splits") else primary_category(tx, "其他收入")


def income_categories(rows, metrics, evidence):
    if "by_income_category" in metrics:
        return metrics["by_income_category"]
    groups = defaultdict(Decimal)
    for tx in rows:
        if tx["id"] in evidence:
            item = evidence[tx["id"]]
            groups[income_category(tx, item)] += decimal_amount(item["contribution"])
    return json_numbers(dict(groups))


def work_summary(rows, evidence, profile):
    rules = reporting_basis.work_rule_ids(profile)
    identified = set()
    inflow = outflow = Decimal(0)
    for tx in rows:
        item = evidence.get(tx["id"])
        if not item:
            continue
        if not reporting_basis.is_work_income(tx, item, rules):
            continue
        identified.add(tx["id"])
        amount = decimal_amount(item["contribution"])
        if tx["type"] in {"expense", "refund"}:
            outflow -= amount
        else:
            inflow += amount
    return {"inflow": float(inflow), "outflow": float(outflow),
            "net": float(inflow - outflow), "count": len(identified)}, identified


def coverage_sources(ledger):
    states = {"new", "linked", "existing", "source_only", "excluded", "group_match", "review"}
    result = []
    for entry in ledger.get("imports", []):
        provider = entry.get("provider")
        if provider not in STATEMENT_PROVIDERS:
            continue
        scope = entry.get("coverage") or {}
        result.append({
            "id": entry["id"],
            "provider": provider,
            "label": SOURCE_LABELS[provider],
            "start": scope.get("start") or scope.get("min"),
            "end": scope.get("end") or scope.get("max"),
            "count": entry.get("count"),
            "reconciliation": dict(Counter(
                item["state"] for item in (entry.get("reconciliation") or [])
                if isinstance(item, dict) and item.get("state") in states
            )),
        })
    return sorted(result, key=lambda row: row["end"] or "", reverse=True)


def transfer_account(ledger, accounts, requested):
    if requested:
        return next((item for item in accounts if item["id"] == requested), None)
    default_id = ledger.get("preferences", {}).get("default_account_id")
    default = next((item for item in accounts if item["id"] == default_id), None)
    if default:
        return default
    banks = [item for item in accounts if item["type"] == "bank"]
    if len(banks) == 1:
        return banks[0]
    reconciled = [item for item in banks if (item["observed"] or {}).get("scope_confirmed")]
    return reconciled[0] if len(reconciled) == 1 else None


def is_transfer(tx):
    return tx.get("type") == "transfer" and nature_of(tx) == "transfer"


def is_balance_adjustment(tx):
    return tx.get("category") == "余额调整" and tx.get("excluded_from_totals")


def is_report_refund(tx):
    # summarize() includes refund rows unless explicitly excluded.
    return tx.get("type") == "refund" and not tx.get("excluded_from_totals")


PASSTHROUGH_DIRECTIONS = {
    "income": ("inflow", "流入"),
    "transfer": ("inflow", "流入"),
    "refund": ("inflow", "退回"),
    "expense": ("outflow", "流出"),
}


def passthrough_category(tx):
    # Both directions can carry the same bank transfer category.
    if tx.get("type") == "transfer" and tx.get("custody_settlements"):
        return primary_category(tx) + "（代管转回）"
    return primary_category(tx)


def non_budget_parts(tx, evidence):
    """Use the same partition for totals and transaction drilldowns."""
    if tx.get("splits"):
        held = sum((decimal_amount(s["amount"]) for s in tx["splits"] if s["kind"] == "custody"), Decimal(0))
        return {"passthrough": held} if held else {}
    if tx.get("custody_settlements"):
        parts = {"passthrough": custody_paid(tx)}
        if tx.get("type") == "transfer":
            remainder = remaining_payment(tx)
            if remainder:
                parts["non_budget_transfer"] = remainder
        elif tx["id"] not in evidence and tx.get("excluded_from_totals"):
            parts["passthrough"] = decimal_amount(tx["amount"])
        return parts
    if tx["id"] in evidence or expense_amount(tx) is not None or is_report_refund(tx):
        return {}
    if is_balance_adjustment(tx):
        return {"balance_adjustment": decimal_amount(tx["amount"])}
    # Excluded transfers still move money between two accounts.
    kind = "non_budget_transfer" if tx.get("type") == "transfer" else "passthrough"
    return {kind: decimal_amount(tx["amount"])}


def non_budget_summary(rows, evidence):
    """Partition monthly non-income/non-expense flows without double-counting."""
    total_count = 0
    income_adjusted_count = 0
    income_adjusted_total = Decimal(0)
    transfer_count = 0
    transfer_total = Decimal(0)
    transfer_categories = defaultdict(lambda: {"count": 0, "total": Decimal(0)})
    passthrough_count = 0
    inflow = Decimal(0)
    inflow_count = 0
    outflow = Decimal(0)
    outflow_count = 0
    passthrough_groups = defaultdict(
        lambda: {"count": 0, "amount": Decimal(0), "direction": "other", "direction_label": "其他"}
    )
    adj_count = 0
    adj_amount = Decimal(0)

    for tx in rows:
        if tx.get("type") == "transfer" and tx["id"] in evidence:
            income_adjusted_count += 1
            income_adjusted_total += decimal_amount(evidence[tx["id"]]["contribution"])
        parts = non_budget_parts(tx, evidence)
        if not parts:
            continue
        total_count += 1
        if "balance_adjustment" in parts:
            amount = parts["balance_adjustment"]
            adj_count += 1
            adj_amount += -amount if tx.get("type") == "expense" else amount
        if "non_budget_transfer" in parts:
            amount = parts["non_budget_transfer"]
            transfer_count += 1
            transfer_total += amount
            group = transfer_categories[primary_category(tx)]
            group["count"] += 1
            group["total"] += amount
        if "passthrough" in parts:
            amount = parts["passthrough"]
            passthrough_count += 1
            tx_type = tx.get("type") or "other"
            direction_key = "expense" if tx.get("custody_settlements") else tx_type
            direction, direction_label = PASSTHROUGH_DIRECTIONS.get(direction_key, ("other", "其他"))
            if direction == "inflow":
                inflow += amount
                inflow_count += 1
            elif direction == "outflow":
                outflow += amount
                outflow_count += 1
            group = passthrough_groups[(tx_type, passthrough_category(tx))]
            group["count"] += 1
            group["amount"] += amount
            group["direction"] = direction
            group["direction_label"] = direction_label

    return {
        "count": total_count,
        "transfer": {
            "count": transfer_count,
            "total": transfer_total,
            "income_adjusted_count": income_adjusted_count,
            "income_adjusted_total": income_adjusted_total,
            "by_category": [
                {"category": cat, "count": info["count"], "total": info["total"]}
                for cat, info in sorted(
                    transfer_categories.items(), key=lambda pair: (-pair[1]["total"], pair[0])
                )
            ],
        },
        "passthrough": {
            "count": passthrough_count,
            "inflow": inflow,
            "inflow_count": inflow_count,
            "outflow": outflow,
            "outflow_count": outflow_count,
            "net": inflow - outflow,
            "by_group": [
                {
                    "type": tx_type,
                    "direction": info["direction"],
                    "direction_label": info["direction_label"],
                    "category": cat,
                    "count": info["count"],
                    "amount": info["amount"],
                }
                for (tx_type, cat), info in sorted(
                    passthrough_groups.items(),
                    key=lambda pair: (-pair[1]["amount"], pair[0][0], pair[0][1]),
                )
            ],
        },
        "balance_adjustment": {
            "count": adj_count,
            "amount": adj_amount,
        },
    }


def transfer_totals(rows, total, account):
    groups = defaultdict(list)
    for tx in rows:
        if is_transfer(tx):
            groups[primary_category(tx)].append(tx)
    categories = []
    for label, items in groups.items():
        amounts = [decimal_amount(tx["amount"]) for tx in items]
        if account:
            member = {account["id"], account["name"]}
            inflow = sum(amount for tx, amount in zip(items, amounts) if member.intersection(
                (tx.get("to_account_id"), tx.get("to_account"))))
            outflow = sum(amount for tx, amount in zip(items, amounts) if member.intersection(
                (tx.get("account_id"), tx.get("account"))))
        else:
            inflow = outflow = 0
        categories.append({
            "category": label, "count": len(items), "total": sum(amounts),
            "inflow": inflow, "outflow": outflow, "net": inflow - outflow,
        })
    inflow = sum(group["inflow"] for group in categories)
    outflow = sum(group["outflow"] for group in categories)
    return {
        "account": {key: account[key] for key in ("id", "name")} if account else None,
        "count": sum(len(items) for items in groups.values()), "total": total,
        "inflow": float(inflow), "outflow": float(outflow), "net": float(inflow - outflow),
        "by_category": [
            {key: float(value) if key in {"total", "inflow", "outflow", "net"} else value
             for key, value in group.items()}
            for group in sorted(categories, key=lambda group: (-group["total"], group["category"]))
        ],
    }


def report_account_id(tx, kind, account_index, account_ids_by_name):
    """A working transfer contributes income at its receiving account."""
    field = "to_account" if kind == "income" and tx.get("type") == "transfer" else "account"
    account_id = tx.get(f"{field}_id")
    if account_id in account_index:
        return account_id
    return account_ids_by_name.get(tx.get(field), UNASSIGNED_ACCOUNT)


def monthly_report(month, rows, metrics, evidence, work, transfers, parents, account_index):
    days = defaultdict(lambda: defaultdict(Decimal))
    accounts = defaultdict(lambda: defaultdict(Decimal))
    counts = Counter()
    day_counts = Counter()
    day_flow_counts = defaultdict(Counter)
    account_flow_counts = defaultdict(Counter)
    category_counts = Counter()
    income_category_counts = Counter()
    adjustments = Decimal(0)
    account_ids_by_name = {name: identity for identity, name in account_index.items()}
    for tx in rows:
        day = tx_day(tx)
        day_counts[day] += 1
        amount = decimal_amount(tx["amount"])
        item = evidence.get(tx["id"])
        flows = {}
        if item is not None:
            flows["income"] = decimal_amount(item["contribution"])
            income_category_counts[income_category(tx, item)] += 1
        expense = expense_amount(tx)
        if expense is not None:
            flows["expense"] = expense
            category = primary_category(tx)
            category_counts[parents.get(category, category)] += 1
        if is_report_refund(tx):
            flows["refund"] = amount
        for kind, value in flows.items():
            account_id = report_account_id(tx, kind, account_index, account_ids_by_name)
            days[day][kind] += value
            accounts[account_id][kind] += value
            day_flow_counts[day][kind] += 1
            account_flow_counts[account_id][kind] += 1
            counts[kind] += 1
        if is_balance_adjustment(tx):
            adjustments += -amount if tx.get("type") == "expense" else amount
            counts["balance_adjustment"] += 1

    def format_flows(values):
        detail = {kind: values.get(kind, Decimal(0)) for kind in FLOW_TYPES}
        detail["net"] = detail["income"] + detail["refund"] - detail["expense"]
        return detail

    def format_counts(values):
        return {kind: values[kind] for kind in FLOW_TYPES}

    by_account = []
    for identity, values in sorted(
        accounts.items(), key=lambda pair: (-sum(abs(amount) for amount in pair[1].values()), pair[0])
    ):
        detail = format_flows(values)
        detail["net_expense"] = detail["expense"] - detail["refund"]
        basis_counts = format_counts(account_flow_counts[identity])
        basis_counts["net_expense"] = basis_counts["expense"] + basis_counts["refund"]
        detail["counts"] = basis_counts
        by_account.append({"id": identity, "name": account_index.get(identity, "未指定账户"), **detail})

    totals = metrics["totals"]
    counts["transfer"] = transfers["count"]
    return json_numbers({
        "month": month, "count": len(rows), "totals": totals,
        "last_recorded": max(day_counts, default=None),
        "by_day": [
            {"date": day, "count": count, "counts": format_counts(day_flow_counts[day]), **format_flows(days[day])}
            for day, count in sorted(day_counts.items())
        ],
        "by_account": by_account,
        "by_type": [
            {"id": kind, "label": label, "count": counts[kind],
             "amount": adjustments if kind == "balance_adjustment" else totals[kind]}
            for kind, label in MONTHLY_TYPES.items()
        ],
        "by_category": metrics["by_category"],
        "by_category_counts": category_counts,
        "by_income_category": income_categories(rows, metrics, evidence),
        "by_income_category_counts": income_category_counts,
        "work": work,
        "transfers": transfers,
        "non_budget": non_budget_summary(rows, evidence),
    })


def matching_transactions(rows, query, source_index, evidence, work_ids, parents, account_index, *, monthly_details=False):
    needle = (query.get("query") or "").strip().casefold()
    target_day = day_filter(query.get("day"))
    basis = query.get("basis")
    tx_type = query.get("type")
    category = query.get("category")
    account = query.get("account")
    account_scope = query.get("account_scope")
    method = query.get("method")
    source = query.get("source")
    group = query.get("income_group")
    member = query.get("member")
    row_id = query.get("id")
    # Only the monthly workbench supplies full income evidence for these drilldowns.
    extra = {"non_budget", "non_budget_transfer", "passthrough"} if monthly_details else set()
    if basis and basis not in BASIS_TYPES | {"work", "net_expense"} | extra:
        raise ValueError("无效的统计口径")
    if tx_type and tx_type not in BASIS_TYPES | {"balance_adjustment"}:
        raise ValueError("无效的流水类型")
    if account_scope and basis not in ACCOUNT_BASES:
        raise ValueError("账户报表下钻须指定收入、支出、退款或净支出")
    account_ids_by_name = {name: identity for identity, name in account_index.items()}

    def matches(tx):
        effect = evidence.get(tx["id"])
        if row_id and tx["id"] != row_id:
            return False
        if basis == "income" and effect is None:
            return False
        if basis == "work" and tx["id"] not in work_ids:
            return False
        if basis == "transfer" and not is_transfer(tx):
            return False
        if basis == "expense" and expense_amount(tx) is None:
            return False
        if basis == "refund" and not is_report_refund(tx):
            return False
        if basis == "net_expense" and expense_amount(tx) is None and not is_report_refund(tx):
            return False
        if basis in extra:
            parts = non_budget_parts(tx, evidence)
            if not parts or (basis != "non_budget" and basis not in parts):
                return False
        if account_scope and account_scope != report_account_id(tx, basis, account_index, account_ids_by_name):
            return False
        if group and (effect is None or income_category(tx, effect) != group):
            return False
        if member and (effect is None or (effect["member"] != member and member not in effect.get("allocations", {}))):
            return False
        if tx_type:
            balance_adjustment = is_balance_adjustment(tx)
            if tx_type == "balance_adjustment" and not balance_adjustment:
                return False
            if tx_type != "balance_adjustment" and (tx.get("type") != tx_type or balance_adjustment):
                return False
        tx_category = passthrough_category(tx) if basis == "passthrough" else primary_category(tx)
        if category:
            if basis == "expense" and category != parents.get(tx_category, tx_category):
                return False
            if basis in {"passthrough", "non_budget_transfer"} and category != tx_category:
                return False
            if basis not in {"expense", "passthrough", "non_budget_transfer"} and category not in {tx_category, parents.get(tx_category)}:
                return False
        if account and account not in {tx.get("account_id"), tx.get("to_account_id")}:
            account_name = account_index.get(account)
            if not account_name or account_name not in {tx.get("account"), tx.get("to_account")}:
                return False
        if method and tx.get("method") != method:
            return False
        if target_day and tx_day(tx) != target_day:
            return False
        if source or needle:
            sources = source_index[tx["id"]] if source_index is not None else sources_for(tx)
        if source and not any(item["id"] == source for item in sources):
            return False
        if needle:
            keys = ("id", "occurred_at", "merchant", "category", "note", "account", "to_account", "x_member")
            values = [tx.get(key) for key in keys]
            amount = decimal_amount(tx["amount"])
            values.extend((f"{amount:.2f}", f"{amount:,.2f}", f"¥{amount:.2f}", f"¥{amount:,.2f}"))
            values.extend(item["ref"] for item in sources)
            if not any(needle in str(value).casefold() for value in values if value is not None):
                return False
        return True

    return [tx for tx in rows if matches(tx)]


def transaction_page(rows, query, source_index, evidence, work_ids, parents, account_index, *, ledger):
    requested_page = page_number(query.get("page"))
    filtered = sorted(
        matching_transactions(rows, query, source_index, evidence, work_ids, parents, account_index, monthly_details=True),
        key=TRANSACTION_ORDER,
        reverse=True,
    )
    pages = max(1, (len(filtered) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(requested_page, pages)
    visible = filtered[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    outgoing = work_funds.outgoing_ids(ledger, visible)
    return {
        "total": len(filtered), "page": page, "pages": pages,
        "rows": [transaction_row(tx, source_index[tx["id"]], evidence.get(tx["id"]), account_index,
                                 member=query.get("member"), outgoing=tx["id"] in outgoing)
                 for tx in visible],
    }


def transaction_row(tx, sources, evidence, account_index, *, member=None, outgoing=False):
    fields = ("id", "occurred_at", "type", "category", "merchant", "account_id",
              "to_account_id", "method", "note")
    row = {field: tx.get(field) for field in fields}
    for field in ("account", "to_account"):
        row[field] = account_index.get(tx.get(f"{field}_id"), tx.get(field))
    if tx.get("splits") and member and evidence:
        evidence = {**evidence, "member": member, "contribution": number(evidence["allocations"][member])}
    return {
        **row, **work_funds.row_fields(tx, outgoing=outgoing),
        "amount": number(tx["amount"]),
        "excluded_from_totals": bool(tx.get("excluded_from_totals")),
        "member": (evidence or {}).get("member") or (None if tx.get("splits") else tx.get("x_member")),
        "sources": sources,
        "income_effect": (evidence or {}).get("contribution"),
        "income_label": (evidence or {}).get("label"),
    }


def review_issues(ledger, rows, month):
    dates = {row["id"]: row["occurred_at"] for row in rows}
    account_ids = {account["id"] for account in ledger["accounts"]}
    issues = []
    for item in ledger.get("review_queue", []):
        if item.get("status", "open") != "open":
            continue
        when = item.get("occurred_at") or dates.get(item.get("transaction_id"))
        if month != "all" and when and not when.startswith(month):
            continue
        issue = {**{key: item.get(key) for key in ISSUE_FIELDS}, "occurred_at": when}
        # Expose just the unambiguous link, never raw evidence or a guess based on the amount.
        if item.get("code") in {"balance_difference", "negative_balance"}:
            facts = item.get("facts")
            ids = facts.get("account_ids") if isinstance(facts, dict) else None
            if isinstance(ids, list) and len(ids) == 1 and isinstance(ids[0], str) and ids[0] in account_ids:
                issue["account_id"] = ids[0]
        issues.append(issue)
    # Older ledgers lack this finding. Never recreate a handled item from its label.
    covered = {item.get("transaction_id") for item in ledger.get("review_queue", [])
               if item.get("code") == "pending_category"}
    for row in rows:
        if row["id"] in covered or not str(row.get("category") or "").endswith("（待分类）"):
            continue
        when = row["occurred_at"]
        if month != "all" and not when.startswith(month):
            continue
        issues.append({
            "id": "pending-category:" + row["id"], "code": "pending_category",
            "detail": "已入账，待补充具体分类", "action": None, "transaction_id": row["id"],
            "occurred_at": when, "amount": number(row["amount"]), "merchant": row.get("merchant"),
            "status": "open",
        })
    return issues


def account_view(ledger):
    accounts = work_funds.account_rows(ledger)
    # Preserve the legacy display grouping. Only the explicit role affects household totals.
    separate = SEPARATE_BALANCE_ACCOUNTS | {a["id"] for a in accounts if a.get("role") == "work"}
    other_accounts = [item for item in accounts if item["id"] not in separate]
    account_balance_groups = [
        {
            "id": "other", "label": "主账户",
            "account_ids": [item["id"] for item in other_accounts],
            "book_total": money_sum(item["balance"] for item in other_accounts),
            "display_total": money_sum(
                item["cash_balance"] if item["cash_balance"] is not None else item["balance"]
                for item in other_accounts
            ),
        },
        {
            "id": "separate", "label": "单列账户",
            "account_ids": [item["id"] for item in accounts if item["id"] in separate],
        },
    ]
    return accounts, account_balance_groups


def payload(ledger, query, *, rows_only=False):
    rows = ledger["transactions"]
    parents = category_parent_map(ledger)
    profile = getattr(ledger, "profile", {})
    grouped = defaultdict(list)
    for tx in rows:
        grouped[month_key(tx["occurred_at"])].append(tx)
    months = sorted(grouped, reverse=True)
    month = month_filter(query.get("month"), months)
    active = rows if month == "all" else grouped.get(month, [])
    account_index = {item["id"]: item["name"] for item in ledger["accounts"]}
    # Reuse the same row and income semantics without rebuilding unrelated reports.
    if rows_only and query.get("rows_month") == month:
        metrics = metrics_for(active, profile, parents) if profile.get("reporting") else {}
        evidence = income_evidence(metrics, active)
        _, work_ids = work_summary(active, evidence, profile)
        sources = {tx["id"]: sources_for(tx) for tx in active}
        return {"revision": ledger["revision"], "month": month, "rows_only": True,
                "transactions": transaction_page(active, query, sources, evidence, work_ids, parents,
                                                 account_index, ledger=ledger)}
    monthly_metrics = {key: metrics_for(group, profile, parents) for key, group in grouped.items()}
    active_metrics = monthly_metrics.get(month)
    if active_metrics is None:
        active_metrics = metrics_for(active, profile, parents)
    evidence = income_evidence(active_metrics, active)
    work, work_ids = work_summary(active, evidence, profile)
    accounts, account_balance_groups = account_view(ledger)
    if month == "all":
        funds = work_funds.project(ledger, accounts=accounts)
    else:
        last = last_day_of_month(*map(int, month.split("-")))
        funds = work_funds.project(ledger, start=month + "-01", as_of=f"{month}-{last:02d}")
    source_index = {tx["id"]: sources_for(tx) for tx in rows}
    source_options = {item["id"]: item["label"] for sources in source_index.values() for item in sources}
    categories = sorted({r["name"] for r in category_entries(ledger)}
                        | {primary_category(tx) for tx in rows}
                        | set(active_metrics["by_category"]))
    methods = {tx["method"] for tx in rows if tx.get("method")}
    days = [tx_day(tx) for tx in rows]
    reference_account = transfer_account(ledger, accounts, query.get("transfer_account"))
    transfers = transfer_totals(active, active_metrics["totals"]["transfer"], reference_account)
    if month == "all":
        # The all-period overview shares the list's snapshot but ignores list filters and pagination.
        recent = [
            {"id": tx["id"], "occurred_at": tx["occurred_at"], "type": tx["type"],
             "label": tx.get("merchant") or tx.get("note") or tx.get("category"), "amount": number(tx["amount"])}
            for tx in nlargest(5, active, key=TRANSACTION_ORDER)
        ]
        report_month = months[0] if months else month_filter(None, [])
        report_rows = grouped.get(report_month, [])
        report_metrics = monthly_metrics.get(report_month)
        if report_metrics is None:
            report_metrics = metrics_for(report_rows, profile, parents)
        report_evidence = income_evidence(report_metrics, report_rows)
        report_work, _ = work_summary(report_rows, report_evidence, profile)
        report_transfers = transfer_totals(report_rows, report_metrics["totals"]["transfer"], reference_account)
    else:
        report_month, report_rows, report_metrics = month, active, active_metrics
        report_evidence, report_work, report_transfers = evidence, work, transfers
    return {
        "revision": ledger["revision"],
        "currency": ledger["currency"],
        "month": month,
        "months": months,
        "coverage": {"total": len(rows), "first": min(days, default=None), "last": max(days, default=None),
                     "sources": coverage_sources(ledger)},
        "options": {
            "accounts": [
                {"id": item["id"], "name": item["name"], "archived": bool(item.get("archived")),
                 **({"role": item["role"]} if item.get("role") else {})}
                for item in ledger["accounts"]
            ],
            "categories": categories,
            "entry_categories": sorted(known_category_names(ledger)),
            "sources": [{"id": key, "label": value} for key, value in sorted(source_options.items())],
            "methods": [{"id": method, "label": METHOD_LABELS.get(method, method)} for method in sorted(methods)],
        },
        "totals": active_metrics["totals"],
        "income_label": active_metrics.get("income_basis", {}).get("label", "已入账收入"),
        "raw_income": active_metrics.get("raw_totals", active_metrics["totals"])["income"],
        "by_income_member": active_metrics["by_income_member"],
        "by_category": active_metrics["by_category"],
        "by_income_category": income_categories(active, active_metrics, evidence),
        "by_day": active_metrics["by_day"],
        "by_income_day": active_metrics["by_income_day"],
        "monthly": [
            {"month": key, "count": len(grouped[key]), "totals": monthly_metrics[key]["totals"]}
            for key in months
        ],
        "monthly_report": monthly_report(
            report_month, report_rows, report_metrics, report_evidence,
            report_work, report_transfers, parents, account_index,
        ),
        "transfers": transfers,
        "work": work,
        "work_funds": funds,
        "accounts": accounts,
        "account_balance_groups": account_balance_groups,
        "budgets": budget_progress(ledger, active, {"month": month}) if month != "all" else [],
        "issues": review_issues(ledger, rows, month),
        **({"recent": recent} if month == "all" else {}),
        "transactions": transaction_page(active, query, source_index, evidence, work_ids, parents,
                                         account_index, ledger=ledger),
    }
