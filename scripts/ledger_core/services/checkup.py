"""Read-only views over one revision of the ledger. Never approve or repair a finding here."""
from collections import Counter, defaultdict
from datetime import date, datetime

from ..domain.metrics import (account_balances, budget_progress, category_parent_map, check_currencies,
                              expense_amount, income_splits, json_numbers, summarize, tx_day)
from ..domain.money import decimal_amount, format_money, money_sum
from ..domain.semantics import counts_as, remaining_amount
from ..domain.sources import source_ids
from . import analysis, reporting_basis, work_funds
from .common import local_today
from .inspections import balance_comparison, build_review_queue, statement_lines, structural_issues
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
        raise ValueError("Duplicate transaction IDs. Run checkup --deep before grouping or comparing rows.")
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
    row = {key: tx[key] for key in fields if tx.get(key) is not None}
    return {**row, **work_funds.row_fields(tx), "sources": sources_for(tx)}


def _accounts(tx):
    return {value for value in (tx.get("account_id") or tx.get("account"),
                                tx.get("to_account_id") or tx.get("to_account")) if value}


def _coverage(ledger, rows, period, source=None):
    days = [tx_day(tx) for tx in rows if tx_day(tx)]
    accounts = sorted({key for tx in rows for key in _accounts(tx)})
    providers = sorted({item["id"] for tx in rows for item in sources_for(tx)})
    statements = []
    for item in ledger.get("imports") or []:
        if not isinstance(item, dict):
            continue
        window = item.get("coverage") or {}
        if not window or not isinstance(window, dict) or source and item.get("provider") != source:
            continue
        start = str(window.get("start") or window.get("min") or "")[:10]
        end = str(window.get("end") or window.get("max") or "")[:10]
        if (period["start"] and end and end < period["start"]) or (period["end"] and start and start > period["end"]):
            continue
        statements.append({"id": item.get("id"), "provider": item.get("provider"), "start": start,
                           "end": end, "count": item.get("count"), "source_total": item.get("source_total"),
                           "line_evidence": statement_lines(item) is not None,
                           "completeness": item.get("completeness"),
                           "declared_period": bool(window.get("start") and window.get("end"))})
    scope = "流水日期不证明账单完整，原件笔数和金额按整份账单列示。"
    if any(not item["line_evidence"] for item in statements):
        scope += "部分账单缺少逐行核对依据，不能据此判断是否漏记。"
    return {"count": len(rows), "first": min(days, default=None), "last": max(days, default=None),
            "accounts": accounts, "unassigned": sum(not _accounts(tx) for tx in rows),
            "providers": providers, "statements": statements, "scope": scope}


def _metrics(ledger, rows, period, member=None):
    result = summarize(rows, period=period, category_parents=category_parent_map(ledger))
    return reporting_basis.apply(result, rows, getattr(ledger, "profile", {}), member=member)


def _amount(rows):
    return money_sum(tx["amount"] for tx in rows)


def _difference(current, previous):
    return float(decimal_amount(current) - decimal_amount(previous))


def _outstanding(rows):
    return [{"id": tx["id"], "paid": tx["amount"], "outstanding": float(remaining_amount(tx)),
             "settlement_ids": [item["transaction_id"] for item in tx.get("advance_settlements", [])]}
            for tx in rows if tx.get("advance") == "open"]


def _intersects(period, first, last):
    if period["start"] and (not last or last < period["start"]):
        return False
    if period["end"] and (not first or first > period["end"]):
        return False
    return True


def _balances(ledger, selected, account, *, observations_period=None):
    observed = latest_observations(ledger, include_unavailable=True)
    selected_accounts = {value for row in selected for value in _accounts(row)}
    if observations_period:
        selected_accounts.update(key for key, item in observed.items()
                                 if _intersects(observations_period, item["date"], item["date"]))
    results = []
    for item in account_balances(ledger):
        keys = {item["name"], item["id"]}
        if account and account not in keys:
            continue
        if not account and not selected_accounts.intersection(keys):
            continue
        result = {key: item[key] for key in ("id", "name", "balance", "opening_confirmed")}
        if item.get("role"):
            result["role"] = item["role"]
        result["limitations"] = [] if item["opening_confirmed"] else ["期初余额未确认，账面余额仅按现有流水推算"]
        observation = observed.get(item["id"])
        if observation:
            day = observation["date"]
            result["observation"] = {key: observation[key] for key in ("date", "amount", "scope", "scope_confirmed")}
            # A confirmed cash amount may have a narrower scope than the book balance.
            pair, limitation = balance_comparison(observation)
            if limitation:
                result["limitations"].append(limitation)
            else:
                result["observation"]["book_at_confirmation"] = pair["book_balance"]
                result["observation"]["book_difference_at_confirmation"] = pair["book_minus_reported"]
            result["later_ids"] = [tx["id"] for tx in ledger["transactions"]
                                   if tx_day(tx) > day and keys.intersection(_accounts(tx))]
        results.append(result)
    return results


