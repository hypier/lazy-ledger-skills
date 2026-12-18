"""Read-only views over one revision of the ledger. Never approve or repair a finding here."""
from collections import Counter, defaultdict
from datetime import date

from ..domain.metrics import (account_balances, budget_progress, category_parent_map,
                              check_currencies, json_numbers, summarize, tx_day)
from ..domain.money import decimal_amount, money_sum
from ..domain.semantics import counts_as, remaining_amount
from ..domain.sources import source_ids
from . import analysis, reporting_basis
from .common import local_today
from .inspections import build_review_queue
from .evidence import latest_observations, sources_for


def _header(ledger, period):
    return {"revision": ledger["revision"], "currency": ledger["currency"], "period": period,
            "read_only": True}


def _period(month, start, end):
    if month and (start or end):
        raise ValueError("Choose either --month or a date range")
    return analysis.resolve_period(month=month, start=start, end=end)


def _within(rows, period):
    return analysis.filter_transactions(rows, start=period["start"], end=period["end"])


def _lookup(ledger):
    rows = ledger["transactions"]
    check_currencies(rows, ledger["currency"])
    index = {tx["id"]: tx for tx in rows}
    if len(index) != len(rows):
        raise ValueError("Duplicate transaction IDs. Run doctor before grouping or comparing rows.")
    return index


def _ids(ledger, index, requested):
    aliases = ledger.get("identity_aliases", {})
    selected = {aliases.get(key, key) for key in requested}
    if selected - index.keys():
        raise ValueError("Unknown transaction ID: " + ", ".join(sorted(selected - index.keys())))
    return selected


def _row(tx):
    # Retain traceable identifiers but never echo statement raw cells, attachments or profile text.
    fields = ("id", "occurred_at", "amount", "type", "category", "merchant", "account_id", "account",
              "to_account_id", "to_account", "relation", "related_transaction_id", "x_member", "x_project",
              "tags", "advance", "excluded_from_totals", "balance_effect")
    return {**{key: tx[key] for key in fields if tx.get(key) is not None}, "sources": sources_for(tx)}


def _accounts(tx):
    return {value for value in (tx.get("account_id") or tx.get("account"),
                                tx.get("to_account_id") or tx.get("to_account")) if value}


def _coverage(ledger, rows, period, source=None):
    days = [tx_day(tx) for tx in rows if tx_day(tx)]
    accounts = sorted({key for tx in rows for key in _accounts(tx)})
    providers = sorted({item["id"] for tx in rows for item in sources_for(tx)})
    statements = []
    for item in ledger.get("imports", []):
        window = item.get("coverage") or {}
        if not window or source and item.get("provider") != source:
            continue
        start = (window.get("start") or window.get("min") or "")[:10]
        end = (window.get("end") or window.get("max") or "")[:10]
        if (period["start"] and end and end < period["start"]) or (period["end"] and start and start > period["end"]):
            continue
        statements.append({"id": item.get("id"), "provider": item.get("provider"), "start": start,
                           "end": end, "count": item.get("count"), "source_total": item.get("source_total"),
                           "completeness": item.get("completeness"),
                           "declared_period": bool(window.get("start") and window.get("end"))})
    return {"count": len(rows), "first": min(days, default=None), "last": max(days, default=None),
            "accounts": accounts, "unassigned": sum(not _accounts(tx) for tx in rows),
            "providers": providers, "statements": statements,
            "scope": "流水日期不证明账单完整，原件笔数和金额按整份账单列示。"}


def _metrics(ledger, rows, period):
    result = summarize(rows, period=period, category_parents=category_parent_map(ledger))
    return reporting_basis.apply(result, rows, getattr(ledger, "profile", {}))


def _amount(rows):
    return money_sum(tx["amount"] for tx in rows)


def _difference(current, previous):
    return float(decimal_amount(current) - decimal_amount(previous))


