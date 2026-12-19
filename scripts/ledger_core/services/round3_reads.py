"""One read against an already loaded ledger and its confirmed profile.

The caller owns loading, versioning and transport. Amounts are in the book's
currency. A page only limits evidence, never the rows used for calculation.
"""
from datetime import date, timedelta
import re

from ..domain.metrics import (budget_progress, category_parent_map, check_currencies, expense_amount,
                              json_numbers, summarize, tx_day)
from ..domain.money import decimal_amount, money_sum
from ..storage.repository import Ledger
from . import analysis, checkup, reporting_basis, workbench, work_funds
from .common import local_today
from .evidence import sources_for


def _flag(params, key):
    value = params.get(key, False)
    if str(value).lower() in {"0", "1", "true", "false", "yes", "no"}:
        return str(value).lower() in {"1", "true", "yes"}
    raise ValueError(f"{key} must be a boolean")


def _positive(value, name, maximum=None):
    if not re.fullmatch(r"[0-9]+", str(value)) or int(value) < 1 or (maximum and int(value) > maximum):
        raise ValueError(f"Invalid {name}")
    return int(value)


def _period(params, default="all"):
    month = params.get("month")
    start, end = (workbench.day_filter(params.get(k)) for k in ("start", "end"))
    if sum(bool(x) for x in (month, params.get("period"), params.get("range"), start or end)) > 1:
        raise ValueError("Choose one month, period or start/end range")
    today = local_today()
    day = today.date()
    if start or end:
        return analysis.resolve_period(start=start, end=end, now=today)
    name = (month or params.get("period") or params.get("range") or default).replace("_", "-")
    if re.fullmatch(r"\d{4}-\d{2}", name):
        if name != day.strftime("%Y-%m"):
            return analysis.resolve_period(month=name, now=today)
        name = "this-month"
    if name == "this-month" and (day + timedelta(days=1)).month != day.month:
        return analysis.resolve_period(month=day.strftime("%Y-%m"), now=today)
    if name in {"today", "yesterday"}:
        when = (day - timedelta(days=name == "yesterday")).isoformat()
        return analysis.resolve_period(start=when, end=when, now=today)
    if name in {"this-week", "last-week"}:
        monday = day - timedelta(days=day.weekday())
        start = monday if name == "this-week" else monday - timedelta(days=7)
        end = day if name == "this-week" else monday - timedelta(days=1)
        return analysis.resolve_period(start=start.isoformat(), end=end.isoformat(), now=today)
    name = {"last-7-days": "last7", "last-30-days": "last30"}.get(name, name)
    if name not in {"all", "this-month", "last-month", "last7", "last30", "this-quarter",
                    "last-quarter", "this-year", "last-year"}:
        raise ValueError("Unsupported period")
    return analysis.resolve_period(range_name=name, now=today)


def _accounts(book, params, period=None):
    check_currencies(book["accounts"], book["currency"])
    as_of = (period or {}).get("end")
    all_accounts, groups = workbench.account_view(work_funds.through(book, as_of))
    accounts = all_accounts
    requested = params.get("account") or params.get("id")
    if requested:
        accounts = [a for a in accounts if requested in (a["id"], a["name"])]
        if not accounts:
            raise ValueError("Unknown account")
    # Observations are point-in-time evidence and may cover only part of an
    # account. Aggregate current book balances, including overdrawn assets.
    result = {"accounts": accounts, "totals": work_funds.household_totals(accounts), "basis": "book_balance",
              "unknown_openings": [a["id"] for a in accounts if not a["opening_confirmed"] and a.get("role") != "work"]}
    if period is not None:
        result["work_funds"] = work_funds.project(book, start=period["start"], as_of=as_of, accounts=all_accounts)
    if not requested:
        result["account_balance_groups"] = groups
    return result


