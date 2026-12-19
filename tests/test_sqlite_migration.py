"""Offline v2 migration. Optional Stage-0 shim exists only in this test module."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "tests")]
import test_sqlite_migration_fixture as f
from tools import check_v2, migrate_v2
from tools.v2_source import Rejected, canonical
from tools.v2_audit import compare


def row(pkg, key):
    return next(t for t in pkg["ledger"]["transactions"] if t["id"] == key)


class TestMigration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "candidate.db"
        self.serial = 0

    def seal(self, pkg):
        self.serial += 1
        p = self.root / f"synthetic{self.serial}.json"
        return p, f.seal(p, pkg)

    def prepare(self, pkg):
        return migrate_v2.prepare(*self.seal(pkg), self.root)

    def expected(self, pkg):
        return check_v2.oracle(*self.seal(pkg), self.root)

    def reject(self, pkg):
        with self.assertRaises(Rejected):
            migrate_v2.migrate(*self.seal(pkg), self.db)
        self.assertFalse(self.db.exists())

    def test_frozen_golden(self):
        want = self.expected(f.package())
        nov = want["statements"]["month", "2032-11-01"]
        self.assertEqual(nov["totals"], dict(income=600, expense=439, refund=50, net=211))
        self.assertEqual(nov["counts"]["income"], 2)
        self.assertEqual(nov["members"], dict(M1=dict(expense=317, refund=50, net=-267),
            M2=dict(income=300, expense=120, net=180), untagged=dict(income=200, expense=2, net=198),
            unassigned=dict(income=100, net=100)))
        dec = want["statements"]["month", "2032-12-01"]
        self.assertEqual(dec["totals"], dict(income=111, expense=150, refund=0, net=-39))
        self.assertEqual(dec["members"]["M2"]["income"], -10)
        self.assertEqual(want["statements"]["span", "2032-11-01"]["totals"]["net"], 172)
        self.assertEqual(want["raw_totals"]["2032-12-01"]["income"], 0.01)
        closing_nov = want["statements"]["end", "2032-11-30"]
        self.assertEqual(closing_nov["owned"], 9863)
        self.assertEqual(closing_nov["accounts"]["H"], dict(opening=10000, income=1550,
                                                             expense=1487, balance=10063))
        self.assertEqual(closing_nov["unknown"], 1)
        self.assertEqual(closing_nov["observations"]['["group",["H","K"]]'], ("2032-11-30", 12500, -2137))
        self.assertEqual(want["statements"]["budget", "2032-11-01"], {"": (3500, 439), "food": (725, 437)})
        self.assertEqual(want["statements"]["budget", "2032-12-01"]["food"], (500, 0))
        self.assertEqual(closing_nov["custody"][()]["pending"], 300)
        self.assertEqual(want["statements"]["final"]["custody"][()]["pending"], 0)
        self.assertEqual(want["statements"]["final"]["owned"], 9974)

    def test_dependencies_refs_archive_rules(self):
        tables, receipt = self.prepare(f.package())
        cash = {t["id"]: t for t in tables["transactions"]}
        self.assertEqual(len(cash), 14)
        self.assertEqual(cash["sale"]["precision"], 3)
        self.assertEqual(cash["sale"]["channel"], "wechat")
        self.assertEqual(cash["credit"]["original_id"], "sale")
        self.assertIsNone(cash["late"]["at_us"])
        self.assertEqual(cash["late"]["precision"], -2)
        self.assertEqual(cash["shift"]["day"], "2032-11-01")
        self.assertEqual(receipt["id_map"]["older"], "work")
        self.assertEqual(receipt["id_map"]["loss"], "advance")
        self.assertEqual(receipt["id_map"]["bank"], "sale")
        self.assertEqual(receipt["basis"]["2032-10"]["before"]["income"], 200)
        self.assertEqual(receipt["basis"]["2032-10"]["after"]["income"], 0)
        self.assertEqual(receipt["basis"]["2032-11"]["before"]["expense"], 756)
        self.assertEqual(receipt["basis"]["2032-11"]["after"]["expense"], 439)
        self.assertEqual(receipt["imports"][0]["directions"], dict(income=100, expense=317))
        self.assertEqual(receipt["imports"][0]["lines"]["2"], ["new", "sale", "expense", 317])
        self.assertNotIn("operations", tables)
        self.assertEqual(tables["meta"][0], dict(singleton=1, schema_version=1, book_id="demo",
            currency="CNY", tz="Asia/Shanghai", default_account_id="H", settings=tables["meta"][0]["settings"]))
        self.assertTrue(all("date_only" not in t for t in cash.values()))
        self.assertEqual([v["cents"] for v in tables["balance_observations"]], [12300, 12100, 12500, 12100])
        refs = {(v["namespace"], v["ref"]) for v in tables["source_refs"] if v["tx_id"] == "sale"}
        self.assertEqual(refs, {("wechat", "0001"), ("wechat_order", "0001"), ("credit/issuer1", "0001"),
                                ("row/" + f.FILE, "2")})
        rules = {r["match_key"]: r for r in tables["merchant_rules"]}
        self.assertEqual(set(rules), {"kiosk", "tap", "old"})
        self.assertEqual(rules["tap"]["fixed_cents"], 317)
        self.assertEqual(rules["old"]["enabled"], 0)
        self.assertIsNone(rules["old"]["fixed_cents"])
        self.assertEqual(json.loads(rules["kiosk"]["aliases"]), ["A-kiosk"])
        parts = {(p["tx_id"], p["part"]): p for p in tables["allocations"]}
        self.assertIsNone(parts["work", "b"]["member_id"])
        self.assertEqual(parts["pay", "pay/0"]["parent_tx"], "work")
        self.assertEqual(parts["advance", "main"]["recognized_on"], "2032-12-09")
        self.assertEqual(parts["advance", "closed"]["cents"], 600)
        self.assertEqual(parts["recover", "refund/main"]["kind"], "earned")

    def test_issuer_namespaces_and_reimport_refs(self):
        pkg = f.package()
        domains = pkg["confirmed"]["issuer_domains"]
        row(pkg, "shift").update(bank_statement_ref="0001", sources=[
            dict(provider="credit", issuer="issuer2", transaction_id="0001")])
        domains["shift"] = dict(bank="issuer1", credit="issuer2")
        row(pkg, "gain").update(sources=[dict(provider="bank", transaction_id="0001")])
        domains["gain"] = dict(bank="issuer2")
        tables, receipt = self.prepare(pkg)
        want = self.expected(pkg)
        # Literal B contract, independent of the migration namespace builder.
        imported = {("bank/issuer1", "0001"): "shift", ("bank/issuer2", "0001"): "gain",
                    ("credit/issuer1", "0001"): "sale", ("credit/issuer2", "0001"): "shift"}
        for token, owner in imported.items():
            self.assertEqual(want["refs"][token], owner)
            self.assertEqual([r["tx_id"] for r in tables["source_refs"]
                              if (r["namespace"], r["ref"]) == token], [owner])
        if (ROOT / "scripts/ledger_core/db.py").exists() or os.environ.get("SQLITE_MIGRATION_SCHEMA"):
            with contract():
                from ledger_core import db, query
                migrate_v2.migrate(*self.seal(pkg), self.db)
                with closing(db.connect(self.db, readonly=True)) as conn:
                    for token, owner in imported.items():
                        matches = query.read_sql(conn, "SELECT tx_id FROM source_refs WHERE namespace=? AND ref=?", token)
                        self.assertEqual(matches, [{"tx_id": owner}])
        next(r for r in tables["source_refs"] if r["namespace"] == "bank/issuer2")["namespace"] = "bank/other"
        with self.assertRaisesRegex(Rejected, "refs"):
            compare(want, tables, receipt)
        domains["gain"]["bank"] = "issuer1"
        with self.assertRaisesRegex(Rejected, "reference_conflict"):
            self.prepare(pkg)
        domains["gain"]["bank"] = "issuer2"
        domains["shift"]["credit"] = "issuer1"
        with self.assertRaisesRegex(Rejected, "issuer"):
            self.prepare(pkg)
        row(pkg, "shift")["sources"][0].pop("issuer")
        with self.assertRaisesRegex(Rejected, "reference_conflict"):
            self.prepare(pkg)
        domains["shift"].pop("credit")
        with self.assertRaisesRegex(Rejected, "issuer"):
            self.prepare(pkg)

    def test_exact_time_and_unregistered_members(self):
        pkg = f.package()
        pkg["ledger"]["changes"] = []
        pkg["history"] = {}
        t = row(pkg, "sale")
        t.update(occurred_at="2032-11-03T09:21:05+08:00", source="import",
                 field_evidence={"occurred_at": {"original": "2032/11/03 09:21:05.125000"}})
        row(pkg, "shift").update(account_id=None, account="cash")
        row(pkg, "gain")["occurred_at"] += "T08:12"
        tables, _ = self.prepare(pkg)
        times = {v["id"]: v for v in tables["transactions"]}
        self.assertEqual(times["sale"]["precision"], 6)
        self.assertEqual(times["gain"]["precision"], -1)
        self.assertEqual(times["shift"]["account_id"], "K")
        pkg["runtime"]["custom_fields"]["x_member"] = dict(type="number", affects_totals=False)
        self.reject(pkg)

    def test_observation_ties_preserve_source_order_and_earlier_periods(self):
        pkg = f.package()
        tie = f.observation("127.00", "11")
        earlier = f.observation("80.00", "13")
        earlier["observed_on"] = "2032-10-20"
        pkg["ledger"]["imports"].extend([tie, earlier])
        tables, _ = self.prepare(pkg)
        group = '["group",["H","K"]]'
        observed = [(r["revision"], r["seq"], r["cents"]) for r in tables["balance_observations"]
                    if r["scope_key"] == group]
        self.assertEqual(observed, [(1, 0, 12300), (1, 2, 12500), (1, 4, 12700), (1, 6, 8000)])
        reports = self.expected(pkg)["statements"]
        self.assertEqual(reports["end", "2032-10-31"]["observations"][group][1], 8000)
        self.assertEqual(reports["end", "2032-11-30"]["observations"][group][1], 12700)
        self.assertEqual(reports["final"]["observations"][group][1], 12700)

    def test_no_activity_carries_custody_until_refund(self):
        pkg = f.external()
        row(pkg, "refund")["occurred_at"] = "2033-01-03"
        row(pkg, "return")["occurred_at"] = "2033-02-03"
        self.prepare(pkg)
        reports = self.expected(pkg)["statements"]
        self.assertEqual([reports["end", end]["custody"][()]["pending"] for end in
                          ("2032-11-30", "2032-12-31", "2033-01-31", "2033-02-28")],
                         [30000, 30000, 40000, 0])
        self.assertEqual(reports["month", "2032-12-01"]["counts"], {})

    def test_external_refund_before_reuse(self):
        pkg = f.external()
        before = self.expected(pkg)["statements"]
        self.assertEqual(before["end", "2032-11-30"]["custody"][()]["pending"], 30000)
        self.assertEqual(before["final"]["custody"][()]["gross"],
                         {"custody": 50000, "pay": 20000, "pay_refund": 10000, "return": 40000})
        self.assertEqual(before["all"]["totals"], dict(income=0, expense=0, refund=0, net=0))
        self.assertEqual(before["final"]["owned"], 9800)
        self.prepare(pkg)
        row(pkg, "return")["occurred_at"] = "2032-12-01"
        self.reject(pkg)
        pkg["confirmed"]["rows"]["refund"]["day_order"] = 1
        pkg["confirmed"]["rows"]["return"]["day_order"] = 2
        self.prepare(pkg)
        pkg["confirmed"]["rows"]["return"]["day_order"] = 1
        self.reject(pkg)
        row(pkg, "return")["occurred_at"] = "2032-11-29"
        self.reject(pkg)

    def test_joint_outflow_and_mixed_refund(self):
        pkg = f.external()
        incoming = row(pkg, "incoming")
        incoming["splits"] = [dict(id=k, kind="custody", amount=250) for k in ("C", "D")]
        row(pkg, "pay").update(amount=210, custody_settlements=[f.settlement("incoming", 100, k) for k in ("C", "D")])
        row(pkg, "refund").update(amount=105)
        pkg["confirmed"]["rows"]["refund"]["refund"].append(dict(part="main", amount=5))
        row(pkg, "return").update(custody_settlements=[f.settlement("incoming", 250), f.settlement("incoming", 150, "D")])
        self.prepare(pkg)
        report = self.expected(pkg)["statements"]
        totals = report["final"]["custody"][()]
        self.assertEqual(totals["counts"], {"custody": 1, "pay": 1, "return": 1, "pay_refund": 1})
        self.assertEqual((totals["parts"], totals["links"], totals["settled_count"]), (2, 5, 2))
        self.assertEqual(report["all"]["totals"], dict(income=0, expense=1000, refund=500, net=-500))

    def test_adjustment_remainder_negative_and_full_settlement_ignored(self):
        pkg = f.package()
        row(pkg, "pay").update(category="adjust", excluded_from_totals=True)
        tables, _ = self.prepare(pkg)
        self.assertEqual([(p["kind"], p["cents"]) for p in tables["allocations"] if p["tx_id"] == "pay"],
                         [("pay", 200), ("deduct", 120)])
        row(pkg, "pay").update(amount=2)
        tables, _ = self.prepare(pkg)
        self.assertEqual([p["kind"] for p in tables["allocations"] if p["tx_id"] == "pay"], ["pay"])

    def test_invalid_sources_and_unresolved_facts(self):
        for label, change in [
            ("schema", lambda p: p["ledger"].update(schema_version=1)),
            ("identity", lambda p: p.update(book_id="v2-demo")),
            ("history", lambda p: p["history"].clear()),
            ("corrupt", lambda p: p["history"].update({next(iter(p["history"])): "{}"})),
            ("archive", lambda p: p["confirmed"]["changes"].remove("archive:retired")),
            ("time", lambda p: p["confirmed"]["rows"].pop("late")),
            ("truncated", lambda p: row(p, "sale").update(source="import", occurred_at="2032-11-03T09:21:05+08:00")),
            ("member", lambda p: row(p, "sale").update(x_member="unknown")),
            ("negative", lambda p: row(p, "move").update(amount=-1)),
            ("subcent", lambda p: row(p, "move").update(amount="0.001")),
            ("source", lambda p: row(p, "pay").update(source="unknown")),
            ("alias", lambda p: p["ledger"]["identity_aliases"].update(old="older")),
            ("double", lambda p: row(p, "credit").update(wechat_transaction_id="0001")),
            ("issuer", lambda p: p["confirmed"]["issuer_domains"].clear()),
            ("coverage", lambda p: p["ledger"]["imports"][-1]["coverage"].update(max="2032-11-04")),
            ("control", lambda p: p["ledger"]["imports"][-1].update(count=3)),
            ("unconfirmed", lambda p: p["ledger"]["imports"][0]["observations"][0].update(scope_confirmed=False)),
            ("bad_amount", lambda p: p["ledger"]["imports"][0]["observations"][0].update(reported_balance=None)),
            ("scope", lambda p: p["confirmed"]["scopes"].update(combined=["H", "gone"])),
            ("rule", lambda p: p["profile"]["habits"][0].update(expires_on="2032-02-31")),
            ("duplicate", lambda p: p["profile"]["merchant_aliases"].update(tap="kiosk")),
            ("unpaid", lambda p: row(p, "advance").update(advance="open")),
            ("loss", lambda p: row(p, "loss").update(amount=2)),
            ("early", lambda p: row(p, "repaid").update(occurred_at="2032-11-20")),
            ("weak", lambda p: row(p, "unknown").update(excluded_from_totals=True)),
            ("no_target", lambda p: row(p, "move").update(to_account_id=None)),
            ("unknown_role", lambda p: p["confirmed"]["accounts"].pop("H")),
            ("wrong_role", lambda p: p["confirmed"]["accounts"][f.W].update(role="household")),
            ("source_route", lambda p: p["confirmed"]["rows"]["return"].update(work_source="external")),
            ("no_source", lambda p: p["confirmed"]["rows"].pop("gain")),
            ("overlap", lambda p: p["profile"]["reporting"]["income_adjustments"].append(
                dict(p["profile"]["reporting"]["income_adjustments"][0], id="another"))),
            ("exclusion", lambda p: p["profile"]["reporting"]["income_adjustments"][0].update(
                not_match=dict(to_account_id="H", account_id="K"))),
            ("funds", lambda p: row(p, "pay").update(account_id="K")),
            ("excess", lambda p: row(p, "credit").update(amount="3.18")),
            ("wrong_chain", lambda p: row(p, "recover").update(related_transaction_id="pay")),
        ]:
            with self.subTest(label=label):
                pkg = f.package()
                change(pkg)
                self.reject(pkg)

    def test_oracle_finds_drift_even_when_counts_adjusted(self):
        pkg = f.package()
        want = self.expected(pkg)
        for key, change in [
            ("transactions", lambda rows: rows[0].update(cents=rows[0]["cents"] + 1)),
            ("transactions", lambda rows: rows.pop()),
            ("allocations", lambda rows: rows.pop()),
            ("allocations", lambda rows: rows[-1].update(parent_tx="move")),
            ("source_refs", lambda rows: rows[0].update(tx_id="move")),
            ("accounts", lambda rows: rows[0].update(opening_cents=1)),
            ("balance_observations", lambda rows: rows[0].update(scope_key='["account",["K"]]')),
            ("budgets", lambda rows: rows.pop()),
            ("merchant_rules", lambda rows: rows[0].update(enabled=0)),
        ]:
            with self.subTest(key=key):
                tables, receipt = self.prepare(pkg)
                change(tables[key])
                receipt["counts"][key] = len(tables[key])
                with self.assertRaisesRegex(Rejected, "control_mismatch"):
                    compare(want, tables, receipt)

    def test_redaction_digest_and_no_overwrite(self):
        pkg = f.package()
        row(pkg, "move").update(note="HIDDEN_NOTE", amount="1.005")
        path, digest = self.seal(pkg)
        for destination in (self.db, self.root / "seen.db", self.root / "sym", self.root / "hard", Path("relative")):
            if destination.name == "seen.db":
                destination.write_text("keep")
            if destination.name == "sym":
                destination.symlink_to(self.root / "seen.db")
            if destination.name == "hard":
                os.link(self.root / "seen.db", destination)
            out = subprocess.run([sys.executable, "-I", "-B", ROOT / "tools/migrate_v2.py", "--package", path,
                                  "--database", destination, "--sha256", digest], capture_output=True, text=True)
            self.assertEqual(out.returncode, 1)
            self.assertEqual(json.loads(out.stdout)["code"], "invalid_amount" if destination == self.db else "unsafe_path")
            self.assertNotIn("HIDDEN", out.stdout + out.stderr)
            self.assertNotIn(str(self.root), out.stdout + out.stderr)
        self.assertEqual((self.root / "seen.db").read_text(), "keep")
        self.assertFalse(self.db.exists())
        with self.assertRaisesRegex(Rejected, "package_digest"):
            migrate_v2.prepare(path, "b" * 64, self.root)

    def test_disk_contract(self):
        with contract() as shim:
            for i, factory in enumerate((f.package, f.external)):
                package, digest = self.seal(factory())
                if shim:
                    shim.query = fixture_views(self.expected(factory()))
                db = self.root / f"demo{i}.sqlite"
                original = package.read_bytes()
                self.assertEqual(migrate_v2.migrate(package, digest, db)["revision"], 1)
                if i == 0:
                    from ledger_core import db as database, query
                    with closing(database.connect(db, readonly=True)) as conn:
                        observed = query.read_sql(conn,
                            "SELECT revision,seq,cents FROM balance_observations WHERE scope_key=? "
                            "AND observed_on<=? ORDER BY observed_on DESC,revision DESC,seq DESC",
                            ('["group",["H","K"]]', "2032-11-30"))
                        self.assertEqual(observed, [dict(revision=1, seq=2, cents=12500),
                                                    dict(revision=1, seq=0, cents=12300)])
                self.assertTrue(check_v2.verify(package, digest, db, self.root)["roundtrip"])
                with self.assertRaisesRegex(Rejected, "unsafe_path"):
                    migrate_v2.migrate(package, digest, db)
                self.assertEqual(original, package.read_bytes())
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("UPDATE transactions SET cents=cents+1 WHERE id='pay'")
                with self.assertRaisesRegex(Rejected, "control_mismatch"):
                    check_v2.verify(package, digest, db, self.root)

    def test_page_and_month_contract(self):
        seen = []

        def paged(conn, params):
            offset = params["offset"]
            seen.append(offset)
            return dict(revision=1, data=dict(total=403, rows=list(range(offset, min(403, offset + params["limit"])))))

        self.assertEqual(check_v2.view(paged, None, "transactions")["rows"], list(range(403)))
        self.assertEqual(seen, [0, 200, 400])
        with self.assertRaisesRegex(Rejected, "incomplete_page"):
            check_v2.view(lambda *_: dict(revision=1, data=dict(total=2, rows=[])), None, "accounts")
        want = self.expected(f.package())
        sample = fixture_views(want)

        def wrong_month_total(conn, params):
            result = sample(conn, params)
            if params["view"] == "budget":
                for r in result["data"]["rows"]:
                    if r["category"] == "":
                        r["spent"] -= 1
            return result

        with self.assertRaisesRegex(Rejected, "month_category"):
            check_v2.check_views(wrong_month_total, None, want)


def fixture_views(gold):
    """Render frozen synthetic expectations in C's published shapes. No production code."""
    from datetime import date, timedelta

    def query(conn, filters):
        name = filters["view"]
        start = filters.get("start")
        last = (date.fromisoformat(filters["end"]) - timedelta(days=1)).isoformat() if "end" in filters else None
        reports = gold["statements"]
        stock = reports["end", last] if last else reports["final"]
        flow = reports["all"] if not start else reports["month" if start[:7] == last[:7] else "span", start]
        rows, data = [], {}
        if name == "transactions":
            rows = [dict(t, allocations=[p for p in gold["parts"] if p[0] == k],
                         refs=[v for v in gold["refs"].values() if v == k]) for k, t in gold["cash"].items()]
        elif name == "summary":
            kinds = ("income", "expense", "refund")
            data.update(totals=flow["totals"], count=flow["count"],
                        counts={k: flow["counts"].get(k, 0) for k in kinds},
                        members={tag: {k: v.get(k, 0) for k in flow["totals"]} for tag, v in flow["members"].items()},
                        member_counts={tag: {k: flow["counts"].get((tag, k), 0) for k in kinds}
                                       for tag in flow["members"]})
        elif name == "members":
            data.update(totals=flow["totals"])
            rows = list(flow["members"].values())
        elif name == "budget":
            rows = [dict(month=start[:7], category=k, limit=n, spent=v, remaining=n-v)
                    for k, (n, v) in reports["budget", start].items()]
        elif name == "accounts":
            data.update(unknown_count=stock["unknown"])
            rows = [dict(id=k, opening_cents=v["opening"], inflow=v["income"], outflow=v["expense"],
                         balance=v["balance"]) for k, v in stock["accounts"].items()]
        elif name == "reconcile":
            rows = [dict(scope_key=k, latest=dict(observed_on=v[0], cents=v[1]))
                    for k, v in stock["observations"].items()]
        elif name == "work_funds":
            data.update(income=sum(flow["work"].values()))
            rows = [v for k, v in stock["custody"].items() if len(k) == 4]
        if name != "summary":
            start = filters["offset"]
            data.update(total=len(rows), rows=rows[start:start + filters["limit"]])
        return dict(revision=1, data=data)

    return query