def _outstanding(rows):
    return [{"id": tx["id"], "paid": tx["amount"], "outstanding": float(remaining_amount(tx)),
             "settlement_ids": [item["transaction_id"] for item in tx.get("advance_settlements", [])]}
            for tx in rows if tx.get("advance") == "open"]


def _balances(ledger, selected, account):
    observed = latest_observations(ledger)
    selected_accounts = {value for row in selected for value in _accounts(row)}
    results = []
    for item in account_balances(ledger):
        keys = {item["name"], item["id"]}
        if account and account not in keys or not account and not selected_accounts.intersection(keys):
            continue
        result = {key: item[key] for key in ("id", "name", "balance", "opening_confirmed")}
        observation = observed.get(item["id"])
        if observation:
            day = observation["date"]
            result["observation"] = {key: observation[key] for key in ("date", "amount", "scope", "scope_confirmed")}
            # A confirmed cash amount may have a narrower scope than the book balance.
            if observation["scope_confirmed"]:
                result["observation"]["book_difference_at_confirmation"] = observation["book_difference"]
            result["later_ids"] = [tx["id"] for tx in ledger["transactions"]
                                   if tx_day(tx) > day and keys.intersection(_accounts(tx))]
        results.append(result)
    return results


def _evidence_ids(item):
    return (item.get("facts") or {}).get("ids") or ([item["transaction_id"]] if item.get("transaction_id") else [])


def _issue(item, index, details):
    ids = _evidence_ids(item)
    evidence = [index[key] for key in ids if key in index]
    row = index.get(item.get("transaction_id"))
    facts = item.get("facts") or {}
    code = item["code"]
    result = {key: item.get(key) for key in ("key", "code", "detail", "action", "evidence")}
    result["ids"] = ids
    if item.get("previous_decision"):
        result["reopened"] = "核对依据已变化"
    if details:
        result["rows"] = [_row(tx) for tx in evidence]
    amount = row["amount"] if row else facts.get("amount", facts.get("balance"))
    if code == "stale_advance" and row:
        amount = float(remaining_amount(row))
        result["detail"] = f"垫付尚有 {amount:.2f} 待收回"
    if amount is not None:
        result["amount"] = abs(decimal_amount(amount))
    if row and code in {"credit_repayment", "own_transfer", "duplicate_suspected"} and counts_as(row, row["type"]):
        result["if_confirmed"] = {"metric": row["type"], "delta": -decimal_amount(row["amount"])}
    return result


def checkup(ledger, *, month=None, start=None, end=None, account=None, source=None, code=None, limit=3, details=False):
    """Scope findings after matching, so evidence across accounts and periods is preserved."""
    if limit < 1:
        raise ValueError("--limit must be positive")
    period = _period(month, start, end)
    index = _lookup(ledger)
    rows = _within(ledger["transactions"], period)
    if account:
        match = next((a for a in ledger["accounts"] if account in (a["id"], a["name"])), None)
        if not match:
            raise ValueError("Unknown account: " + account)
        account = match["id"]
        rows = [tx for tx in rows if _accounts(tx).intersection({account, match["name"]})]
    if source:
        rows = [tx for tx in rows if source == tx.get("source") or any(s["id"] == source for s in sources_for(tx))]
    selected = {tx["id"] for tx in rows}
    by_code = defaultdict(list)
    for item in build_review_queue(ledger):
        if code and item["code"] != code:
            continue
        ids = _evidence_ids(item)
        if ids and selected.isdisjoint(ids):
            continue
        if not ids:
            # Current account and ledger-wide observations are not historical period findings.
            if source or period["start"] or period["end"]:
                continue
            if account and (item.get("facts") or {}).get("identity") not in {account, match["name"]}:
                continue
        by_code[item["code"]].append(_issue(item, index, details))
    high_impact = {"source_conflict", "duplicate_suspected", "credit_repayment", "own_transfer",
                   "negative_balance", "category_type_mismatch"}
    groups = []
    for kind, issues in by_code.items():
        issues.sort(key=lambda issue: issue.get("amount", 0), reverse=True)
        groups.append({"code": kind, "count": len(issues), "largest_amount": issues[0].get("amount"),
                       "items": issues if details else issues[:1]})
    groups.sort(key=lambda group: (group["code"] not in high_impact, -(group["largest_amount"] or 0), group["code"]))
    return json_numbers({**_header(ledger, period), "coverage": _coverage(ledger, rows, period, source),
                         "issue_count": sum(len(items) for items in by_code.values()), "group_count": len(groups),
                         "groups": groups[:limit], "current_accounts": _balances(ledger, rows, account),
                         "open_advances": _outstanding(rows)})