def _evidence_ids(item):
    return (item.get("facts") or {}).get("ids") or ([item["transaction_id"]] if item.get("transaction_id") else [])


def _evidence_in_period(item, period, source=None, account=None):
    """Statement omissions and account observations can exist without a ledger row."""
    facts = item["facts"]
    if source and source != facts.get("provider"):
        return False
    if account and account not in facts.get("account_ids", ()):
        return False
    first, last = facts.get("day") or facts.get("start"), facts.get("day") or facts.get("end")
    # Statement posting and the transaction can fall in different months.
    # Match either day, never the intervening months.
    day = facts.get("transaction_day")
    return _intersects(period, first, last) or bool(day and _intersects(period, day, day))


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
    if code in {"balance_difference", "statement_mismatch"}:
        result["facts"] = facts
        amount = item.get("amount")
    if code == "stale_advance" and row:
        amount = float(remaining_amount(row))
        result["detail"] = f"垫付尚有 {amount:.2f} 待收回"
    if amount is not None:
        result["amount"] = abs(decimal_amount(amount))
    if row and code in {"credit_repayment", "own_transfer", "duplicate_suspected"} and counts_as(row, row["type"]):
        effect = expense_amount(row) if row["type"] == "expense" else decimal_amount(row["amount"])
        if effect is not None and not row.get("splits"):
            result["if_confirmed"] = {"metric": row["type"], "delta": -effect}
    return result


