"""Standard reads on an injected SQLite connection. All money is integer cents.

query(conn, filters) returns {revision, data}. Lists are data.rows with total
before offset/limit. Dates are book days in [start, end). With no limit the
whole result is returned. Use account_id or account_ids (list or JSON array).
An empty list selects no accounts. A transfer matching both ends counts once.

* transactions: original rows with allocations and refs, dated by cash movement.
  With basis, select by contributing parts and return report_cents and report_days.
* summary: totals (income, expense, refund, net), counts by contribution,
  count of contributing transactions, members, member_counts and gross budgets
  by month/category. members: the same totals and counts plus member rows.
* budget: effective month/category rows with limit, spent and remaining. The
  empty category denotes the monthly total. Refunds never reduce spending.
* accounts: account rows including opening_cents, cumulative inflow, outflow,
  balance, period_inflow/outflow and latest single-account observation. totals
  exclude work accounts. unknown_count counts missing cash accounts.
* reconcile: one row per observed scope, with latest and in-period history.
  Each observation has the book balance on its own date and difference.
* work_funds: period income, by_income_member, cumulative totals, by_source
  (one subtotal per work_source and receiving account_id) and custody rows
  with links. account_id selects the receiving household account. Member
  and category refine earnings only, never the custody chain.

The stock views use all movements before end. In accounts/reconcile member_id
selects the owner. In flow views it selects allocations, never ownership.
"""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import date, timedelta
import json
import re
import sqlite3
import sys
from time import monotonic

from . import db, funds
from .errors import sqlite_failure


_VIEWS = {"transactions", "summary", "accounts", "members", "work_funds", "budget", "reconcile"}
_KEYS = {"view", "start", "end", "account_id", "account_ids", "member_id", "category", "exact_category",
         "basis", "limit", "offset"}
_BASIS = {
    "income": {"income": 1}, "expense": {"expense": 1}, "refund": {"refund": 1},
    "net": {"income": 1, "expense": -1, "refund": 1},
    "net_expense": {"expense": 1, "refund": -1},
}


def _filters(filters):
    if not isinstance(filters, dict) or filters.keys() - _KEYS:
        raise ValueError("invalid_request", {})
    f = dict(filters)
    if not isinstance(f.get("view"), str) or f["view"] not in _VIEWS:
        raise ValueError("invalid_request", {})
    for key in ("start", "end"):
        if key in f:
            funds.check_day(f[key])
    if "start" in f and "end" in f and f["start"] >= f["end"]:
        raise ValueError("invalid_time", {})
    for key in ("account_id", "member_id", "category", "exact_category", "basis"):
        if key in f and (not isinstance(f[key], str) or not f[key].strip()):
            raise ValueError("invalid_request", {})
    if "account_ids" in f:
        ids = f["account_ids"]
        if isinstance(ids, str):
            try:
                ids = json.loads(ids)
            except (ValueError, RecursionError):
                raise ValueError("invalid_request", {}) from None
        if ("account_id" in f or not isinstance(ids, list)
                or any(not isinstance(key, str) or not key.strip() for key in ids)):
            raise ValueError("invalid_request", {})
        f["account_ids"] = ids
    elif "account_id" in f:
        f["account_ids"] = [f.pop("account_id")]
    if "basis" in f and (f["view"] != "transactions" or f["basis"] not in _BASIS):
        raise ValueError("invalid_request", {})
    if "exact_category" in f and ("basis" not in f or "category" in f):
        raise ValueError("invalid_request", {})
    if f["view"] in ("accounts", "reconcile") and "category" in f:
        raise ValueError("invalid_request", {})
    for key in ("limit", "offset"):
        if key in f:
            value = f[key]
            if isinstance(value, str) and re.fullmatch("[0-9]{1,19}", value):
                value = int(value)
            if type(value) is not int or not 0 <= value < 2**63:
                raise ValueError("invalid_request", {})
            f[key] = value
    return f


def _page(rows, f):
    start = f.get("offset", 0)
    return {"total": len(rows), "rows": rows[start:start + f.get("limit", len(rows))]}