def _relations(index):
    links = defaultdict(set)
    for key, row in index.items():
        targets = [row.get("related_transaction_id"), row.get("writeoff_transaction_id")]
        targets.extend(item["transaction_id"] for item in row.get("advance_settlements", []))
        for target in targets:
            if target in index:
                links[key].add(target)
                links[target].add(key)
    return links


def _tags(tx):
    tags = analysis.tx_tags(tx)
    if tx.get("x_project"):
        tags.add(str(tx["x_project"]))
    return tags


def _suggestions(rows, aliases):
    counts = Counter()
    for tx in rows:
        for tag in _tags(tx):
            counts["tag", tag] += 1
        if tx.get("x_member"):
            counts["member", tx["x_member"]] += 1
        name = tx.get("merchant")
        if name:
            counts["merchant", aliases.get(name, name)] += 1
    return [{"by": key, "value": value, "count": count} for (key, value), count in
            sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])) if key != "merchant" or count > 1]


def group(ledger, *, month=None, start=None, end=None, tag=None, merchant=None, member=None,
          query=None, include=(), exclude=()):
    """Select a temporary event, then follow explicit links in either direction, once per row."""
    period = _period(month, start, end)
    index = _lookup(ledger)
    include, exclude = _ids(ledger, index, include), _ids(ledger, index, exclude)
    if include & exclude:
        raise ValueError("Cannot include and exclude the same transaction")
    aliases = ledger.get("preferences", {}).get("merchant_aliases", {})
    rows = reporting_basis.attributed_rows(_within(ledger["transactions"], period), getattr(ledger, "profile", {}))
    scope = {tx["id"] for tx in rows}
    rows = [tx for tx in rows if tx["id"] not in exclude]
    if not any((tag, merchant, member, query, include)):
        return {**_header(ledger, period), "suggestions": _suggestions(rows, aliases)}
    confirmed = {key: "指定流水" for key in include}
    pending = {}
    for tx in rows:
        key, name = tx["id"], tx.get("merchant")
        if key in confirmed or not any((tag, merchant, member, query)):
            continue
        if tag and tag not in _tags(tx) or member and member != tx.get("x_member"):
            continue
        if merchant and aliases.get(merchant, merchant) != aliases.get(name, name):
            continue
        if query and query not in _tags(tx):
            if any(query.casefold() in str(tx.get(field) or "").casefold()
                   for field in ("note", "merchant", "x_project", "category", "x_location")):
                pending[key] = "仅文字相符"
            continue
        confirmed[key] = "标签或项目" if tag or query else "指定商户或已确认别名" if merchant else "指定成员"
    links = _relations(index)
    queue = list(confirmed)
    while queue:
        key = queue.pop()
        for other in sorted(links[key]):
            if other not in confirmed and other not in exclude:
                confirmed[other] = "已关联 " + key
                queue.append(other)
    # Conflicting identities are unresolved, never merge or choose a winner just by order.
    seen = defaultdict(set)
    for key in confirmed:
        for reference in source_ids(index[key]):
            seen[reference].add(key)
    for owners in seen.values():
        if len(owners) > 1:
            for key in owners:
                confirmed.pop(key, None)
                pending[key] = "同一来源单号对应多笔流水"
    for key in confirmed:
        pending.pop(key, None)
    def entries(selected):
        return [{**_row(index[key]), "reason": selected[key], "outside_period": key not in scope}
                for key in sorted(selected, key=lambda key: (index[key]["occurred_at"], key))]
    selected = [index[key] for key in confirmed]
    totals = _metrics(ledger, selected, period)["totals"]
    cash = [tx for tx in selected if tx.get("balance_effect") is not False]
    payments = _amount(tx for tx in cash if tx["type"] == "expense")
    receipts = _amount(tx for tx in cash if tx["type"] in {"income", "refund"})
    advances = _outstanding(selected)
    return {**_header(ledger, period), "confirmed": entries(confirmed), "candidates": entries(pending),
            "excluded_ids": sorted(exclude), "totals": totals, "open_advances": advances,
            "cash_paid": payments, "cash_received": receipts, "net_outflow": _difference(payments, receipts),
            "personal_spending": _difference(totals["expense"], totals["refund"]),
            "advanced": _amount(tx for tx in selected if tx.get("advance")),
            "reimbursed": _amount(tx for tx in cash if tx.get("relation") in {"repayment", "reimbursement"}),
            "outstanding": money_sum(item["outstanding"] for item in advances)}