def checkup(ledger, *, month=None, start=None, end=None, account=None, source=None, code=None, limit=3,
            details=False, scan="basic"):
    """Scope findings after matching, so evidence across accounts and periods is preserved."""
    if limit < 1:
        raise ValueError("--limit must be positive")
    period = _period(month, start, end)
    # Validate the whole document before doing arithmetic or indexing corrupt rows.
    issues = structural_issues(ledger) if scan == "deep" else []
    integrity = {"ok": not issues, "issue_count": len(issues), "issues": issues}
    extra = {"integrity": integrity} if scan == "deep" else {}
    unsafe = {"invalid_transaction", "invalid_id", "duplicate_id", "invalid_amount", "invalid_type",
              "invalid_account", "invalid_budget", "invalid_budget_amount", "invalid_bill"}
    if any(i["code"] in unsafe or (i["code"] == "missing_field" and i["field"] in
                                   {"amount", "id", "type", "occurred_at"}) for i in issues):
        return {**_header(ledger, period), **extra, "analysis_skipped": True,
                "groups": [], "group_count": 0, "issue_count": len(issues), "open_advances": [],
                "current_accounts": [], "coverage": {"accounts": [], "statements": [],
                                                     "scope": "账本结构异常，未计算金额和覆盖范围。"}}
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
    for item in build_review_queue(ledger, scan=scan):
        if scan == "deep" and item["code"] in {"duplicate_suspected", "source_conflict"}:
            ids = _evidence_ids(item)
            for other in ids[:-1]:
                issues.append({"code": "likely_duplicate", "message": item["detail"],
                               "id": ids[-1], "duplicate_id": other})
        if code and item["code"] != code:
            continue
        if item["code"] in {"statement_mismatch", "balance_difference"}:
            if _evidence_in_period(item, period, source, account):
                by_code[item["code"]].append(_issue(item, index, details))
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
    integrity.update(ok=not issues, issue_count=len(issues))
    for issue in issues:
        kind = issue["code"]
        if kind in {"category_type_mismatch", "likely_duplicate"} or (code and kind != code):
            continue
        key = issue.get("id")
        if key and key not in selected or not key and (account or source or period["start"] or period["end"]):
            continue
        by_code[kind].append({"code": kind, "ids": [key] if key else [], "detail": issue["message"],
                              "action": "核对原始记录，确认后再处理。"})
    high_impact = {"source_conflict", "duplicate_suspected", "credit_repayment", "own_transfer",
                   "negative_balance", "category_type_mismatch", "statement_mismatch", "balance_difference"}
    groups = []
    for kind, issues in by_code.items():
        issues.sort(key=lambda issue: issue.get("amount", 0), reverse=True)
        groups.append({"code": kind, "count": len(issues), "largest_amount": issues[0].get("amount"),
                       "items": issues if details else issues[:1]})
    groups.sort(key=lambda group: (group["code"] not in high_impact, -(group["largest_amount"] or 0), group["code"]))
    return json_numbers({**_header(ledger, period), **extra, "coverage": _coverage(ledger, rows, period, source),
                         "issue_count": sum(len(items) for items in by_code.values()), "group_count": len(groups),
                         "groups": groups[:limit],
                         "current_accounts": [] if not account and scan != "legacy" and not details else _balances(
                             ledger, rows, account, observations_period=None if source else period),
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
    for field in ("x_project", "x_trip"):
        if tx.get(field):
            tags.add(str(tx[field]))
    return tags


def _travel(tx):
    if tx.get("x_trip"):
        return "行程"
    text = " ".join(str(tx.get(k) or "") for k in ("merchant", "note", "category", "tags", "x_project"))
    return next((word for word in ("出差", "出行", "旅行", "旅游", "高铁", "火车票", "机票", "航班",
                                   "机场", "酒店", "住宿", "民宿", "景区") if word in text), None)


def _location(tx):
    value = tx.get("x_location") or tx.get("x_city")
    return value.strip() if isinstance(value, str) else ""


def _event_windows(rows):
    """Split independent visits to the same place instead of suggesting a lifetime total."""
    events = defaultdict(list)
    for tx in rows:
        if tx.get("type") != "expense" or tx.get("excluded_from_totals"):
            continue
        location = _location(tx)
        travel = _travel(tx)
        if not (location or travel):
            continue
        event = (date.fromisoformat(tx_day(tx)), tx["id"])
        if location:
            events[location].append(event)
        if travel and location != "出行":
            events["出行"].append(event)
    windows = {}
    for value, matches in events.items():
        matches.sort()
        start = 0
        for end in range(1, len(matches) + 1):
            if end < len(matches) and (matches[end][0] - matches[end - 1][0]).days <= 1:
                continue
            if end - start >= 2:
                ids = tuple(key for _, key in matches[start:end])
                # A single visit should not be suggested twice under two labels.
                if value != "出行" or ids not in windows:
                    windows[ids] = {
                        "by": "query", "value": value, "count": len(ids),
                        "start": matches[start][0].isoformat(), "end": matches[end - 1][0].isoformat(),
                        "reason": "同日或相邻日期有出行记录" if value == "出行" else "同一地点，日期相近",
                    }
            start = end
    return sorted(windows.values(), key=lambda item: (item["end"], item["count"], item["value"]), reverse=True)


def _suggestions(rows, aliases):
    counts = Counter()
    for tx in rows:
        for tag in _tags(tx):
            counts["tag", tag] += 1
        if tx.get("splits"):
            for member in {part.get("member_id") or "未分配" for part in income_splits(tx)}:
                counts["member", member] += 1
        elif tx.get("x_member"):
            counts["member", tx["x_member"]] += 1
        name = tx.get("merchant")
        if name:
            counts["merchant", aliases.get(name, name)] += 1
    return _event_windows(rows) + [
        {"by": key, "value": value, "count": count} for (key, value), count in
        sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])) if key != "merchant" or count > 1]