def _select(book, params, period, parents):
    rows = analysis.filter_transactions(book["transactions"], start=period["start"], end=period["end"],
                                        query=params.get("keyword"), category=params.get("category"),
                                        category_parents=parents, method=params.get("method"))
    rows = reporting_basis.attributed_rows(rows, book.profile)
    if params.get("member"):
        rows = [r for r in rows if reporting_basis.matches_member(r, params["member"], "未标注")]
    if params.get("merchant"):
        aliases = book.get("preferences", {}).get("merchant_aliases", {})
        merchant = aliases.get(params["merchant"], params["merchant"])
        rows = [r for r in rows if aliases.get(r.get("merchant"), r.get("merchant")) == merchant]
    if params.get("tag"):
        rows = [r for r in rows if params["tag"] in analysis.tx_tags(r)]
    if "min_amount" in params or "max_amount" in params:
        minimum = decimal_amount(params.get("min_amount", 0))
        maximum = decimal_amount(params["max_amount"]) if "max_amount" in params else None
        if minimum < 0 or (maximum is not None and maximum < minimum):
            raise ValueError("Invalid amount range")
        rows = [r for r in rows if minimum <= decimal_amount(r["amount"])
                and (maximum is None or decimal_amount(r["amount"]) <= maximum)]
    fields = ("id", "type", "account", "source", "basis", "account_scope", "income_group", "query")
    filters = {key: params[key] for key in fields if params.get(key)}
    if not filters:
        return rows
    names = {item["id"]: item["name"] for item in book["accounts"]}
    if "account" in filters:
        names_to_ids = {name: key for key, name in names.items()}
        filters["account"] = names_to_ids.get(filters["account"], filters["account"])
    if "id" in filters:
        filters["id"] = book.get("identity_aliases", {}).get(filters["id"], filters["id"])
    evidence, work_ids = {}, set()
    if filters.get("basis") in {"income", "work"} or "income_group" in filters:
        evidence = _income(rows, book.profile, parents)
        if filters.get("basis") == "work":
            _, work_ids = workbench.work_summary(rows, evidence, book.profile)
    return workbench.matching_transactions(rows, filters, None, evidence, work_ids, parents, names)


def _income(rows, profile, parents):
    metrics = workbench.metrics_for(rows, profile, parents) if profile.get("reporting") else {}
    return workbench.income_evidence(metrics, rows)