def _spending_breakdown(rows, parents):
    by_category, by_kind, subscriptions = defaultdict(list), defaultdict(list), defaultdict(list)
    for tx in rows:
        if not counts_as(tx, "expense"):
            continue
        category = tx.get("category") or "其他"
        by_category[parents.get(category, category)].append(tx)
        labels = analysis.tx_tags(tx)
        subscription = "订阅" in labels or category == "订阅"
        if labels & {"一次性", "一次性支出", "one_off"}:
            kind = "one_off"
        elif subscription or labels & {"固定", "固定支出", "fixed"}:
            kind = "fixed"
        else:
            kind = "other"
        by_kind[kind].append(tx)
        if subscription and tx.get("merchant"):
            subscriptions[tx["merchant"]].append(tx)
    return by_category, by_kind, subscriptions


def _stats(rows):
    total = _amount(rows)
    average = decimal_amount(decimal_amount(total) / len(rows)) if rows else None
    return {"amount": total, "count": len(rows), "average": average,
            "ids": [tx["id"] for tx in sorted(rows, key=lambda tx: decimal_amount(tx["amount"]), reverse=True)]}


def _changes(current, previous):
    results = []
    for label in sorted(current.keys() | previous.keys()):
        now, before = _stats(current.get(label, [])), _stats(previous.get(label, []))
        results.append({"label": label, "current": now, "previous": before,
                        "delta": _difference(now["amount"], before["amount"])})
    return sorted(results, key=lambda item: -abs(item["delta"]))


def _subscription_checks(current, previous):
    checks = []
    for item in _changes(current, previous):
        if item["current"]["count"] > 1:
            checks.append({**item, "reason": "同一商户本期有多笔订阅，核对是否属于不同项目"})
        elif item["current"]["count"] == item["previous"]["count"] == 1 and item["delta"] > 0:
            checks.append({**item, "reason": "同一商户的订阅扣款金额变高，需核实套餐和周期"})
    return checks


def _coverage_gaps(coverage, period, providers):
    # The first/last row of an export does not establish statement boundaries.
    return sorted(provider for provider in providers if not any(
        entry["provider"] == provider and entry["declared_period"]
        and entry["start"] <= period["start"] and entry["end"] >= period["end"]
        for entry in coverage["statements"]))