def _nearby(rows, seeds, aliases):
    """Only direct matches can seed an event. Never expand through a guessed neighbour."""
    locations, merchants, times = defaultdict(set), defaultdict(set), defaultdict(set)
    travel_days, projects = set(), set()
    for tx in rows:
        if tx["id"] not in seeds or tx.get("type") != "expense":
            continue
        time = datetime.fromisoformat(tx["occurred_at"])
        day = time.toordinal()
        if location := _location(tx):
            locations[day].add(location)
        if name := tx.get("merchant"):
            merchants[day].add(aliases.get(name, name))
        if _travel(tx):
            travel_days.add(day)
        if time.hour or time.minute:
            times[day].add(time.hour * 60 + time.minute)
        projects.update(str(tx[k]) for k in ("x_project", "x_trip") if tx.get(k))
    for tx in rows:
        if tx["id"] in seeds or tx.get("type") != "expense" or tx.get("excluded_from_totals"):
            continue
        if any(tx.get(k) and str(tx[k]) not in projects for k in ("x_project", "x_trip")):
            continue
        time = datetime.fromisoformat(tx["occurred_at"])
        day, minute = time.toordinal(), time.hour * 60 + time.minute
        location, name = _location(tx), tx.get("merchant")
        for nearby in (day, day - 1, day + 1):
            if location and locations.get(nearby) and location not in locations[nearby]:
                continue
            if location and location in locations.get(nearby, ()):
                reason = f"同在{location}，日期相近"
            elif name and aliases.get(name, name) in merchants.get(nearby, ()):
                reason = "同一商户或已确认别名，日期相近"
            elif nearby in travel_days and (signal := _travel(tx)):
                reason = f"行程前后有{signal}记录"
            elif nearby == day and minute and any(0 < abs(minute - t) <= 90 for t in times.get(day, ())):
                reason = "仅时间相近，同一天相差不超过 90 分钟"
            else:
                continue
            yield tx["id"], reason
            break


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
    eligible = []
    for tx in rows:
        key, name = tx["id"], tx.get("merchant")
        if member and not reporting_basis.matches_member(tx, member):
            continue
        if merchant and aliases.get(merchant, merchant) != aliases.get(name, name):
            continue
        eligible.append(tx)
        if key in confirmed or not any((tag, merchant, member, query)):
            continue
        if tag and tag not in _tags(tx):
            continue
        if query and query not in _tags(tx):
            if query == "出行" and (signal := _travel(tx)):
                pending[key] = f"有{signal}记录，行程待确认"
            elif query == _location(tx):
                pending[key] = f"地点为{query}，用途待确认"
            elif any(query.casefold() in str(tx.get(field) or "").casefold()
                     for field in ("note", "merchant", "x_project", "x_trip", "category", "x_location", "x_city")):
                pending[key] = "仅文字相符"
            continue
        confirmed[key] = "标签、项目或行程" if tag or query else "指定商户或已确认别名" if merchant else "指定成员"
    if (tag or query or include) and (confirmed or pending):
        pending.update(_nearby(eligible, confirmed.keys() | pending.keys(), aliases))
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
    totals = _metrics(ledger, selected, period, member)["totals"]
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
        if expense_amount(tx) is None:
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
    total = money_sum(expense_amount(tx) for tx in rows)
    average = decimal_amount(decimal_amount(total) / len(rows)) if rows else None
    return {"amount": total, "count": len(rows), "average": average,
            "ids": [tx["id"] for tx in sorted(rows, key=expense_amount, reverse=True)]}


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
    gaps = []
    start, end = date.fromisoformat(period["start"]).toordinal(), date.fromisoformat(period["end"]).toordinal()
    for provider in sorted(providers):
        cursor = start
        windows = sorted((entry["start"], entry["end"]) for entry in coverage["statements"]
                         if entry["provider"] == provider and entry["declared_period"])
        for first, last in windows:
            try:
                left, right = date.fromisoformat(first).toordinal(), date.fromisoformat(last).toordinal()
            except ValueError:
                continue
            if left > cursor:
                break
            cursor = max(cursor, right + 1)
        if cursor <= end:
            gaps.append(provider)
    return gaps


def _movement(delta, currency):
    if delta == 0:
        return "持平"
    return ("增加 " if delta > 0 else "减少 ") + format_money(abs(delta), currency)


def _driver(change, currency, flagged):
    current, prior = change["current"], change["previous"]
    count, before = current["count"], prior["count"]
    reason = change["label"] + _movement(change["delta"], currency)
    count_effect = average_effect = None
    if count and before:
        # Hold the prior average constant first. Use its unrounded value and
        # assign the residual cent to the second term so both reconcile.
        count_effect = decimal_amount(decimal_amount(prior["amount"]) * (count - before) / before)
        average_effect = decimal_amount(change["delta"]) - count_effect
        reason += (f"，由 {before} 笔变为 {count} 笔，均价从 {format_money(prior['average'], currency)}"
                   f" 变为 {format_money(current['average'], currency)}")
        if count_effect and average_effect:
            reason += (f"。按上期均价，笔数变化使支出{_movement(count_effect, currency)}，"
                       f"均价变化使支出{_movement(average_effect, currency)}")
    else:
        reason += f"，本期记录 {count} 笔，上期没有该类记录" if count else f"，上期记录 {before} 笔，本期未记录"
    pending = sorted(flagged.intersection(current["ids"] + prior["ids"]))
    if pending:
        reason += f"，其中 {len(pending)} 笔待核"
    return {**change, "reason": reason, "count_effect": count_effect, "average_effect": average_effect,
            "flagged_ids": pending}


