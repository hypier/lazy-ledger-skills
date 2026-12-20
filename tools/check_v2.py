"""Offline acceptance against the pinned v2 oracle, fresh migration and restore."""
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
import sys
import tempfile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.v2_audit import compare, equal, expected, indexed
from tools.v2_baseline import baseline
from tools.v2_native import read_source
from tools.v2_source import canonical, checked_input, decode, explicit, require


def oracle(package, sha256, scratch, *, manifest=None, manifest_sha256=None):
    with checked_input(), baseline(scratch) as old:
        source = read_source(package, sha256, old, manifest=manifest, manifest_sha256=manifest_sha256)
        return expected(source, old)


def check_page(data, offset, total):
    equal(data["total"], total, "page_total")
    require(len(data["rows"]) == min(200, total - offset), "incomplete_page", "control_mismatch")


def view(query, conn, name, **filters):
    """Collect list views page by page. Summary is unpaged."""
    filters["view"] = name
    if name == "summary":
        result = query(conn, filters)
        equal(result["revision"], 1, "view_revision")
        return result["data"]
    rows = []
    first = None
    while True:
        result = query(conn, dict(filters, offset=len(rows), limit=200))
        equal(result["revision"], 1, "view_revision")
        data = result["data"]
        if first is None:
            first = data
        check_page(data, len(rows), first["total"])
        rows.extend(data["rows"])
        if len(rows) == first["total"]:
            return dict(first, rows=rows)


def check_summary(data, flow):
    equal(data["totals"], flow["totals"], "summary_totals")
    equal(data["count"], flow["count"], "summary_count")
    for kind in ("income", "expense", "refund"):
        equal(data["counts"].get(kind, 0), flow["counts"].get(kind, 0), "contribution_count")
    equal(set(data["members"]), set(flow["members"]), "member_set")
    for key, member in flow["members"].items():
        for kind in flow["totals"]:
            equal(data["members"][key][kind], member.get(kind, 0), "member_total")
        counts = data["member_counts"][key]
        kinds = ("income", "expense", "refund")
        if type(counts) is int:
            # A contributing original has only one household direction.
            equal(counts, sum(flow["counts"].get((key, k), 0) for k in kinds), "member_count")
        else:
            for kind in kinds:
                equal(counts.get(kind, 0), flow["counts"].get((key, kind), 0), "member_count")


def check_work(actual, expected):
    equal(actual["settled"], expected.get("settled", 0), "settled")
    equal(actual["custody_open"], expected.get("pending", 0), "pending")
    for field in ("open_count", "settled_count"):
        equal(actual[field], expected.get(field, 0), field)
    for kind in ("custody", "pay", "return", "pay_refund"):
        equal(actual[kind], expected.get("gross", {}).get(kind, 0), "work_gross")
        equal(actual[kind + "_count"], expected.get("counts", {}).get(kind, 0), "work_count")
    equal(actual["part_count"], expected.get("parts", 0), "work_parts")
    equal(actual["link_count"], expected.get("links", 0), "work_links")


