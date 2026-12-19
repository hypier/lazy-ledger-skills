"""Native, fictional v2 output. Exercise the public Python and command-line readers."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from ledger_core import db, match, write
from tools import check_v2, migrate_v2
from tools.v2_baseline import BASE, baseline
from tools.v2_source import Rejected


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return digest(path)


SALE = "交易时间,交易单号,收/支,金额,交易对方\n2032-01-03T12:01:03.125+08:00,0001,支出,3.17,kiosk\n"
CARD = "消费日期,交易说明,入账金额,交易性质,交易号\n2032-01-04,kiosk,3.17,消费,0001\n"


def example(path):
    """Produce a native document using the frozen in-memory v2 APIs only."""
    with baseline(path.parent) as (_, _, _, profile, runtime):
        from ledger_core.domain.model import empty_ledger
        from ledger_core.services.imports import reconcile
        from ledger_core.storage import change_history
        from ledger_core.storage.repository import Ledger

        book = Ledger(empty_ledger("CNY"))
        book.update(ledger_id="old-book", revision=1, accounts=[
            dict(id="H", name="home", type="credit", owner_id="one", opening_balance=100.0, opening_confirmed=True),
            dict(id="W", name="work", type="bank", role="work")],
            budgets=[dict(id="B", month="2032-01", amount=10)], imports=[])
        book.runtime = runtime.initial(2)
        book.runtime["custom_fields"]["x_member"] = dict(type="string", affects_totals=False)
        book.read_token = book.profile_token = book.runtime_token = None
        for provider, body, key in [("wechat", SALE, "sale"), ("credit", CARD, "card")]:
            report, operations = reconcile(book, body.encode(), provider=provider, account="H", distinct=["2"])
            assert report["ready"]
            tx, statement = (op["after"] for op in operations)
            tx["id"] = key
            book["transactions"].append(tx)
            book["imports"].append(statement)
        book["transactions"] += [
            dict(id="refund", type="refund", related_transaction_id="card", relation="refund", amount=0.25,
                 source="manual", account_id="H", occurred_at="2032-01-05"),
            dict(id="receipt", type="transfer", amount=20, account_id="W", to_account_id="H", source="manual",
                 occurred_at="2032-01-06", splits=[dict(id="a", kind="income", amount=12, member_id="one"),
                                                  dict(id="b", kind="custody", amount=8)]),
            dict(id="pay", type="expense", amount=5, account_id="H", source="manual", occurred_at="2032-02-02",
                 custody_settlements=[dict(incoming_id="receipt", split_id="b", amount=3)]),
            dict(id="dated", type="expense", amount=1, account_id="H", source="manual",
                 occurred_at="2032-02-06T12:00:00+08:00", field_evidence=dict(occurred_at=dict(
                     kind="user", input=dict(date="2032-02-06"), value="2032-02-06T12:00:00+08:00")))]
        book["imports"].append(dict(provider="user-confirmed-cash-balance", observed_on="2032-01-31",
            user_confirmed_scopes=True, observations=[dict(account_id="H", confirmed_cash_balance=110)]))
        folder = profile.runtime_dir(path)
        folder.mkdir()
        old_profile = profile.empty_profile()
        old_profile["defaults"]["account_id"] = "H"
        profile.profile_path(path).write_text(profile.render(old_profile), encoding="utf-8")
        save(folder / "runtime.json", book.runtime)
        book["changes"] = [dict(id="op", revision=1, changes=[])]
        path.write_text(change_history.pack(path, book), encoding="utf-8")

    return dict(version=1, snapshot=dict(source_commit=BASE, ledger_id="old-book", revision=1,
        ledger_sha256=digest(path), profile_sha256=digest(folder / "user-profile.md"),
        runtime_sha256=digest(folder / "runtime.json")), book_id="candidate", tz="Asia/Shanghai",
        confirmed=dict(members={"M": "one"}, member_ids={"one": "M"},
            accounts={"H": dict(owner_id="M", role="household"), "W": dict(owner_id=None, role="work")},
            issuer_domains={"card": {"credit": "issuer1"}}, merge={"card": "sale"}, changes=["merge:card"],
            work_sources={"business": "W"}, rows={"receipt": {"work_source": "business"},
                                                 "pay": {"work_source": "business"}},
            observations={"3:1": {"confirmed_cash_balance": ["H"]}}))


class NativeMigration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "native.json"
        self.folder = self.root / "native-runtime"
        self.manifest = self.root / "controls.json"
        self.db = self.root / "candidate.db"
        self.seal = example(self.path)
        self.book = json.loads(self.path.read_text(encoding="utf-8"))
        self.facts = self.seal["confirmed"]

    def options(self):
        return dict(manifest=self.manifest, manifest_sha256=save(self.manifest, self.seal))

    def update(self):
        self.seal["snapshot"]["ledger_sha256"] = save(self.path, self.book)

    def cli(self, check=False, *extra):
        action = "check_v2.py" if check else "migrate_v2.py"
        options = self.options()
        command = [sys.executable, "-IB", ROOT / "tools" / action, "--ledger", self.path, "--sha256",
                   digest(self.path), "--manifest", self.manifest, "--manifest-sha256",
                   options["manifest_sha256"], *extra]
        if "--preflight" not in extra:
            command.extend(["--database", self.db])
        if check or "--preflight" in extra:
            command.extend(["--scratch", self.root])
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertNotIn(str(self.root), result.stdout + result.stderr)
        self.assertNotIn("SECRET", result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        value = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0 if value["ok"] else 1)
        return value

    def reject(self, check, **options):
        if not options:
            options = self.options()
        for func, target in ((check_v2.oracle, self.root), (migrate_v2.migrate, self.db)):
            with self.assertRaisesRegex(Rejected, check):
                func(self.path, digest(self.path), target, **options)
        self.assertFalse(list(self.root.glob("candidate.db*")))

    def test_native_oracle_cli_and_roundtrip(self):
        def source_files():
            return {p: (digest(p), p.stat().st_mtime_ns) for p in [self.path, *self.folder.rglob("*")] if p.is_file()}

        original = source_files()
        expected = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        raw = expected["receipt"]["original_v2"]
        self.assertEqual(raw["rows"], 6)
        self.assertEqual(raw["accounts"], {"H": 10791, "W": -2000})
        self.assertEqual(raw["months"]["2032-01"]["totals"]["expense"], 634)
        self.assertEqual(raw["months"]["2032-01"]["income_members"], {"one": 1200})
        self.assertEqual(raw["custody"], [["receipt", "b", 300, 500]])
        self.assertEqual(expected["statements"]["budget", "2032-01-01"][""], (1000, 317))
        self.assertEqual(expected["statements"]["final"]["accounts"]["H"]["balance"], 11108)
        self.assertEqual(expected["cash"]["sale"]["precision"], 3)
        self.assertEqual(expected["cash"]["dated"]["precision"], -2)
        self.assertEqual(expected["cash"]["refund"]["original_id"], "sale")
        self.assertEqual(expected["observations"], [('["account",["H"]]', "2032-01-31", 11000)])
        self.assertEqual(expected["refs"]["credit/issuer1", "0001"], "sale")
        self.assertEqual(expected["refs"]["wechat", "0001"], "sale")
        self.assertFalse(self.db.exists())
        migrated = self.cli()
        self.assertTrue(migrated["ok"], migrated)
        self.assertEqual(migrated["counts"]["transactions"], 5)
        self.assertEqual(self.cli(True), dict(ok=True, migrations=2, roundtrip=True, rows=5,
                                              months=2, controls=2, parts=7))
        self.assertEqual(source_files(), original)

    def test_native_preflight_empty_ledger_and_no_discovery(self):
        with baseline(self.root) as (_, _, _, profile, runtime):
            from ledger_core.domain.model import empty_ledger
            book = empty_ledger("CNY")
            book.update(ledger_id="old-book", revision=1)
            self.book = book
            document = self.folder / "user-profile.md"
            document.write_text(profile.render(profile.empty_profile()), encoding="utf-8")
            self.seal["snapshot"]["profile_sha256"] = digest(document)
            self.seal["snapshot"]["runtime_sha256"] = save(self.folder / "runtime.json", runtime.initial(2))
        self.update()
        self.seal["confirmed"] = dict(accounts={a["id"]: dict(role="household", owner_id=None)
                                               for a in book["accounts"]},
                                      members={}, member_ids={}, work_sources={}, rows={})
        self.assertFalse({"operations", "changes", "format"} & book.keys())
        ready = self.cli(False, "--preflight")
        self.assertTrue(ready["ok"], ready)
        self.assertEqual(ready["counts"]["accounts"], 5)
        self.assertEqual(ready["coverage"]["transactions"], 0)
        self.assertFalse(self.db.exists())
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])
        self.seal["snapshot"]["ledger_id"] = "SECRET"
        self.assertEqual(self.cli(True)["check"], "source_identity")

    def test_unconfirmed_work_account_preserves_original_position(self):
        self.book["accounts"][1].pop("role")
        self.update()
        self.reject("confirmation")
        self.facts["changes"].append("role:W")
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(want["receipt"]["original_v2"]["available"], 8291)
        self.assertEqual(want["receipt"]["corrections"]["role:W"], ["household", "work"])
        self.assertEqual(want["statements"]["final"]["owned"], 10608)
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def test_old_observation_scopes_order_and_unresolved_times(self):
        observation = self.book["imports"][2]
        observation["observations"][0]["scope"] = "combined"
        self.facts["scopes"] = {"combined": ["W", "H"]}
        self.update()
        self.reject("scope_conflict")
        self.facts.pop("observations")
        self.book["imports"].append(dict(observation, observations=[dict(account_id="H", scope="combined",
                                                                        confirmed_cash_balance=120)]))
        self.update()
        self.reject("observation_order")
        self.book["imports"][2]["recorded_at"] = "2032-02-01T11:01:02+08:00"
        self.book["imports"][3]["recorded_at"] = "2032-02-01T10:01:02+08:00"
        self.book["transactions"][-1].pop("field_evidence")
        self.update()
        self.reject("time_evidence")
        self.facts["rows"]["dated"] = {"time": "2032-02-06"}
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(want["observations"], [('["group",["H","W"]]', "2032-01-31", n) for n in (12000, 11000)])

    def test_absence_must_be_sealed_and_cannot_hide_present_files(self):
        # The pinned loader uses its empty defaults only if these records
        # genuinely never existed in the sealed snapshot.
        seal = self.seal["snapshot"]
        seal.update(runtime_sha256=None, profile_sha256=None)
        self.reject("profile_present")
        (self.folder / "user-profile.md").unlink()
        self.reject("runtime_present")
        (self.folder / "runtime.json").unlink()
        self.book["changes"] = []
        self.update()
        self.assertTrue(self.cli(False, "--preflight")["ok"])
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])
        self.assertFalse((self.folder / "user-profile.md").exists())
        self.assertFalse((self.folder / "runtime.json").exists())

    def test_unbatched_provenance_does_not_require_optional_raw_cells(self):
        sale = self.book["transactions"][0]
        sale["sources"][0].pop("raw")
        self.book["imports"].pop(0)
        self.facts["observations"] = {"2:1": {"confirmed_cash_balance": ["H"]}}
        self.update()
        ready = self.cli(False, "--preflight")
        self.assertTrue(ready["ok"], ready)
        self.assertEqual(ready["coverage"]["unbatched_rows"], 1)
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(want["refs"]["wechat", "0001"], "sale")
        self.assertEqual(want["cash"]["sale"]["precision"], 3)
        self.assertEqual(len(want["receipt"]["imports"]), 1)

    def test_preserve_unassigned_owner_literal_member_and_standalone_refund(self):
        self.book["accounts"][0].pop("owner_id")
        for field in ("members", "member_ids", "accounts"):
            self.facts.pop(field)
        refund = self.book["transactions"][2]
        refund.pop("related_transaction_id")
        self.update()
        self.reject("refund_original")
        refund.pop("relation")
        self.update()
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertIsNone(want["accounts"]["H"]["owner_id"])
        self.assertEqual(want["parts"]["receipt", "a"].member, "one")
        self.assertIsNone(want["cash"]["refund"]["original_id"])
        self.assertEqual(want["statements"]["all"]["totals"]["refund"], 25)
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def test_optional_secondary_file_proves_strong_reference_only(self):
        primary = self.book["transactions"][0]
        second = dict(provider="bank", transaction_id="aux", file_hash="b" * 64,
                      raw=dict(amount="3.17", occurred_at="2032-01-04"))
        primary["sources"].extend([second, second, primary["sources"][0]])
        self.facts["issuer_domains"]["sale"] = {"bank": "issuer2"}
        self.update()
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(want["refs"]["bank/issuer2", "aux"], "sale")
        self.assertEqual(len(want["receipt"]["supplementary"]), 2)
        self.assertFalse(any(ns == "row/" + "b" * 64 for ns, _ in want["refs"]))
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def test_declared_file_identity_and_line_stay_mandatory(self):
        sale = self.book["transactions"][0]
        second = dict(provider="bank", transaction_id="aux", file_hash="bad", raw=dict(amount="3.17"))
        sale["sources"].append(second)
        self.facts["issuer_domains"]["sale"] = {"bank": "issuer2"}
        self.update()
        self.reject("row_reference")
        second.pop("file_hash")
        second["row"] = 3
        self.update()
        self.reject("row_reference")
        second.update(file_hash=sale["sources"][0]["file_hash"], row=2)
        self.update()
        self.reject("row_owner")
        second["row"] = 999
        self.update()
        self.reject("unreported_row")
        second.pop("row")
        second["file_hash"] = "b" * 64
        self.book["transactions"][-1]["sources"] = [dict(provider="bank", transaction_id="aux")]
        self.facts["issuer_domains"]["dated"] = {"bank": "issuer2"}
        self.update()
        self.reject("reference_conflict")

    def test_materials_identity_digest_and_redaction(self):
        snapshot = self.seal["snapshot"]
        for field, other, check in (("source_commit", "0" * 40, "snapshot"),
                                    ("ledger_id", "SECRET-other", "source_identity"),
                                    ("revision", 2, "source_identity"), ("ledger_sha256", "a" * 64, "snapshot"),
                                    ("runtime_sha256", "a" * 64, "runtime_digest"),
                                    ("profile_sha256", "a" * 64, "profile_digest")):
            with self.subTest(field=field):
                old, snapshot[field] = snapshot[field], other
                self.reject(check)
                snapshot[field] = old
        self.reject("manifest_digest", manifest=self.manifest, manifest_sha256="0" * 64)
        for func, target in ((check_v2.oracle, self.root), (migrate_v2.migrate, self.db)):
            with self.assertRaisesRegex(Rejected, "native_manifest_required"):
                func(self.path, digest(self.path), target)
            with self.assertRaisesRegex(Rejected, "ledger_digest"):
                func(self.path, "a" * 64, target, **self.options_with_ledger_hash("a" * 64))
        snapshot["ledger_sha256"] = digest(self.path)
        entry = self.folder / "pending.json"
        entry.write_text("{}")
        self.reject("pending")
        entry.unlink()
        for path, check in ((self.folder / "user-profile.md", "profile"),
                            (self.folder / "runtime.json", "runtime"),
                            (next((self.folder / "change-history").iterdir()), "history")):
            with self.subTest(file=check):
                data = path.read_bytes()
                path.unlink()
                self.reject(check + "_unavailable")
                path.write_bytes(data + b"SECRET")
                self.reject(check + "_digest")
                path.write_bytes(data)
        self.book["ledger_id"] = "SECRET-other"
        self.update()
        self.assertEqual(self.cli()["check"], "source_identity")
        self.assertFalse(self.db.exists())

    def options_with_ledger_hash(self, digest):
        self.seal["snapshot"]["ledger_sha256"] = digest
        return self.options()

    def test_reject_missing_or_conflicting_facts(self):
        for field, bad, name in (("accounts", {"W": {}}, "account_confirmation"),
                                 ("accounts", {**self.facts["accounts"], "H": dict(role="household", owner_id=None)},
                                  "owner"), ("changes", [], "confirmation"), ("issuer_domains", {}, "issuer"),
                                 ("observations", {}, "scope_accounts"),
                                 ("observations", {"3:1": {"confirmed_cash_balance": ["W"]}}, "scope_accounts"),
                                 ("merge", {"card": "pay"}, "merge"), ("rows", {}, "work_source"),
                                 ("original_ids", {"refund": "pay"}, "refund_conflict")):
            with self.subTest(case=name):
                old, self.facts[field] = self.facts.get(field), bad
                self.reject(name)
                if old is None:
                    self.facts.pop(field)
                else:
                    self.facts[field] = old
        self.book["transactions"][1]["sources"][0]["issuer"] = "SECRET-wrong"
        self.update()
        self.reject("issuer")
        self.assertEqual(self.cli()["code"], "invalid_reference")
        self.assertFalse(self.db.exists())

    def test_missing_credential_and_wrong_row(self):
        row = self.book["transactions"][0]
        lines = row.pop("sources")
        self.update()
        self.reject("field_origin")
        fields = row.pop("field_evidence")
        self.update()
        self.reject("import_reference")
        row["field_evidence"] = fields
        row["sources"] = lines
        lines[0]["row"] += 1
        self.update()
        self.reject("row_owner")
        lines[0]["row"] -= 1
        self.book["transactions"][-1]["sources"] = lines
        self.update()
        self.reject("row_owner")

    def test_legacy_dispositions_and_bound_original(self):
        first, second, _ = self.book["imports"]
        first.pop("reconciliation")
        second["reconciliation"][0].pop("source_type")
        self.update()
        self.reject("statement_dispositions")
        first["dispositions"] = [dict(line=2, state="new", id="sale")]
        self.update()
        self.reject("statement_evidence")
        (self.root / "statements").mkdir()
        digest1 = first["file_hash"]
        self.seal["snapshot"]["statement_sha256"] = [digest1]
        original = self.root / "statements" / digest1
        original.write_text(SALE + "SECRET")
        self.reject("statement_digest")
        original.write_text(SALE)
        first["dispositions"][0]["state"] = "excluded"
        self.update()
        self.reject("statement_origin")
        first["dispositions"][0]["state"] = "new"
        self.update()
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def test_reconstruction_never_invents_dispositions_or_directions(self):
        first, second, _ = self.book["imports"]
        first.pop("reconciliation")
        second["reconciliation"][0].pop("source_type")
        self.book["transactions"][1]["sources"][0].pop("raw")
        self.update()
        error = self.cli(False, "--preflight")
        self.assertEqual(error["checks"], {"statement_dispositions": 1, "statement_evidence": 1})
        self.assertEqual(error["coverage"]["complete"], 0)
        self.assertEqual(error["coverage"]["batches"], 2)
        self.assertFalse(self.db.exists())

    def test_nested_exact_refund_and_bound_history_alias(self):
        refund = self.book["transactions"][2]
        refund.pop("related_transaction_id")
        self.update()
        self.reject("refund_original")
        refund["sources"] = [dict(provider="wechat", transaction_id="0002",
                                  raw=dict(related_transaction_id="card", amount="0.25"))]
        self.book["transactions"][0]["account"] = "old-name"
        self.update()
        self.reject("account_id")
        self.book["changes"] = [dict(id="op", revision=2, changes=[dict(collection="accounts", id="H",
            before=dict(id="H", name="old-name"), after=dict(id="H", name="home"))])]
        self.update()
        self.reject("history_binding")
        self.book["changes"][0]["revision"] = 1
        self.update()
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(want["cash"]["refund"]["original_id"], "sale")
        self.assertEqual(want["cash"]["sale"]["account_id"], "H")
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def test_unmapped_old_baseline_and_candidate_drift(self):
        original = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.facts.update(merge={}, changes=[])
        full = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(full["receipt"]["original_v2"], original["receipt"]["original_v2"])
        self.assertEqual(len(full["cash"]), len(original["cash"]) + 1)
        self.assertEqual(full["cash"]["refund"]["original_id"], "card")
        for i, drift in enumerate(("UPDATE transactions SET cents=cents+1 WHERE id='dated'",
                                   "DELETE FROM allocations WHERE tx_id='dated'; DELETE FROM transactions WHERE id='dated'")):
            self.db = self.root / f"drift{i}.db"
            self.assertTrue(self.cli()["ok"])
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.executescript(drift)
            self.assertEqual(self.cli(True)["code"], "control_mismatch")

    def test_original_platform_precision_and_protected_conflicts(self):
        sale = self.book["transactions"][0]
        sale.pop("field_evidence")
        primary = sale["sources"][0]
        secondary = dict(provider="bank", transaction_id="late",
                         raw=dict(occurred_at="2032-01-04T16:31:22+08:00", amount="3.17"))
        sale["sources"].append(secondary)
        self.facts["issuer_domains"]["sale"] = {"bank": "other"}
        self.update()
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(want["cash"]["sale"]["precision"], 3)
        self.assertEqual(want["cash"]["sale"]["at_us"] % 1000000, 125000)
        primary["raw"]["source_tz"] = "America/New_York"
        self.update()
        self.reject("source_timezone")
        primary["raw"].pop("source_tz")
        sale["sources"].append(dict(provider="wechat", transaction_id="0001",
                                    raw=dict(occurred_at="2032-01-03T12:01:03.126+08:00", amount="3.17")))
        self.update()
        self.reject("source_time_conflict")
        sale["sources"].pop()
        primary["raw"]["金额"] = "3.18"
        self.update()
        self.reject("statement_origin|statement_amount")

    def test_normalized_weak_identity_real_reimport(self):
        raw = ("occurred_at,type,amount,source_transaction_id,merchant\n"
               "2032-02-07T03:04:05.12+08:00,expense,8.50,any,kiosk\n")
        path = self.root / "normalized.csv"
        path.write_text(raw)
        key = digest(path)
        source = dict(provider="normalized", transaction_id="any", row=2, file_hash=key,
                      raw=dict(occurred_at="2032-02-07T03:04:05.12+08:00", type="expense", amount="8.50",
                               source_transaction_id="any", merchant="kiosk"))
        self.book["transactions"].append(dict(id="extra", type="expense", amount=8.5, account_id="H",
            occurred_at="2032-02-07T03:04:05+08:00", source="import", sources=[source]))
        self.book["imports"].append(dict(file_hash=key, count=1, source_total=8.5, provider="normalized",
            coverage={"min": "2032-02-07", "max": "2032-02-07"}, reconciliation=[
                dict(line=2, source_id="any", amount=8.5, day="2032-02-07", type="expense", state="new")]))
        self.update()
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])
        parsed = match.parse_statement(path, provider="normalized", options={"account_id": "H"})
        with closing(db.connect(self.db)) as conn:
            before = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            saved = conn.execute("SELECT namespace,ref FROM source_refs WHERE tx_id='extra'").fetchall()
            self.assertEqual([tuple(row) for row in saved], [("row/" + key, "2")])
            for op in ("reimport", "repeat"):
                req = dict(book_id="candidate", op_id=op, action="import", expected_revision=db.revision(conn), **parsed)
                preview = write.write(dict(req, mode="preview"), True, conn=conn)
                self.assertFalse(preview["conflicts"])
                result = write.write(dict(req, mode="confirm", result_hash=preview["result_hash"], confirm=True),
                                     False, conn=conn)
                self.assertTrue(result["saved"])
                self.assertEqual(result["dispositions"][0]["status"], "existing")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], before)


if __name__ == "__main__":
    unittest.main()