def _explain_expenses(ledger, period, previous, compared, before, delta, categories, kinds, review):
    currency = ledger["currency"]
    flagged = {key for issue in review for key in issue["ids"]}
    current_flags, previous_flags = [
        [tx for tx in rows if tx["id"] in flagged and expense_amount(tx) is not None] for rows in (compared, before)
    ]
    drivers = [_driver(change, currency, flagged) for change in categories[:3] if change["delta"]]
    one_off = next((item["delta"] for item in kinds if item["label"] == "one_off"), 0)
    rest = _difference(delta, one_off)
    summary = (f"{period['start']} 至 {period['end']} 已记录支出比 {previous['start']} 至 {previous['end']}"
               f" {_movement(delta, currency)}。")
    if any(item["label"] == "one_off" for item in kinds):
        summary += f"标为一次性的支出{_movement(one_off, currency)}，其余支出{_movement(rest, currency)}。"
    elif drivers:
        summary += f"变化最大的是{drivers[0]['label']}，{_movement(drivers[0]['delta'], currency)}。"
    if review:
        summary += "仍有待核项，暂不能据此认定消费习惯变化。"
    return {"summary": summary, "one_off_delta": one_off, "other_delta": rest,
            "drivers": drivers, "remaining_category_delta": _difference(delta, money_sum(item["delta"] for item in drivers)),
            "flagged_ids": sorted(tx["id"] for tx in current_flags + previous_flags),
            "flagged_delta": _difference(_stats(current_flags)["amount"], _stats(previous_flags)["amount"])}


def month_check(ledger, *, month=None, exclude=(), details=False, scan="legacy"):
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
    kind_changes = _changes(kinds, old_kinds)
    if money_sum(group["delta"] for group in changes) != delta["expense"]:
        raise ValueError("Category changes do not reconcile with total spending")
    if money_sum(group["delta"] for group in kind_changes) != delta["expense"]:
        raise ValueError("Kind changes do not reconcile with total spending")
    coverage, prior = _coverage(ledger, rows, period), _coverage(ledger, before, previous)
    comparable = coverage if matched == period else _coverage(ledger, compared, matched)
    providers = set(comparable["providers"]) | set(prior["providers"])
    coverage["unverified_providers"] = _coverage_gaps(coverage, period, providers)
    comparable["unverified_providers"] = _coverage_gaps(comparable, matched, providers)
    prior["unverified_providers"] = _coverage_gaps(prior, previous, providers)
    concerns = []
    if not before or not compared:
        concerns.append("至少一期没有流水，空白期间不能视为零消费")
    if not providers or comparable["unverified_providers"] or prior["unverified_providers"]:
        concerns.append("部分来源缺少覆盖比较期间的明确账单区间")
    if comparable["accounts"] != prior["accounts"] or comparable["unassigned"] or prior["unassigned"]:
        concerns.append("两期账户范围不同或有未指定账户")
    if matched != period:
        concerns.append(f"上月天数较少，比较仅截至 {matched['end']}，本月合计仍含此后已记录的流水")
    month_ids = {tx["id"] for tx in compared + before}
    review = []
    for item in build_review_queue(ledger, scan=scan):
        ids = _evidence_ids(item)
        if item["code"] in {"statement_mismatch", "balance_difference"}:
            if ids and excluded.issuperset(ids):
                continue
            if _evidence_in_period(item, matched) or _evidence_in_period(item, previous):
                review.append(_issue(item, index, details=False))
            continue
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
            "period": matched, "totals": current["totals"], "previous_period": previous, "coverage": comparable,
            "previous_totals": base["totals"], "previous_coverage": prior,
            "scope": "仅比较已记录金额，不据此推断实际消费趋势" if concerns else "按两期账单覆盖范围比较",
            "limitations": concerns, "delta": delta if before and compared else None,
            "by_category": changes if before and compared else [],
            "by_kind": kind_changes if before and compared else [],
            "explanation": _explain_expenses(ledger, matched, previous, compared, before, delta["expense"],
                                             changes, kind_changes, review) if before and compared else None,
        },
        "by_category": now["by_category"], "budgets": budget_progress(ledger, rows, period),
        "remaining_days": (date.fromisoformat(full["end"]) - date.fromisoformat(period["end"])).days,
        "subscription_checks": _subscription_checks(subscriptions, old_subscriptions),
        "outliers": [{"id": item["id"], "amount": item["amount"], "reason": item["reason"]} for item in now["outliers"]],
        "review": review, "open_advances": _outstanding(rows),
        "excluded_from_totals_ids": [tx["id"] for tx in rows if tx.get("excluded_from_totals")
                                     or (tx.get("custody_settlements") and expense_amount(tx) is None)],
        "refunds": [_row(tx) for tx in rows if counts_as(tx, "refund")],
    }
    if "income_basis" in now:
        result["income_basis"] = now["income_basis"]
        result["income_evidence"] = now["income_evidence"]
    if details:
        result["rows"] = [_row(tx) for tx in rows]
        result["previous_rows"] = [_row(tx) for tx in before]
    return json_numbers(result)