def _page(rows, params, default):
    size = _positive(params.get("page_size", params.get("limit", default)), "page_size", 100)
    pages = max(1, (len(rows) + size - 1) // size)
    page = min(_positive(params.get("page", 1), "page"), pages)
    first = (page - 1) * size
    return {"total": len(rows), "page": page, "pages": pages, "page_size": size,
            "rows": rows[first:first + size]}


def _transactions(book, params, rows, parents, *, default=workbench.PAGE_SIZE, compact=False):
    sort = params.get("sort") or params.get("sort_by") or "date"
    order = params.get("order", "desc")
    if sort.endswith(("_asc", "_desc")):
        sort, order = sort.rsplit("_", 1)
    if sort not in {"amount", "date", "occurred_at"} or order not in {"asc", "desc"}:
        raise ValueError("Invalid sort or order")

    def key(tx):
        stamp = tx["occurred_at"], tx["id"]
        return (decimal_amount(tx["amount"]), *stamp) if sort == "amount" else stamp

    page = _page(sorted(rows, key=key, reverse=order == "desc"), params, default)
    details = _flag(params, "details")
    names = {item["id"]: item["name"] for item in book["accounts"]}
    evidence = _income(page["rows"], book.profile, parents)
    outgoing = set() if compact else work_funds.outgoing_ids(book, page["rows"])
    output = []
    for tx in page["rows"]:
        row = workbench.transaction_row(tx, sources_for(tx), evidence.get(tx["id"]), names,
                                        member=params.get("member"), outgoing=tx["id"] in outgoing)
        row.update({k: tx[k] for k in ("relation", "related_transaction_id", "advance", "balance_effect")
                    if k in tx})
        if compact:
            row = {k: row[k] for k in ("id", "occurred_at", "type", "amount", "category", "merchant",
                                        "member", "income_effect", "expense_effect") if row.get(k) is not None}
        elif params.get("id") or details:
            row = {**checkup._row(tx), **row}
        output.append(row)
    page["rows"] = output
    return page


def _metrics(book, rows, period, parents, member):
    return reporting_basis.apply(summarize(rows, period=period, category_parents=parents),
                                 rows, book.profile, member=member)


def _change(current, previous):
    if previous in (None, 0) or current is None:
        return None
    old = decimal_amount(previous)
    return float(round((decimal_amount(current) - old) * 100 / old, 1))


def _compare(book, params, period, parents, rows, metrics, *, yoy):
    if not period["start"] or not period["end"]:
        raise ValueError("Comparison requires a bounded period")
    current_period = dict(period)
    if yoy:
        if period["month"] and period.get("kind") != "this-month":
            month = period["month"]
            previous = analysis.resolve_period(month=f"{int(month[:4]) - 1:04d}-{month[5:]}")
        else:
            start, end = [analysis.shift_date_years(date.fromisoformat(period[k]), -1).isoformat()
                          for k in ("start", "end")]
            previous = analysis.resolve_period(start=start, end=end)
            if period.get("month"):
                previous["month"] = start[:7]
    else:
        previous = analysis.previous_period(period)
    if period.get("kind") == "this-month" and previous["end"][-2:] < period["end"][-2:]:
        current_period["end"] = period["month"] + "-" + previous["end"][-2:]
        rows = [r for r in rows if tx_day(r) <= current_period["end"]]
        metrics = _metrics(book, rows, current_period, parents, params.get("member"))
    earlier = _select(book, params, previous, parents)
    prior = _metrics(book, earlier, previous, parents, params.get("member"))
    changes = {k + "_change_pct": _change(metrics["totals"][k], prior["totals"][k])
               if earlier and rows else None for k in ("income", "expense", "net")}
    if yoy:
        return {"period": previous, "current_period": current_period,
                **{k: prior["totals"][k] if earlier else None for k in ("income", "expense")},
                **{k: changes[k] for k in ("income_change_pct", "expense_change_pct")}}
    result = {"period": current_period, "totals": metrics["totals"], "previous_period": previous,
              "previous_label": previous["label"], "previous_totals": prior["totals"],
              "previous_count": prior["count"], **changes}
    if "raw_totals" in prior:
        result["previous_raw_totals"] = prior["raw_totals"]
    return result


def _summary(book, params, period, rows, parents):
    metrics = _metrics(book, rows, period, parents, params.get("member"))
    evidence = workbench.income_evidence(metrics, rows)
    work, work_ids = workbench.work_summary(rows, evidence, book.profile)
    expenses = [r for r in rows if expense_amount(r) is not None]
    refunds = [r for r in rows if workbench.is_report_refund(r)]
    members = {}
    for tx in expenses:
        member = tx.get("x_member") or "未标注"
        members[member] = members.get(member, 0) + expense_amount(tx)
    basis = params.get("basis") or params.get("type") or "expense"
    totals = metrics["totals"]
    if basis == "income":
        related = [r for r in rows if r["id"] in evidence]
    elif basis == "refund":
        related = refunds
    elif basis == "transfer":
        related = [r for r in rows if workbench.is_transfer(r)]
    elif basis == "net_expense":
        related = expenses + refunds
    elif basis == "work":
        related = [r for r in rows if r["id"] in work_ids]
    else:
        related = expenses
    net_spending = money_sum([totals["expense"], -decimal_amount(totals["refund"])])
    amount = {**totals, "work": work["net"], "net_expense": net_spending}.get(basis, 0)
    count = len(related)
    result = {k: metrics[k] for k in ("totals", "by_category", "by_income_member", "excluded_count",
                                      "income_basis", "raw_totals") if k in metrics}
    result.update(basis=basis, amount=amount, count=count, matched_count=len(rows),
                  average=decimal_amount(decimal_amount(amount) / count) if count else None,
                  by_member=members, net_spending=net_spending, work=work,
                  by_income_category=workbench.income_categories(rows, metrics, evidence),
                  budgets=budget_progress(book, rows, period),
                  coverage={"complete": False, "basis": "仅按已记录流水计算，未核实账单是否完整"},
                  transactions=_transactions(book, params, related, parents, default=5,
                                             compact=not _flag(params, "details")))
    for key in ("compare", "yoy"):
        if _flag(params, key):
            result["comparison" if key == "compare" else key] = _compare(
                book, params, period, parents, rows, metrics, yoy=key == "yoy")
    if _flag(params, "deep"):
        result["recurring"] = analysis.detect_recurring(book["transactions"])[:10]
        result["month_trend"] = analysis.month_trend(book["transactions"])
    return result


def _todos(book, params, period):
    from .continuations import pending_entries

    rows = analysis.filter_transactions(book["transactions"], start=period["start"], end=period["end"])
    issues = workbench.review_issues(book, book["transactions"], "all")
    pending = pending_entries(book)

    def in_period(when):
        day = (when or "")[:10]
        return ((not period["start"] or day >= period["start"])
                and (not period["end"] or day and day <= period["end"]))

    items = [{"kind": "pending_entry", "operation_id": entry["operation_id"],
              **{k: line[k] for k in ("line", "note", "occurred_at", "category") if k in line}}
             for entry in pending for line in entry["pending"] if in_period(line.get("occurred_at"))]
    items.extend({"kind": "review", **issue} for issue in issues if in_period(issue.get("occurred_at")))
    advances = checkup._outstanding(rows)
    covered = {item.get("transaction_id") for item in book.get("review_queue", [])
               if item.get("code") == "stale_advance"}
    items.extend({"kind": "advance_open", **item} for item in advances if item["id"] not in covered)
    return _page(items, params, 10)


def _ids(params, name):
    values = params.get(name, [])
    values = [values] if isinstance(values, str) else values
    if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) or not v for v in values):
        raise ValueError(f"Invalid {name}")
    return values