def _where(f, parents, *, allocations=False):
    terms, values = [], []
    if "start" in f and not allocations:
        terms.append("t.day>=?")
        values.append(f["start"])
    if "end" in f:
        terms.append("t.day<?")
        values.append(f["end"])
        if allocations:
            terms.append("(a.recognized_on IS NULL OR a.recognized_on<?)")
            values.append(f["end"])
    if "account_ids" in f:
        ids = json.dumps(f["account_ids"])
        if f["view"] == "work_funds":
            terms.append("COALESCE(t.to_account_id,t.account_id) IN (SELECT value FROM json_each(?))")
            values.append(ids)
        else:
            terms.append("""(t.account_id IN (SELECT value FROM json_each(?))
                         OR t.to_account_id IN (SELECT value FROM json_each(?)))""")
            values.extend([ids, ids])
    if "category" in f:
        category = f["category"]
        matches = [category] + [k for k in parents if category in funds.category_path(k, parents)[1:]]
        terms.append("t.category IN (SELECT value FROM json_each(?))")
        values.append(json.dumps(matches))
    if "member_id" in f and not allocations:
        terms.append("""EXISTS (SELECT 1 FROM allocations AS a WHERE a.tx_id=t.id
                     AND a.kind IN ('income','earned','deduct','expense','refund')
                     AND COALESCE(a.member_id, CASE WHEN a.kind IN ('earned','deduct')
                         OR (a.kind='income' AND t.work_source IS NOT NULL)
                         THEN 'unassigned' ELSE 'untagged' END)=?)""")
        values.append(f["member_id"])
    return " AND ".join(terms) or "1", values


def _transactions(conn, f, parents):
    if "basis" in f:
        # Page matched originals only after collecting all their contributions.
        # Return the complete cash row and its parts so opening the editor is safe.
        matches = _report_matches(conn, f, parents)
        ordered = sorted(matches, key=lambda k: (matches[k]["report_days"][-1], k), reverse=True)
        page = _page(ordered, f)
        total = page["total"]
        cursor = conn.execute("SELECT * FROM transactions WHERE id IN (SELECT value FROM json_each(?))",
                              (json.dumps(page["rows"]),))
        originals = {r["id"]: r for r in cursor}
        rows = {key: dict(originals[key], **matches[key], allocations=[], refs=[]) for key in page["rows"]}
    else:
        where, values = _where(f, parents)
        total = conn.execute("SELECT count(*) FROM transactions t WHERE " + where, values).fetchone()[0]
        cursor = conn.execute(f"""SELECT t.* FROM transactions t WHERE {where}
                                 ORDER BY day DESC, at_us DESC, day_order DESC, id LIMIT ? OFFSET ?""",
                              [*values, f.get("limit", -1), f.get("offset", 0)])
        rows = {r["id"]: dict(r, allocations=[], refs=[]) for r in cursor}
    ids = (json.dumps(list(rows)),)
    for part in conn.execute("""SELECT * FROM allocations WHERE tx_id IN (SELECT value FROM json_each(?))
                                ORDER BY tx_id,part""", ids):
        rows[part["tx_id"]]["allocations"].append(dict(part))
    for ref in conn.execute("""SELECT * FROM source_refs WHERE tx_id IN (SELECT value FROM json_each(?))
                               ORDER BY tx_id,namespace,ref""", ids):
        rows[ref["tx_id"]]["refs"].append({"namespace": ref["namespace"], "ref": ref["ref"]})
    return {"total": total, "rows": list(rows.values())}


def _contributions(conn, f, parents):
    where, values = _where(f, parents, allocations=True)
    if f["view"] == "work_funds":
        where += " AND t.work_source IS NOT NULL AND a.kind IN ('income','earned','deduct')"
    elif f["view"] == "budget":
        where += " AND a.kind='expense'"
    else:
        where += " AND a.kind IN ('income','earned','deduct','expense','refund')"
    columns = "SELECT a.*,t.day,t.category,t.work_source"
    sql = f"{columns} FROM transactions t JOIN allocations a ON a.tx_id=t.id WHERE {where}"
    if "start" in f:
        # Bound the normal cash range on both sides. Only expense recognition
        # may move forward from an earlier cash day. Filter those parts before
        # looking up their transactions in the second (disjoint) branch.
        sql += " AND t.day>=?"
        base = [*values, f["start"]]
        if f["view"] != "work_funds":
            sql += f""" UNION ALL {columns} FROM allocations a CROSS JOIN transactions t ON t.id=a.tx_id
                        WHERE a.recognized_on>=? AND t.day<? AND {where}"""
            base.extend([f["start"], f["start"], *values])
        values = base
    return map(dict, conn.execute(sql, values))


