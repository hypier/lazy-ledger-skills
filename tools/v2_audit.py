"""Independent statements of expected cash, attribution and settlement from frozen v2.

This module has no dependency on the converter or the new runtime. Compare all
underlying keys as well as totals, so offsetting errors cannot pass.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import NamedTuple

from tools.v2_source import cents, decode, require


class Part(NamedTuple):
    kind: str
    amount: int
    member: str | None = None
    parent: tuple | None = None
    recognized: str | None = None


def equal(actual, expected, check):
    require(actual == expected, check, "control_mismatch")


def legacy_parts(s, metrics, basis):
    entries = {}
    for row, entry in basis.income_entries(s.rows.values(), s.profile):
        if "split_id" not in entry:
            entries[row["id"]] = entry
    result = {}
    for key, row in s.rows.items():
        if key in s.losses:
            continue
        n = cents(row["amount"])
        if row.get("advance") == "settled" or key in s.repaid:
            result[key, "closed"] = Part("neutral", n)
        elif row.get("advance") == "written_off":
            item = s.rows.get(row.get("writeoff_transaction_id"), row)
            loss = cents(item["amount"])
            result[key, "main"] = Part("expense", loss, s.member(item.get("x_member")),
                                       recognized=s.times[item["id"]][0])
            if n > loss:
                result[key, "closed"] = Part("neutral", n - loss)
        elif row.get("splits"):
            for item in row["splits"]:
                result[key, item["id"]] = Part("custody" if item["kind"] == "custody" else "earned",
                    cents(item["amount"]), s.member(item.get("member_id"), work=True))
        elif row["type"] == "refund" and not row.get("related_transaction_id") and "snapshot" in s.receipt:
            if row.get("excluded_from_totals"):
                result[key, "main"] = Part("neutral", n)
            else:
                result[key, "main"] = Part("refund", n, s.member(row.get("x_member")))
        elif row["type"] == "refund":
            original = row["related_transaction_id"]
            refunds = s.fact(key).get("refund") or [dict(part="main", amount=row["amount"],
                                                        member_id=row.get("x_member"))]
            for item in refunds:
                part = item["part"]
                kind = "pay_refund" if part.startswith("pay/") else "earned" if key in entries else "refund"
                result[key, "refund/" + part] = Part(kind, cents(item["amount"]),
                    s.member(item.get("member_id"), work=kind == "earned"), (original, part))
        else:
            for index, link in enumerate(row.get("custody_settlements", [])):
                kind = "return" if row["type"] == "transfer" or s.fact(key).get("return") else "pay"
                result[key, f"{kind}/{index}"] = Part(kind, cents(link["amount"]),
                    parent=(link["incoming_id"], link["split_id"]))
            if key in entries:
                entry = entries[key]
                delta = entry["contribution"]
                kind = "deduct" if delta < 0 else "earned" if entry["rule_id"] else "income"
                raw = entry["member"] if entry["rule_id"] else row.get("x_member")
                result[key, "main"] = Part(kind, cents(abs(delta)), s.member(raw, work=bool(s.work[key])))
            elif metrics.expense_amount(row) is not None:
                result[key, "main"] = Part("expense", cents(metrics.expense_amount(row)), s.member(row.get("x_member")))
            elif metrics.remaining_payment(row):
                result[key, "main"] = Part("neutral", cents(metrics.remaining_payment(row)))
    return result


def months(days):
    if days:
        current = date.fromisoformat(min(days)[:7] + "-01")
        last = date.fromisoformat(max(days))
        while current <= last:
            following = (current + timedelta(days=32)).replace(day=1)
            yield current.isoformat(), (following - timedelta(days=1)).isoformat()
            current = following


def activity(cash, parts, start, end):
    totals = Counter(income=0, expense=0, refund=0)
    members = defaultdict(Counter)
    ids = defaultdict(set)
    earnings = Counter()
    for (key, _), part in parts.items():
        kind, n, member, _, recognized = part
        tx = cash[key]
        if not start <= (recognized or tx["day"]) <= end:
            continue
        if kind not in ("income", "expense", "refund", "deduct", "earned"):
            continue
        if kind in ("deduct", "earned", "income"):
            n *= -1 if kind == "deduct" else 1
            kind = "income"
            if tx["work_source"]:
                earnings[tx["work_source"], member or "unassigned"] += n
        tag = member or ("unassigned" if kind == "income" and tx["work_source"] else "untagged")
        totals[kind] += n
        members[tag][kind] += n
        ids[kind].add(key)
        ids[tag, kind].add(key)
    for group in (totals, *members.values()):
        group["net"] = group["income"] + group["refund"] - group["expense"]
    return dict(totals=dict(totals), members={k: dict(v) for k, v in members.items()},
                count=len(set().union(*ids.values())), counts={k: len(v) for k, v in ids.items()},
                work=dict(earnings))


def custody(cash, parts, end):
    groups = defaultdict(dict)
    for token, p in parts.items():
        if cash[token[0]]["day"] > end or p.kind not in ("pay", "return", "pay_refund", "custody"):
            continue
        if p.kind == "custody":
            root = token
        elif p.kind == "pay_refund":
            root = parts[p.parent].parent
        else:
            root = p.parent
        tx = cash[root[0]]
        source = tx["work_source"]
        account = tx["to_account_id"] or tx["account_id"]
        for group in ((), (source,), (source, account), (source, account, root[0]), (source, account, *root)):
            groups[group][token] = p
    report = {}
    for group, data in groups.items():
        ids = defaultdict(set)
        held, used, refunded, gross = Counter(), Counter(), Counter(), Counter()
        for token, p in data.items():
            gross[p.kind] += p.amount
            ids[p.kind].add(token[0])
            if p.kind == "custody":
                held[token] = p.amount
            elif p.kind == "pay_refund":
                refunded[p.parent] += p.amount
                used[parts[p.parent].parent] -= p.amount
            else:
                used[p.parent] += p.amount
        require(used.keys() <= held.keys() and all(0 <= used[k] <= v for k, v in held.items())
                and all(0 <= value <= data[key].amount for key, value in refunded.items()), "settlement")
        positive = {k[0] for k, p in data.items() if p.kind in ("pay", "return") and p.amount > refunded[k]}
        report[group] = dict(gross=dict(gross), counts={k: len(v) for k, v in ids.items()},
            settled=sum(used.values()), pending=sum(held.values()) - sum(used.values()), parts=len(held),
            links=len(data) - len(held), settled_count=len(positive),
            open_count=len({k[0] for k, v in held.items() if used[k] < v}))
    return report


def closing(accounts, cash, parts, observations, end):
    balances = {k: dict(opening=a["opening_cents"], income=0, expense=0) for k, a in accounts.items()}
    unknown = 0
    for tx in cash.values():
        if tx["day"] > end:
            continue
        a = tx["account_id"]
        if not a:
            unknown += 1
            continue
        direction = "income" if tx["kind"] in ("income", "refund") else "expense"
        balances[a][direction] += tx["cents"]
        if tx["to_account_id"]:
            balances[tx["to_account_id"]]["income"] += tx["cents"]
    household = 0
    groups = Counter()
    for key, b in balances.items():
        b["balance"] = b["opening"] + b["income"] - b["expense"]
        if accounts[key]["role"] == "household":
            household += b["balance"]
        if accounts[key]["recon_group"]:
            groups[accounts[key]["recon_group"]] += b["balance"]
    selected = {}
    for scope, when, n in observations:
        if when <= end and (scope not in selected or selected[scope][0] <= when):
            ids = decode(scope)[1]
            at = sum(accounts[a]["opening_cents"] for a in ids)
            for tx in cash.values():
                if tx["day"] <= when:
                    if tx["account_id"] in ids:
                        at += tx["cents"] if tx["kind"] in ("income", "refund") else -tx["cents"]
                    if tx["to_account_id"] in ids:
                        at += tx["cents"]
            selected[scope] = (when, n, at - n)
    funds = custody(cash, parts, end)
    return dict(accounts=balances, unknown=unknown, groups=dict(groups), observations=selected,
                custody=funds, owned=household - funds.get((), {}).get("pending", 0))


def spent(cash, parts, budgets, parents, month):
    limits = {k: n for (m, k), n in budgets.items() if not m}
    limits.update({k: n for (m, k), n in budgets.items() if m == month})
    usage = Counter()
    for (key, _), p in parts.items():
        if p.kind == "expense" and (p.recognized or cash[key]["day"])[:7] == month:
            cat = cash[key]["category"] or "其他"
            for k in {"", cat, parents.get(cat)}:
                usage[k] += p.amount
    return {k: (n, usage[k]) for k, n in limits.items()}


def statements(accounts, cash, parts, observations, budgets, parents):
    days = [t["day"] for t in cash.values()] + [d for _, d, _ in observations]
    days.extend(p.recognized for p in parts.values() if p.recognized)
    days.extend(m + "-01" for m, _ in budgets if m)
    result = {}
    periods = list(months(days))
    for i, (start, end) in enumerate(periods):
        result["month", start] = activity(cash, parts, start, end)
        result["end", end] = closing(accounts, cash, parts, observations, end)
        result["budget", start] = spent(cash, parts, budgets, parents, start[:7])
        if i:
            result["span", periods[i - 1][0]] = activity(cash, parts, periods[i - 1][0], end)
    result["all"] = activity(cash, parts, "", "9999-12-31")
    result["final"] = closing(accounts, cash, parts, observations, "9999-12-31")
    return result, periods


def money(n):
    # Frozen metrics return two-decimal JSON numbers.
    return cents(str(n), signed=True)


def native_baseline(book, profile, old):
    """Recompute the original closing positions before applying ANY confirmation.

    No Source object, mapped member/account IDs or candidate rows are inputs.
    Keep original measures separate from the projection after approved changes.
    """
    metrics, basis, funds = old[:3]
    from ledger_core.storage.repository import Ledger
    from ledger_core.services.evidence import latest_observations

    original = Ledger(book)
    original.profile = profile
    rows = original["transactions"]
    balances = metrics.account_balances(original)
    last = max((metrics.tx_day(r) for r in rows), default=None)
    monthly = defaultdict(list)
    for row in rows:
        monthly[metrics.tx_day(row)[:7]].append(row)
    for budget in book["budgets"]:
        if budget.get("month"):
            monthly.setdefault(budget["month"], [])
    months = {}
    for month, group in monthly.items():
        summary = basis.apply(metrics.summarize(group), group, profile)
        equal(summary["invalid_count"], 0, "original_rows")
        budgets = metrics.budget_progress(original, group, {"month": month})
        months[month] = dict(count=len(group), totals={k: money(v) for k, v in summary["totals"].items()},
                             income_members={k: money(v) for k, v in summary["by_income_member"].items()},
                             budgets=[[b["category"], money(b["limit"]), money(b["spent"])] for b in budgets])
    work = funds.project(original, as_of=last, accounts=balances)
    seen = latest_observations(original, include_unavailable=True)
    return dict(rows=len(rows), months=months,
                account_labels={a["id"]: {k: a[k] for k in ("owner_id", "owner", "x_member") if k in a}
                                for a in book["accounts"]},
                accounts={a["id"]: money(a["balance"]) for a in balances},
                pending=money(work["pending"]), available=money(work["available"]),
                custody=[[p["incoming_id"], p["split_id"], money(p["settled"]), money(p["pending"])]
                         for p in work["custody"]],
                observed={k: [v["date"], money(v["amount"]), v["scope_confirmed"]] for k, v in seen.items()})


def frozen_checks(s, old, reports, periods):
    """Run v2 as of each cutoff. Netted settlement links emulate confirmed later returns only at cutoff."""
    metrics, basis, funds, *_ = old
    book = dict(s.book, accounts=[dict(a, archived=False, role=s.role(a["id"])) for a in s.accounts.values()],
                transactions=[dict(r, occurred_at=s.times[k][0]) for k, r in s.rows.items()])
    raw = {}
    for start, end in periods:
        through = [r for r in book["transactions"] if r["occurred_at"] <= end]
        monthly = [r for r in through if r["occurred_at"] >= start]
        summary = basis.apply(metrics.summarize(monthly), monthly, s.profile)
        raw[start] = summary.get("raw_totals", summary["totals"])
        totals = {k: money(summary["totals"][k]) for k in ("expense", "income", "refund", "net")}
        for r in monthly:
            if r["type"] == "refund" and not r.get("excluded_from_totals"):
                pay = sum(cents(p["amount"]) for p in s.fact(r["id"]).get("refund", [])
                          if p["part"].startswith("pay/"))
                totals["refund"] -= pay
                totals["net"] -= pay
        equal(reports["month", start]["totals"], totals, "frozen_totals")
        budget = metrics.budget_progress(book, monthly, dict(month=start[:7]))
        equal(reports["budget", start], {("" if b["category"] == "本月总额" else b["category"]):
              (money(b["limit"]), money(b["spent"])) for b in budget}, "frozen_budget")
        cutoff = reports["end", end]
        balances = metrics.account_balances(dict(book, transactions=through))
        equal(cutoff["accounts"], {a["id"]: dict(opening=money(a["opening_balance"]), balance=money(a["balance"]),
              income=money(a["inflow"]), expense=money(a["outflow"])) for a in balances}, "frozen_accounts")
        restored = Counter()
        for r in through:
            for p in s.fact(r["id"]).get("refund", []):
                if p["part"].startswith("pay/"):
                    restored[r["related_transaction_id"], int(p["part"][4:])] += cents(p["amount"])
        netted = []
        for r in through:
            row = dict(r)
            if r.get("splits") and r["type"] == "income":
                row["to_account_id"] = row["account_id"]
            if r.get("custody_settlements"):
                row["custody_settlements"] = [
                    dict(link, amount=Decimal(cents(link["amount"]) - restored[r["id"], i]).scaleb(-2))
                    for i, link in enumerate(r["custody_settlements"])]
            netted.append(row)
        projection = funds.project(dict(book, transactions=netted), as_of=end, accounts=balances)
        equal(cutoff["owned"], money(projection["available"]), "frozen_owned")
        equal(cutoff["custody"].get((), {}).get("pending", 0), money(projection["pending"]), "frozen_pending")
        for item in projection["custody"]:
            key = item["incoming_id"]
            group = (s.work[key], s.rows[key].get("to_account_id") or s.rows[key]["account_id"], key, item["split_id"])
            equal(cutoff["custody"][group]["settled"], money(item["settled"]), "frozen_settled")
    return raw


def before_after(s, old, reports, periods):
    """Keep original month buckets and gross reporting evidence in the private init receipt."""
    metrics, basis = old[:2]
    original = defaultdict(list)
    for row in s.book["transactions"]:
        original[row["occurred_at"][:7]].append(row)
    result = {}
    for month in sorted(set(original) | {start[:7] for start, _ in periods}):
        rows = original[month]
        summary = basis.apply(metrics.summarize(rows), rows, s.profile)
        before = summary["totals"]
        raw = summary.get("raw_totals", before)
        after = reports.get(("month", month + "-01"), {}).get("totals", {})
        keys = ("income", "expense", "refund", "net")
        result[month] = dict(raw={k: money(raw[k]) for k in keys},
                             before={k: money(before[k]) for k in keys},
                             after={k: after.get(k, 0) for k in keys})
    return result


def expected(s, old):
    parts = legacy_parts(s, *old[:2])
    ordinary = {key for (key, _), p in parts.items() if p.kind in ("income", "expense", "refund")}
    accounts = {}
    for key, a in s.accounts.items():
        fact = s.facts["accounts"][key]
        accounts[key] = dict(id=key, name=a["name"], type=a["type"], role=fact["role"],
            owner_id=fact["owner_id"], recon_group=fact.get("recon_group"),
            opening_cents=money(a.get("opening_balance", 0)),
            opening_confirmed=int(a.get("opening_confirmed", False)), archived=int(a.get("archived", False)))
    cash = {}
    for key, r in s.rows.items():
        if key in s.losses:
            continue
        day, time, precision = s.times[key]
        category = s.rows.get(r.get("writeoff_transaction_id"), r).get("category")
        cash[key] = dict(id=key, day=day, at_us=time, precision=precision, day_order=s.fact(key).get("day_order"),
            cents=cents(r["amount"]), kind=r["type"], account_id=r.get("account_id"),
            to_account_id=r.get("to_account_id"), original_id=r.get("related_transaction_id")
            if r["type"] == "refund" else None, work_source=s.work[key], source=r["source"],
            channel=r.get("payment_channel") or r.get("method"), category=category, merchant=r.get("merchant"),
            note=r.get("note"), excluded_from_totals=int(key not in ordinary))
    budgets = {(b.get("month") or "", b.get("category") or ""): cents(b["amount"]) for b in s.book["budgets"]}
    observations = s.observations()
    reports, periods = statements(accounts, cash, parts, observations, budgets, s.parents)
    raw = frozen_checks(s, old, reports, periods)
    return dict(accounts=accounts, cash=cash, parts=parts, observations=observations, budgets=budgets,
                statements=reports, periods=periods, raw_totals=raw, rules=s.merchant_rules(), meta=s.settings(),
                refs=s.owners, receipt=dict(s.receipt, basis=before_after(s, old, reports, periods)),
                book_id=s.pkg["book_id"], currency=s.book["currency"],
                tz=s.pkg["tz"])


def indexed(rows, key):
    result = {key(row): row for row in rows}
    equal(len(rows), len(result), "duplicate")
    return result


def compare(want, tables, receipt):
    counts = {k: len(v) for k, v in tables.items()}
    equal(receipt["counts"], counts, "counts")
    for k, v in want["receipt"].items():
        equal(receipt[k], v, "receipt_" + k)
    meta, = tables["meta"]
    equal((meta["singleton"], meta["schema_version"]), (1, 1), "schema")
    for k in ("book_id", "currency", "tz"):
        equal(meta[k], want[k], k)
    settings = decode(meta["settings"])
    equal((meta["default_account_id"], settings), want["meta"], "settings")
    accounts = indexed(tables["accounts"], lambda a: a["id"])
    cash = indexed(tables["transactions"], lambda t: t["id"])
    refs = indexed(tables["source_refs"], lambda r: (r["namespace"], r["ref"]))
    equal({k: v["tx_id"] for k, v in refs.items()}, want["refs"], "refs")
    rules = indexed(tables["merchant_rules"], lambda r: r["match_key"])
    for r in rules.values():
        r = dict(r)
        key = r.pop("match_key")
        rules[key] = dict(r, aliases=decode(r["aliases"]))
    equal(rules, want["rules"], "merchant_rules")
    limits = indexed(tables["budgets"], lambda b: (b["month"], b["category"]))
    budgets = {k: v["cents"] for k, v in limits.items()}
    equal(budgets, want["budgets"], "budgets")
    observations = []
    for i, row in enumerate(sorted(tables["balance_observations"], key=lambda r: r["seq"])):
        equal((row["revision"], row["seq"]), (1, i), "observation_order")
        observations.append((row["scope_key"], row["observed_on"], row["cents"]))
    equal(observations, want["observations"], "observations")
    raw = indexed(tables["allocations"], lambda p: (p["tx_id"], p["part"]))
    parts = {key: Part(p["kind"], p["cents"], p["member_id"], (p["parent_tx"], p["parent_part"])
                       if p["parent_tx"] is not None else None, p["recognized_on"]) for key, p in raw.items()}
    equal(accounts, want["accounts"], "accounts")
    equal(cash, want["cash"], "transactions")
    equal(parts, want["parts"], "allocations")
    report, periods = statements(accounts, cash, parts, observations, budgets, settings["categories"])
    equal(report, want["statements"], "statements")
    return dict(months=len(periods), rows=len(cash), parts=len(parts), controls=len(receipt["imports"]))