def month_check(ledger, *, month=None, exclude=(), details=False):
    """Reconcile category deltas to gross spending. Refunds remain on their actual dates."""
    index = _lookup(ledger)
    excluded = _ids(ledger, index, exclude)
    today = local_today()
    current_month = today.strftime("%Y-%m")
    month = month or current_month
    full = analysis.resolve_period(month=month)
    if month > current_month:
        raise ValueError("Cannot analyze a future month")
    partial = month == current_month and today.date().isoformat() < full["end"]
    period = analysis.resolve_period(range_name="this-month", now=today) if partial else full
    previous = analysis.previous_period(period)
    # In March, for example, there may be no corresponding 29th or 30th in February.
    matched = dict(period)
    if partial and previous["end"][-2:] < period["end"][-2:]:
        matched["end"] = month + "-" + previous["end"][-2:]
    visible = [tx for key, tx in index.items() if key not in excluded]
    rows, before = _within(visible, period), _within(visible, previous)
    compared = _within(rows, matched)
    now = _metrics(ledger, rows, period)
    base = _metrics(ledger, before, previous)
    current = now if matched == period else _metrics(ledger, compared, matched)
    parents = category_parent_map(ledger)
    categories, kinds, subscriptions = _spending_breakdown(compared, parents)
    old_categories, old_kinds, old_subscriptions = _spending_breakdown(before, parents)
    delta = {key: _difference(value, base["totals"][key]) for key, value in current["totals"].items()}
    changes = _changes(categories, old_categories)
    if money_sum(group["delta"] for group in changes) != delta["expense"]:
        raise ValueError("Category changes do not reconcile with total spending")
    coverage, prior = _coverage(ledger, rows, period), _coverage(ledger, before, previous)
    providers = set(coverage["providers"]) | set(prior["providers"])
    coverage["unverified_providers"] = _coverage_gaps(coverage, period, providers)
    prior["unverified_providers"] = _coverage_gaps(prior, previous, providers)
    concerns = []
    if not before or not compared:
        concerns.append("至少一期没有流水，空白期间不能视为零消费")
    if not providers or coverage["unverified_providers"] or prior["unverified_providers"]:
        concerns.append("部分来源缺少覆盖比较期间的明确账单区间")
    if coverage["accounts"] != prior["accounts"] or coverage["unassigned"] or prior["unassigned"]:
        concerns.append("两期账户范围不同或有未指定账户")
    month_ids = {tx["id"] for tx in rows + before}
    review = []
    for item in build_review_queue(ledger):
        ids = _evidence_ids(item)
        if month_ids.intersection(ids) and item["code"] in {
                "source_conflict", "duplicate_suspected", "credit_repayment", "own_transfer",
                "category_type_mismatch", "unmatched_refund"}:
            review.append({"code": item["code"], "ids": ids, "key": item["key"]})
    if review:
        concerns.append("仍有可能影响收支的核对项，先核实再判断消费变化")
    if excluded:
        concerns.append("临时排除的交易仅影响本次分析")
    result = {
        **_header(ledger, period), "excluded_ids": sorted(excluded),
        "totals": now["totals"], "coverage": coverage,
        "net_spending": _difference(now["totals"]["expense"], now["totals"]["refund"]),
        "comparison": {
            "basis": "same_elapsed_days" if partial else "full_months",
            "period": matched, "totals": current["totals"], "previous_period": previous,
            "previous_totals": base["totals"], "previous_coverage": prior,
            "scope": "仅比较已记录金额，不据此推断实际消费趋势" if concerns else "按两期账单覆盖范围比较",
            "limitations": concerns, "delta": delta if before and compared else None,
            "by_category": changes if before and compared else [],
            "by_kind": _changes(kinds, old_kinds) if before and compared else [],
        },
        "by_category": now["by_category"], "budgets": budget_progress(ledger, rows, period),
        "remaining_days": (date.fromisoformat(full["end"]) - date.fromisoformat(period["end"])).days,
        "subscription_checks": _subscription_checks(subscriptions, old_subscriptions),
        "outliers": [{"id": item["id"], "amount": item["amount"], "reason": item["reason"]} for item in now["outliers"]],
        "review": review, "open_advances": _outstanding(rows),
        "excluded_from_totals_ids": [tx["id"] for tx in rows if tx.get("excluded_from_totals")],
        "refunds": [_row(tx) for tx in rows if counts_as(tx, "refund")],
    }
    if "income_basis" in now:
        result["income_basis"] = now["income_basis"]
        result["income_evidence"] = now["income_evidence"]
    if details:
        result["rows"] = [_row(tx) for tx in rows]
        result["previous_rows"] = [_row(tx) for tx in before]
    return json_numbers(result)