def _report_matches(conn, f, parents):
    weights = _BASIS[f["basis"]]
    matches = {}
    for part in _contributions(conn, f, parents):
        kind, value = funds.contribution(part)
        if kind not in weights or ("member_id" in f and funds.member_bucket(part) != f["member_id"]):
            continue
        if "exact_category" in f and (part["category"] or "未分类") != f["exact_category"]:
            continue
        row = matches.setdefault(part["tx_id"], dict(report_days=set(), report_cents=0))
        row["report_days"].add(part["recognized_on"] or part["day"])
        row["report_cents"] += weights[kind] * value
    for row in matches.values():
        row["report_days"] = sorted(row["report_days"])
    return matches


def _summary(conn, f, parents):
    summary = funds.summarize(_contributions(conn, f, parents), parents, member_id=f.get("member_id"),
                              breakdown=f["view"] == "summary")
    summary["count"] = sum(summary["counts"].values())
    return summary


def _cutoff(f):
    if "end" not in f:
        return date.max.isoformat()
    end = date.fromisoformat(f["end"])
    return (end - timedelta(days=1)).isoformat() if end > date.min else ""


def _budget(conn, f, spending):
    limits = defaultdict(dict)
    for row in conn.execute("SELECT * FROM budgets"):
        limits[row["month"]][row["category"]] = row["cents"]
    if not limits or not _cutoff(f):
        return _page([], f)
    months = set(spending) | (set(limits) - {""})
    if "start" not in f or "end" not in f:
        bounds = conn.execute("""SELECT (SELECT MIN(day) FROM transactions),
                                        (SELECT MAX(day) FROM transactions)""").fetchone()
        months.update(value[:7] for value in bounds if value)
    first = f["start"][:7] if "start" in f else min(months, default=None)
    last = _cutoff(f)[:7] if "end" in f else max(months, default=first)
    if first and "end" not in f:
        last = max(first, last)
    rows = []
    if first or last:
        year, month = map(int, (first or last).split("-"))
        while (key := f"{year:04}-{month:02}") <= last:
            for category, limit in sorted({**limits[""], **limits.get(key, {})}.items()):
                if "category" in f and category != f["category"]:
                    continue
                spent = spending.get(key, {}).get(category, 0)
                rows.append(dict(month=key, category=category, limit=limit, spent=spent,
                                 remaining=limit - spent))
            if year == 9999 and month == 12:
                break
            year, month = year + month // 12, month % 12 + 1
    return _page(rows, f)


def _selected(account, f):
    return (("account_ids" not in f or account["id"] in f["account_ids"])
            and (f["view"] == "work_funds" or "member_id" not in f or f["member_id"] == account["owner_id"]))


def _observations(conn, view, selected, end):
    if view == "reconcile":
        yield from conn.execute("""SELECT * FROM balance_observations WHERE observed_on<=?
                                   ORDER BY observed_on,revision,seq,scope_key""", (end,))
    elif view == "accounts":
        # Exact PK seeks. Sort only the selected latest rows for the cash merge.
        latest = []
        for account in selected:
            scope = json.dumps(["account", [account]], ensure_ascii=False, separators=(",", ":"))
            row = conn.execute("""SELECT * FROM balance_observations
                                  WHERE scope_key=? AND observed_on<=?
                                  ORDER BY observed_on DESC,revision DESC,seq DESC LIMIT 1""",
                               (scope, end)).fetchone()
            if row:
                latest.append(row)
        yield from sorted(latest, key=lambda r: r["observed_on"])