def _shorten(data, fields, limit):
    for key in fields:
        if key in data and len(data[key]) > limit:
            data[key + "_count"] = len(data[key])
            data[key] = data[key][:limit]


def _analysis(action, book, params, period):
    details = _flag(params, "details")
    limit = _positive(params.get("limit", 3 if action == "checkup" else 10), "limit", 100)
    scope = {"start": period["start"], "end": period["end"]}
    if action == "group":
        result = checkup.group(book, **scope, tag=params.get("tag"), member=params.get("member"),
                               merchant=params.get("merchant"), query=params.get("query") or params.get("keyword"),
                               include=_ids(params, "include"), exclude=_ids(params, "exclude"))
        if not details:
            _shorten(result, ("suggestions", "confirmed", "candidates", "open_advances"), limit)
        result["period"] = period
        return result
    scan = "deep" if _flag(params, "deep") else "basic"
    if action == "checkup":
        result = checkup.checkup(book, **scope, account=params.get("account"), source=params.get("source"),
                                 code=params.get("code"), limit=limit, details=details, scan=scan)
        result["period"] = period
        result["scope"] = "仅列待核实的疑点，未确认的差额不计入收支。"
        if result.get("analysis_skipped"):
            return result
        coverage = result["coverage"]
        if not any(s["declared_period"] for s in coverage["statements"]):
            coverage["scope"] += "缺少覆盖本期的账单区间，无法确认是否漏记。"
        selected = set(coverage["accounts"])
        if params.get("account"):
            selected.add(params["account"])
        if any(not a.get("opening_confirmed") and selected.intersection((a["id"], a["name"]))
               for a in book["accounts"]):
            coverage["scope"] += "部分期初余额未确认，账面余额仅供核对。"
        if not details:
            result.pop("current_accounts")
            _shorten(result, ("open_advances",), limit)
            _shorten(result["coverage"], ("statements",), limit)
        return result
    if not period["month"]:
        raise ValueError("month_check requires a single month")
    result = checkup.month_check(book, month=period["month"], exclude=_ids(params, "exclude"),
                                 details=details, scan=scan)
    if not details:
        _shorten(result, ("review", "open_advances", "refunds", "income_evidence", "subscription_checks",
                          "excluded_from_totals_ids"), limit)
        comparison = result["comparison"]
        for coverage in (result["coverage"], comparison["coverage"], comparison["previous_coverage"]):
            _shorten(coverage, ("statements",), limit)
        explanation = comparison["explanation"] or {}
        _shorten(explanation, ("flagged_ids",), limit)
        for group in (comparison["by_category"], comparison["by_kind"], explanation.get("drivers", []),
                      result["subscription_checks"]):
            for item in group:
                _shorten(item, ("flagged_ids",), limit)
                for when in ("current", "previous"):
                    _shorten(item[when], ("ids",), limit)
    return result