def check_views(query, conn, want):
    """Check C's published API in addition to exact business keys from fixed SQL."""
    statements = want["statements"]
    cash = view(query, conn, "transactions")
    rows = indexed(cash["rows"], lambda r: r["id"])
    equal({k: t["cents"] for k, t in rows.items()}, {k: t["cents"] for k, t in want["cash"].items()},
          "cash_view")
    equal(sum(len(r["allocations"]) for r in rows.values()), len(want["parts"]), "part_count")
    equal(sum(len(r["refs"]) for r in rows.values()), len(want["refs"]), "ref_count")
    check_summary(view(query, conn, "summary"), statements["all"])
    previous = None
    for start, last in want["periods"]:
        end = (date.fromisoformat(last) + timedelta(days=1)).isoformat()
        filters = dict(start=start, end=end)
        flow, stock = statements["month", start], statements["end", last]
        check_summary(view(query, conn, "summary", **filters), flow)
        if previous:
            check_summary(view(query, conn, "summary", start=previous, end=end), statements["span", previous])
        previous = start
        members = view(query, conn, "members", **filters)
        equal(members["totals"], flow["totals"], "members_view")
        equal(members["total"], len(flow["members"]), "member_rows")
        members_by_id = indexed(members["rows"], lambda r: r["member_id"])
        equal(set(members_by_id), set(flow["members"]), "member_ids")
        for key, values in flow["members"].items():
            for kind in flow["totals"]:
                equal(members_by_id[key][kind], values.get(kind, 0), "member_amount")
        budget = view(query, conn, "budget", **filters)
        cells = indexed(budget["rows"], lambda r: (r["month"], r["category"]))
        equal({k: (v["limit"], v["spent"], v["remaining"]) for k, v in cells.items()},
              {(start[:7], k): (n, spent, n - spent) for k, (n, spent)
               in statements["budget", start].items()}, "month_category")
        accounts = view(query, conn, "accounts", end=end)
        equal(accounts["unknown_count"], stock["unknown"], "unknown_accounts")
        by_id = indexed(accounts["rows"], lambda r: r["id"])
        equal({k: (r["opening_cents"], r["inflow"], r["outflow"], r["balance"]) for k, r in by_id.items()},
              {k: (r["opening"], r["income"], r["expense"], r["balance"]) for k, r in stock["accounts"].items()},
              "account_close")
        equal(accounts["totals"]["owned"], stock["owned"], "accounts_owned")
        scopes = view(query, conn, "reconcile", end=end)
        latest = {}
        for r in scopes["rows"]:
            key = r["scope_key"]
            obs = r["latest"]
            key = canonical(key)
            latest[key] = (obs["observed_on"], obs["cents"], -obs["difference"])
            history = [(o["observed_on"], o["seq"], o["cents"]) for o in r["history"]]
            equal(history, sorted((d, i, n) for i, (scope, d, n) in enumerate(want["observations"])
                                  if scope == key and d <= last), "scope_history")
        equal(latest, stock["observations"], "observed_close")
        work = view(query, conn, "work_funds", **filters)
        equal(work["income"], sum(flow["work"].values()), "work_income")
        equal(work["owned"], stock["owned"], "work_owned")
        check_work(work["totals"], stock["custody"].get((), {}))
        sources = indexed(work["by_source"], lambda r: (r["work_source"], r["account_id"]))
        equal(set(sources), {k for k in stock["custody"] if len(k) == 2}, "work_sources")
        for key, actual in sources.items():
            check_work(actual["totals"], stock["custody"][key])
        chains = indexed(work["rows"], lambda r: (r["work_source"], r["account_id"], r["tx_id"], r["part"]))
        equal(set(chains), {k for k in stock["custody"] if len(k) == 4}, "work_chain")
        for key, actual in chains.items():
            chain = stock["custody"][key]
            equal((actual["settled"], actual["custody_open"], len(actual["links"])),
                  (chain["settled"], chain["pending"], chain["links"]), "work_chain_balance")
            for link in actual["links"]:
                part = want["parts"][link["tx_id"], link["part"]]
                equal((link["kind"], link["cents"], (link["parent_tx"], link["parent_part"])),
                      (part.kind, part.amount, part.parent), "work_parent")
        equal(work["total"], stock["custody"].get((), {}).get("parts", 0), "custody_parts")


def inspect(database, want):
    from ledger_core import db, query
    with closing(db.connect(explicit(database), readonly=True)) as conn:
        # SQLite integrity diagnostics are not admitted by the SELECT-only SQL interface.
        equal([r[0] for r in conn.execute("PRAGMA integrity_check")], ["ok"], "integrity")
        equal(list(conn.execute("PRAGMA foreign_key_check")), [], "foreign_keys")
    # Integrity PRAGMAs may open a temp database. Keep the single-file SQL
    # authorizer on its own read-only connection.
    with closing(db.connect(explicit(database), readonly=True)) as conn:
        tables = {"meta": query.read_fixed_sql(conn, "SELECT * FROM meta")}
        # A restore may insert in a different physical order from the migration.
        keys = dict(accounts="id", transactions="id", allocations="tx_id,part", merchant_rules="match_key",
                    source_refs="namespace,ref", balance_observations="scope_key,observed_on,revision,seq",
                    budgets="month,category")
        for name, columns in keys.items():
            tables[name] = query.read_fixed_sql(conn, f"SELECT * FROM {name} ORDER BY {columns}")
        for t in tables["transactions"]:
            equal(t.pop("date_only"), int(t["precision"] == -2), "precision")
        ops = query.read_fixed_sql(conn, "SELECT revision, action, receipt, undo_of FROM operations")
        equal(len(ops), 1, "revision_count")
        op = ops[0]
        equal((op["revision"], op["action"], op["undo_of"]), (1, "init", None), "init")
        receipt = decode(op["receipt"])
        result = compare(want, tables, receipt)
        check_views(query.query, conn, want)
        return result, tables


def verify(package, sha256, database, scratch, *, manifest=None, manifest_sha256=None):
    from ledger_core import db, backup
    from tools.migrate_v2 import migrate

    scratch = Path(scratch)
    require(scratch.is_absolute() and scratch.is_dir() and scratch.resolve() == scratch, "scratch", "unsafe_path")
    database = explicit(database)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        root = Path(tmp)
        native = dict(manifest=manifest, manifest_sha256=manifest_sha256)
        want = oracle(package, sha256, root, **native)
        result, tables = inspect(database, want)
        second = root / "second.db"
        migrate(package, sha256, second, **native)
        equal(inspect(second, want)[1], tables, "second_migration")

        def export(path, dest):
            dest.mkdir(mode=0o700)
            with closing(db.connect(path, readonly=True)) as conn:
                return explicit(backup.backup(conn, dest))

        first = export(database, root / "export")
        restored = root / "restored.db"
        backup.restore(first, restored)
        equal(inspect(restored, want)[1], tables, "restore")
        second_export = export(restored, root / "reexport")
        equal(first.read_bytes(), second_export.read_bytes(), "backup_bytes")
    return dict(ok=True, **result, migrations=2, roundtrip=True)


if __name__ == "__main__":
    from tools.migrate_v2 import cli
    raise SystemExit(cli(verify, check=True))