def _cash(conn, f):
    """Merge ordered movements and observations once. Never project today's group backwards."""
    accounts = {r["id"]: dict(r, inflow=0, outflow=0, period_inflow=0, period_outflow=0,
                               balance=r["opening_cents"], confirmed=None)
                for r in conn.execute("SELECT * FROM accounts ORDER BY id")}
    selected = {k: v for k, v in accounts.items() if _selected(v, f)}
    start = f.get("start", "")
    end = _cutoff(f)
    moves = iter(conn.execute("""SELECT day,kind,account_id,to_account_id,cents
                                 FROM transactions WHERE day<=? ORDER BY day""", (end,)))
    current = next(moves, None)
    unknown = 0

    def advance(day):
        nonlocal current, unknown
        while current and current["day"] <= day:
            if current["account_id"] is None:
                unknown += 1
            for key, delta in funds.movements(dict(current)):
                account = accounts[key]
                field = "inflow" if delta > 0 else "outflow"
                account["balance"] += delta
                account[field] += abs(delta)
                if current["day"] >= start:
                    account["period_" + field] += abs(delta)
            current = next(moves, None)

    scopes = {}
    for row in _observations(conn, f["view"], selected, end):
        scope = row["scope_key"]
        kind, ids = json.loads(scope)
        if selected.keys().isdisjoint(ids):
            continue
        advance(row["observed_on"])
        balance = sum(accounts[k]["balance"] for k in ids)
        entry = dict(row, scope_key=[kind, ids], balance=balance, difference=row["cents"] - balance)
        if kind == "account":
            accounts[ids[0]]["confirmed"] = entry
        if f["view"] == "reconcile":
            group = scopes.setdefault(scope, {"scope_key": [kind, ids], "history": []})
            group["latest"] = entry
            if row["observed_on"] >= start:
                group["history"].append(entry)
    if f["view"] == "reconcile":
        return _page([scopes[k] for k in sorted(scopes)], f)
    advance(end)
    balances = [a["balance"] for a in selected.values() if a["role"] == "household"]
    totals = dict(assets=sum(v for v in balances if v > 0), liabilities=-sum(v for v in balances if v < 0),
                  net_assets=sum(balances))
    if f["view"] == "work_funds":
        return selected.keys(), totals["net_assets"]
    # The accounts page needs the remaining balance, not every historical link.
    amounts = Counter()
    for r in conn.execute("""SELECT a.kind,a.cents,
                                    CASE WHEN a.kind='custody' THEN COALESCE(t.to_account_id,t.account_id)
                                         ELSE t.account_id END AS holder
                             FROM allocations a JOIN transactions t ON t.id=a.tx_id
                             WHERE a.kind IN ('custody','pay','return','pay_refund') AND t.day<=?""", (end,)):
        if r["holder"] in selected:
            amounts[r["kind"]] += r["cents"]
    pending = funds.custody_open(amounts)
    totals.update(custody_open=pending, owned=totals["net_assets"] - pending)
    return dict(_page(list(selected.values()), f), totals=totals, unknown_count=unknown,
                unconfirmed_count=sum(not a["opening_confirmed"] for a in selected.values()))


def _custody(conn, end, accounts):
    """Follow refunds to the exact pay part before grouping by custody part."""
    rows = {}
    for r in conn.execute("""SELECT a.tx_id,a.part,a.cents,t.day,t.work_source,
                                    COALESCE(t.to_account_id,t.account_id) AS account_id
                             FROM allocations a JOIN transactions t ON t.id=a.tx_id
                             WHERE a.kind='custody' AND t.day<=? ORDER BY t.day,a.tx_id,a.part""", (end,)):
        if r["account_id"] in accounts:
            rows[r["tx_id"], r["part"]] = {**r, "pay": 0, "pay_refund": 0, "return": 0, "links": []}
    for r in conn.execute("""SELECT a.*,t.day,t.day_order,t.at_us,t.precision,
                                    COALESCE(p.parent_tx,a.parent_tx) AS root_tx,
                                    COALESCE(p.parent_part,a.parent_part) AS root_part
                             FROM allocations a JOIN transactions t ON t.id=a.tx_id
                             JOIN allocations p ON (p.tx_id,p.part)=(a.parent_tx,a.parent_part)
                             WHERE a.kind IN ('pay','return','pay_refund') AND t.day<=?
                             ORDER BY t.day,t.day_order,t.at_us,a.tx_id,a.part""", (end,)):
        root = r["root_tx"], r["root_part"]
        if root in rows:
            row = rows[root]
            row[r["kind"]] += r["cents"]
            row["links"].append(dict(r))
    for row in rows.values():
        row["settled"] = row["pay"] + row["return"] - row["pay_refund"]
        row["custody_open"] = row["cents"] - row["settled"]
    return list(rows.values())