def execute_read(action, params, *, ledger, profile):
    """Return a JSON-compatible business result. Invalid input raises ValueError."""
    if not isinstance(action, str) or not isinstance(params, dict) or not isinstance(profile, dict):
        raise ValueError("Expected parameter and profile objects")
    action = action.replace("-", "_")
    if action not in {"transactions", "accounts", "work_funds", "summary", "overview", "todos", "checkup", "group", "month_check"}:
        raise ValueError("Unsupported read action")
    params = {k: v.strip() if isinstance(v, str) else v for k, v in params.items() if v is not None}
    if "id" in params and not params["id"]:
        raise ValueError("Empty ID")
    for key, value in params.items():
        if key not in {"include", "exclude", "limit", "page", "page_size", "min_amount", "max_amount",
                       "compare", "yoy", "details", "deep"} and not isinstance(value, str):
            raise ValueError(f"Invalid {key}")
    # The projected profile is authoritative even for a plain dict. Do not
    # attach it to the caller's ledger or copy the historical document.
    book = Ledger(ledger)
    book.profile = profile
    if "merchant_aliases" in profile:
        book["preferences"] = {**book.get("preferences", {}), "merchant_aliases": profile["merchant_aliases"]}
    header = {"revision": book["revision"], "currency": book["currency"], "read_only": True}
    try:
        if action in {"accounts", "work_funds"}:
            period = _period(params)
            if "as_of" in params:
                as_of = workbench.day_filter(params["as_of"])
                if not as_of or (period["start"] and as_of < period["start"]):
                    raise ValueError("Invalid as_of date")
                period["end"] = min(as_of, period["end"] or as_of)
            if action == "accounts":
                return json_numbers({**header, **_accounts(book, params, period)})
            return {**header, **work_funds.project(book, start=period["start"], as_of=period["end"])}
        monthly = action in {"overview", "month_check"} or _flag(params, "compare") or _flag(params, "yoy")
        default = "this-month" if monthly and not params.get("day") else "all"
        period = _period(params, default)
        if params.get("day"):
            day = workbench.day_filter(params["day"])
            if (period["start"] and day < period["start"]) or (period["end"] and day > period["end"]):
                raise ValueError("Day outside requested period")
            period = analysis.resolve_period(start=day, end=day)
        if action in {"checkup", "group", "month_check"}:
            return json_numbers(_analysis(action, book, params, period))
        check_currencies(book["transactions"], book["currency"])
        if action == "todos":
            result = _todos(book, params, period)
        else:
            parents = category_parent_map(book)
            if action != "transactions" and "query" in params and "keyword" not in params:
                # A summary query uses the same text fields (including tags and
                # method) as the historical analysis command.
                params["keyword"] = params.pop("query")
            rows = _select(book, params, period, parents)
            if action == "transactions":
                result = _transactions(book, params, rows, parents)
            else:
                result = _summary(book, params, period, rows, parents)
                if action == "overview":
                    accounts = _accounts(book, {})
                    # Existing account totals are current. Work funds follow the overview period.
                    funds = work_funds.project(book, start=period["start"], as_of=period["end"])
                    result.update(accounts=accounts["accounts"], account_totals=accounts["totals"],
                                  work_funds=funds,
                                  unknown_openings=accounts["unknown_openings"], todos=_todos(book, {}, period))
        return json_numbers({**header, "period": period, **result})
    except (SystemExit, OverflowError) as exc:
        # The shared CLI period validators must never terminate an HTTP worker.
        raise ValueError(str(exc)) from exc