@contextmanager
def contract():
    """Prefer actual A/C after integration. External frozen DDL is test-only."""
    if (ROOT / "scripts/ledger_core/db.py").exists():
        yield
        return
    path = os.environ.get("SQLITE_MIGRATION_SCHEMA")
    if not path:
        raise unittest.SkipTest("provide temporary frozen schema.sql until A/C integration")
    ddl = Path(path).read_text()

    def connect(path, readonly=False):
        db = sqlite3.connect(path.as_uri() + ("?mode=ro" if readonly else ""), uri=True)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def insert(db, tables):
        for table, rows in tables.items():
            for item in rows:
                fields = ",".join(item)
                params = ",".join("?" for _ in item)
                db.execute(f"INSERT INTO {table} ({fields}) VALUES ({params})", tuple(item.values()))

    def load_initial(path, tables, *, receipt):
        if not path.parent.is_dir() or path.exists():
            raise AssertionError("load_initial needs a new path")
        with closing(connect(path)) as db, db:
            db.executescript(ddl)
            db.execute("INSERT INTO operations VALUES (1,'init','test','init',0,NULL,'[]',?)", (canonical(receipt),))
            insert(db, {k: v for k, v in tables.items() if k != "meta"})
            insert(db, {"meta": tables["meta"]})
        return 1

    def read_sql(conn, sql, params=()):
        return [dict(r) for r in conn.execute(sql, params)]

    def backup(conn, output_dir):
        output = output_dir / "shim.json"
        tables = {r[0]: read_sql(conn, "SELECT * FROM " + r[0] + " ORDER BY rowid")
                  for r in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        for row in tables["transactions"]:
            row.pop("date_only")
        output.write_text(canonical(tables))
        return output

    def restore(json_path, new_db_path):
        with closing(connect(new_db_path)) as db, db:
            db.executescript(ddl)
            db.execute("PRAGMA defer_foreign_keys=ON")
            insert(db, json.loads(json_path.read_bytes()))

    import ledger_core
    shim = SimpleNamespace(read_sql=read_sql)
    with patch.multiple(ledger_core, create=True, db=SimpleNamespace(connect=connect),
                        write=SimpleNamespace(load_initial=load_initial), query=shim,
                        backup=SimpleNamespace(backup=backup, restore=restore)):
        yield shim


if __name__ == "__main__":
    unittest.main()