def _work_totals(rows):
    """A combined payment counts once even if it consumed several receipts."""
    amounts = {k: sum(r[k] for r in rows) for k in ("pay", "return", "pay_refund", "settled", "custody_open")}
    ids = {k: set() for k in ("pay", "return", "pay_refund")}
    net = Counter()
    for row in rows:
        for link in row["links"]:
            ids[link["kind"]].add(link["tx_id"])
            if link["kind"] == "pay_refund":
                net[link["parent_tx"]] -= link["cents"]
            else:
                net[link["tx_id"]] += link["cents"]
    return {
        **amounts, "custody": sum(r["cents"] for r in rows),
        "custody_count": len({r["tx_id"] for r in rows}),
        "settled_count": sum(amount > 0 for amount in net.values()),
        "open_count": len({r["tx_id"] for r in rows if r["custody_open"]}),
        "part_count": len(rows), "link_count": sum(len(r["links"]) for r in rows),
        **{k + "_count": len(v) for k, v in ids.items()},
    }


def _read(conn, f):
    view = f["view"]
    if view in ("accounts", "reconcile"):
        return _cash(conn, f)
    settings = conn.execute("SELECT settings FROM meta WHERE singleton=1").fetchone()
    parents = funds.category_parents(settings[0] if settings else {})
    if view == "transactions":
        return _transactions(conn, f, parents)
    summary = _summary(conn, f, parents)
    if view == "summary":
        return summary
    if view == "members":
        rows = [dict(member_id=k, **v, counts=summary["member_counts"][k])
                for k, v in sorted(summary["members"].items())]
        return dict(_page(rows, f), totals=summary["totals"], counts=summary["counts"], count=summary["count"])
    if view == "budget":
        return _budget(conn, f, summary["budgets"])

    accounts, balance = _cash(conn, f)
    rows = _custody(conn, _cutoff(f), accounts)
    totals = _work_totals(rows)
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["work_source"], row["account_id"]].append(row)
    by_source = [dict(work_source=source, account_id=account, totals=_work_totals(group))
                 for (source, account), group in sorted(grouped.items())]
    return dict(_page(rows, f), totals=totals, by_source=by_source, household_balance=balance,
                owned=balance - totals["custody_open"], income=summary["totals"]["income"],
                by_income_member={k: v["income"] for k, v in summary["members"].items()})


@contextmanager
def _snapshot(conn):
    """Pin the reader (including a cold-to-WAL handoff) before installing callbacks."""
    own = not conn.in_transaction
    try:
        if own:
            conn.execute("BEGIN")
        yield
    except sqlite3.Error as error:
        raise ValueError(sqlite_failure(error), {}) from None
    finally:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")


def query(conn, filters):
    """Pin the revision and all result sets to the same read transaction."""
    f = _filters(filters)
    with _snapshot(conn):
        return {"revision": db.revision(conn), "data": _read(conn, f)}


SQL_MAX_ROWS = 10_000
SQL_MAX_BYTES = 5_000_000
SQL_TIMEOUT = 5.0


_TABLES = {"accounts", "transactions", "allocations", "meta", "budgets", "source_refs",
           "operations", "merchant_rules", "balance_observations"}
_FUNCTIONS = {
    "abs", "avg", "coalesce", "count", "date", "datetime", "dense_rank", "glob", "group_concat",
    "ifnull", "instr", "julianday", "json_array_length", "json_extract", "json_type", "json_valid",
    "lag", "lead", "length", "like", "lower", "ltrim", "max", "min", "nullif", "rank", "replace",
    "round", "row_number", "rtrim", "strftime", "substr", "sum", "time", "total", "trim", "upper",
}


def _idle_reader(action, name, value, database, source):
    """Python <3.11 cannot uninstall an authorizer. Permit normal internal reads
    between calls. Every caller-supplied statement still uses authorize below.
    """
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_TRANSACTION):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and value is None and name in ("query_only", "database_list", "function_list"):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextmanager
def _authorized(conn, sql):
    """Authorize a single SELECT on the dedicated mode=ro connection supplied by db.

    Python sqlite3 does not expose sqlite3_db_readonly. URI opening and access
    to the database directory are the kernel's responsibility. Independently
    require query_only, one file-backed main database and an authorizer.
    """
    denied = False

    def authorize(action, arg1, arg2, database, source):
        nonlocal denied
        # SQLite reports no database and an empty column for count(*).
        main = database == "main" or (database is None and arg2 == "")
        if (action == sqlite3.SQLITE_SELECT
                or (action == sqlite3.SQLITE_READ and main and arg1 in _TABLES)
                or (action == sqlite3.SQLITE_FUNCTION and arg2 in _FUNCTIONS)):
            return sqlite3.SQLITE_OK
        denied = True  # Function denials can surface as SQLITE_ERROR, not SQLITE_AUTH.
        return sqlite3.SQLITE_DENY

    if not isinstance(sql, str) or not re.match(r"\s*(select|with)\b", sql, re.I):
        raise ValueError("read_only", {})
    try:
        if conn.execute("PRAGMA query_only").fetchone()[0] != 1:
            raise ValueError("read_only", {})
        databases = conn.execute("PRAGMA database_list").fetchall()
        if len(databases) != 1 or databases[0][1] != "main" or not databases[0][2]:
            raise ValueError("read_only", {})
        # An application-defined function can replace an allowed built-in.
        if any(not r[1] and r[0].lower() in _FUNCTIONS for r in conn.execute("PRAGMA function_list")):
            raise ValueError("read_only", {})
        conn.set_authorizer(authorize)
        try:
            yield
        finally:
            conn.set_authorizer(None if sys.version_info >= (3, 11) else _idle_reader)
    except (sqlite3.Error, sqlite3.Warning, OverflowError, TypeError) as error:
        # An omitted function can fail at prepare time before SQLite calls
        # the authorizer. It is still outside the public function allowlist.
        unknown = str(error).lower().removeprefix("no such function: ")
        if (denied or isinstance(error, (sqlite3.ProgrammingError, sqlite3.Warning))
                or (str(error).startswith("no such function: ") and unknown not in _FUNCTIONS)):
            raise ValueError("read_only", {}) from None
        raise ValueError("invalid_request", {}) from None


@contextmanager
def _sql_rows(conn, sql, params=()):
    with closing(conn.execute(sql, params)) as cursor:
        names = [column[0] for column in cursor.description]
        if len(set(names)) != len(names):
            raise ValueError("invalid_request", {})
        yield (dict(zip(names, row)) for row in cursor)


def read_fixed_sql(conn, sql):
    """Internal, program-defined reads that require complete results (e.g. migration)."""
    with _snapshot(conn), _authorized(conn, sql), _sql_rows(conn, sql) as rows:
        return list(rows)


@contextmanager
def _sql_budget(conn):
    deadline = monotonic() + SQL_TIMEOUT
    timed_out = False

    def expired():
        nonlocal timed_out
        timed_out = monotonic() >= deadline
        return timed_out

    # Bound individual SQLite values before converting them to Python where
    # supported. Never raise a stricter host limit, even temporarily.
    previous = None
    if hasattr(conn, "setlimit"):
        previous = conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, min(previous, SQL_MAX_BYTES))
    try:
        conn.set_progress_handler(expired, 1000)
        yield expired
    except sqlite3.Error as error:
        if timed_out:
            raise ValueError("query_timeout", {}) from None
        if previous is not None and getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_TOOBIG:
            raise ValueError("query_byte_limit", {}) from None
        raise
    finally:
        conn.set_progress_handler(None, 0)
        if previous is not None:
            conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, previous)


def _json_size(value):
    try:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (ValueError, TypeError):
        raise ValueError("invalid_request", {}) from None


def read_sql(conn, sql, params=(), *, with_revision=False):
    """Return complete rows or reject the entire ad hoc query. Never truncate."""
    with _snapshot(conn), _authorized(conn, sql), _sql_budget(conn) as expired:
        rows = []
        result = {"revision": db.revision(conn), "data": rows} if with_revision else rows
        size = _json_size(result)  # Include brackets and the optional revision envelope.
        if size > SQL_MAX_BYTES:
            raise ValueError("query_byte_limit", {})
        with _sql_rows(conn, sql, params) as source:
            for row in source:
                if expired():
                    raise ValueError("query_timeout", {})
                if len(rows) >= SQL_MAX_ROWS:
                    raise ValueError("query_row_limit", {})
                size += _json_size(row) + (2 if rows else 0)  # json.dumps separates rows with ", ".
                if size > SQL_MAX_BYTES:
                    raise ValueError("query_byte_limit", {})
                rows.append(row)
        if expired():
            raise ValueError("query_timeout", {})
        return result
