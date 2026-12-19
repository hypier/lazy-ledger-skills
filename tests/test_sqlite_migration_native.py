"""Native, fictional v2 output. Exercise the public Python and command-line readers."""
from contextlib import closing
from copy import deepcopy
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

    def fees(self, provider):
        reference = "交易单号" if provider == "wechat" else "交易号"
        csv = self.root / (provider + ".csv")
        when = "2032-01-10T09:01:02+08:00"
        csv.write_text(f"交易时间,{reference},收/支,金额,交易对方,account_id,to_account_id\n"
                       f"{when},A001,支出,10.03,信用卡还款,H,K\n", encoding="utf-8")
        file_hash = digest(csv)
        raw = {"交易时间": when, reference: "A001", "收/支": "支出", "金额": "10.03", "交易对方": "信用卡还款",
               "account_id": "H", "to_account_id": "K"}
        pay = dict(provider=provider, file_hash=file_hash, row=2, transaction_id="A001", raw=raw)
        bank = dict(provider="bank", transaction_id="B01", row=3, file_hash="a"*64,
                    raw={"流水号": "B01", "金额": "10.00"})
        derived = dict(pay, provider="derived", transaction_id=provider + ":A001:fee")
        main = dict(id="move", account_id="H", to_account_id="K", type="transfer", amount=10,
                    payment_channel=provider, sources=[pay, bank], source="import", occurred_at=when)
        charge = dict(id="fee", account_id="H", type="expense", category="手续费", note="还款手续费",
                      amount="0.03", sources=[derived], source="import", occurred_at=when)
        self.book.update(transactions=[main, charge], accounts=[dict(id="H", name="home", type="bank"),
            dict(id="K", name="other", type="credit")], imports=[dict(file_hash=file_hash, provider=provider,
            count=1, source_total="10.03", coverage={"min": when, "max": when}, reconciliation=[
                dict(row=2, transaction_id="A001", state="new", amount="10.03", type="transfer")])])
        self.facts.clear()
        self.facts.update(issuer_domains={"move": {"bank": "issuer1"}})
        shard = self.folder / "change-history" / "temporary"
        key = save(shard, dict(id="created", revision=1, changes=[
            dict(id=r["id"], collection="transactions", before=None, after=r) for r in (main, charge)]))
        shard.rename(shard.with_name(key + ".json"))
        self.book["changes"] = dict(storage="sha256-json-v1", files=[key])
        self.update()
        return csv

    def test_fee_proof_and_gross_statement_replay(self):
        for provider in ("wechat", "alipay"):
            csv = self.fees(provider)
            self.db = self.root / (provider + ".db")
            ready = self.cli(False, "--preflight")
            self.assertTrue(ready["ok"], ready)
            self.assertEqual(ready["coverage"]["derived_fees"], 1)
            expected = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
            receipt = expected["receipt"]
            self.assertEqual(receipt["original_v2"]["accounts"], {"H": -1003, "K": 1000})
            self.assertEqual(receipt["original_v2"]["rows"], 2)
            self.assertEqual(receipt["original_v2"]["months"]["2032-01"]["totals"]["expense"], 3)
            self.assertEqual(receipt["imports"][0]["total_cents"], 1003)
            self.assertEqual(receipt["derived_fees"][0]["derived_ref"], provider + ":A001:fee")
            self.assertEqual(expected["refs"]["row/" + digest(csv), "2"], "move")
            self.assertNotIn("fee", expected["refs"].values())
            self.assertTrue(self.cli()["ok"])
            self.assertTrue(self.cli(True)["ok"])
            parsed = match.parse_statement(csv, provider=provider, options={"account_id": "H", "to_account_id": "K"})
            with closing(db.connect(self.db)) as conn:
                for attempt in ("replay", "retry"):
                    result = write.write(dict(book_id="candidate", op_id=attempt, action="import", expected_revision=1,
                                              mode="preview", **parsed), True, conn=conn)
                    self.assertEqual(result["conflicts"][0]["code"], "source_conflict", result)
                    self.assertEqual(conn.execute("SELECT count(*) FROM transactions").fetchone()[0], 2)
                    self.assertEqual(db.revision(conn), 1)

    def test_fee_rejects_unproven_or_colliding_physical_lines(self):
        for change, check in (("prefix", "fee_identity"), ("suffix", "fee_identity"), ("wrong_platform", "fee_identity"),
                              ("unrelated", "fee_link"), ("two_strong", "row_owner"), ("op", "fee_creation"),
                              ("duplicate", "row_owner"), ("gross", "fee_total"), ("principal", "fee_principal"),
                              ("batch", "fee_disposition")):
            with self.subTest(change=change):
                self.fees("wechat")
                main, fee = self.book["transactions"]
                ev = fee["sources"][0]
                if change == "prefix":
                    ev["transaction_id"] = "wechat:XA001:fee"
                if change == "suffix":
                    ev["transaction_id"] = "wechat:A001X:fee"
                if change == "wrong_platform":
                    ev["transaction_id"] = "alipay:A001:fee"
                if change == "unrelated":
                    fee["note"] = "other"
                if change == "two_strong":
                    ev.update(provider="wechat", transaction_id="B900")
                if change == "op":
                    self.book["changes"] = []
                if change == "duplicate":
                    self.book["transactions"].append(dict(fee, id="second"))
                if change == "gross":
                    fee["amount"] = "0.04"
                if change == "principal":
                    main["sources"][1]["raw"]["金额"] = "9.99"
                if change == "batch":
                    self.book["imports"][0]["reconciliation"][0]["transaction_id"] = "B900"
                if change in ("gross", "principal"):
                    self.book["changes"] = [dict(id="op", revision=1, changes=[dict(id=r["id"], before=None,
                         after=r, collection="transactions") for r in (main, fee)])]
                self.update()
                self.reject(check)

    def test_direction_decimal_and_signed_evidence(self):
        sale = self.book["transactions"][0]
        evidence = sale["field_evidence"]
        evidence["amount"]["value"] = "3.17"
        evidence["type"]["value"] = "支出"
        self.update()
        self.assertTrue(self.cli(False, "--preflight")["ok"])
        for amount in ("3.16", "3.171", True, "NaN", "Infinity"):
            evidence["amount"]["value"] = amount
            self.update()
            self.reject("field_conflict|cents|decimal")
        evidence["amount"]["value"] = "3.17"
        evidence["type"]["value"] = "收入"
        self.update()
        self.reject("field_conflict")
        evidence["type"]["value"] = "支出"
        source = sale["sources"][0]
        source["raw"]["金额"] = "-3.17"
        self.update()
        self.reject("statement_sign")
        fmt = dict(provider="wechat", negative="income")
        self.facts["amount_formats"] = {source["file_hash"]: fmt}
        self.reject("statement_sign")
        fmt["negative"] = "expense"
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def test_account_labels_do_not_assign_an_owner_from_transactions(self):
        self.fees("wechat")
        account = self.book["accounts"][0]
        account["x_member"] = "label"
        self.book["transactions"][1]["x_member"] = "other"
        self.update()
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertIsNone(want["accounts"]["H"]["owner_id"])
        self.assertEqual(want["receipt"]["original_v2"]["account_labels"]["H"], {"x_member": "label"})
        self.facts.update(members={"M": "label", "X": "label"})
        self.reject("owner_ambiguous")
        self.facts.update(members={"M": "label", "X": "other"}, member_ids={"other": "X"})
        account["owner_id"] = "X"
        self.update()
        self.reject("owner")
        account["owner_id"] = "M"
        self.update()
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(want["accounts"]["H"]["owner_id"], "M")
        self.assertEqual(want["parts"]["fee", "main"].member, "X")
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def test_two_verified_corrections_preserve_original_and_final_amounts(self):
        sale = self.book["transactions"][0]
        original = sale["sources"][0]["raw"]
        original.update(account_id="W", 金额="3.15")
        batch = self.book["imports"][0]
        batch["source_total"] = "3.15"
        batch["reconciliation"][0].update(amount="3.15", account_id="W")
        self.book["accounts"].append(dict(id="Y", name="prior", type="credit"))
        self.facts["accounts"]["Y"] = dict(owner_id=None, role="household")
        sale.update(amount=3.15, account_id="W")
        self.book["changes"] = []
        self.book["revision"] = self.seal["snapshot"]["revision"] = 3
        with baseline(self.root):
            from ledger_core.services.proposals import mark_corrections
            for revision, value, account in [(2, 3.16, "Y"), (3, 3.17, "H")]:
                before = deepcopy(sale)
                sale.update(amount=value, account_id=account)
                mark_corrections(before, sale, {"reason": "verified"})
                self.book["changes"].append(dict(id="operation" + str(revision), revision=revision,
                    changes=[dict(id="sale", collection="transactions", before=before, after=deepcopy(sale))]))
        self.update()
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(want["cash"]["sale"]["cents"], 317)
        self.assertEqual(want["cash"]["sale"]["account_id"], "H")
        self.assertEqual(want["receipt"]["imports"][0]["total_cents"], 315)
        self.assertEqual(want["receipt"]["coverage"]["historical_lines"], 1)
        whole = deepcopy(self.book["changes"])
        for what in ("gap", "order", "field", "other", "end"):
            events = self.book["changes"]
            if what == "gap":
                events[1]["changes"][0]["before"]["account_id"] = "W"
            elif what == "field":
                events[0]["changes"][0]["after"]["field_evidence"]["account_id"]["field"] = "to_account_id"
            elif what == "order":
                events[0]["revision"] = 3
            elif what == "other":
                events[0]["changes"][0]["before"]["id"] = "fee"
            else:
                events[1]["changes"][0]["after"]["amount"] = 3.18
            self.update()
            self.reject("correction_")
            self.book["changes"] = deepcopy(whole)
        self.shards(list(reversed(whole)))
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def legacy_link(self):
        """The fee-free imported platform debit already absorbed an older card record."""
        main, deleted = self.book["transactions"][:2]
        self.facts.update(merge={}, changes=[], issuer_domains={"sale": {"credit": "issuer1"}})
        self.book["revision"] = self.seal["snapshot"]["revision"] = 3
        self.book["transactions"].pop(1)
        self.book["transactions"][1]["related_transaction_id"] = "sale"
        # The archived original card amount is one cent higher.
        deleted["amount"] = 3.18
        deleted["sources"][0]["raw"]["入账金额"] = "3.18"
        batch = self.book["imports"][1]
        card_hash = sha256(CARD.replace("3.17", "3.18").encode()).hexdigest()
        deleted["sources"][0]["file_hash"] = batch["file_hash"] = card_hash
        batch["source_total"] = batch["reconciliation"][0]["amount"] = 3.18
        batch["reconciliation"][0]["id"] = "card"
        before = deepcopy(main)
        main["sources"].append(deepcopy(deleted["sources"][0]))
        after = deepcopy(main)
        main["note"] = "later"
        return [dict(id="join", revision=2, changes=[
                    dict(collection="transactions", id="card", before=deleted, after=None),
                    dict(collection="transactions", id="sale", before=before, after=after)]),
                dict(id="edit", revision=3, changes=[dict(collection="transactions", id="sale",
                     before=deepcopy(after), after=deepcopy(main))])]

    def shards(self, events):
        keys = []
        for event in events:
            path = self.folder / "change-history" / "temp"
            key = save(path, event)
            path.rename(path.with_name(key + ".json"))
            keys.append(key)
        self.book["changes"] = dict(storage="sha256-json-v1", files=keys)
        self.update()

    def test_completed_historical_link_is_not_applied_again(self):
        self.shards(self.legacy_link())
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        receipt = want["receipt"]
        self.assertEqual(receipt["original_v2"]["rows"], 5)
        self.assertEqual(receipt["original_v2"]["accounts"]["H"], 11108)
        self.assertEqual(receipt["original_v2"]["months"]["2032-01"]["totals"]["expense"], 317)
        self.assertEqual(receipt["imports"][1]["total_cents"], 318)
        self.assertEqual(receipt["historical_links"][0]["deleted_id"], "card")
        self.assertEqual(want["cash"]["sale"]["cents"], 317)
        self.assertNotIn("card", want["cash"])
        self.assertEqual(want["refs"]["credit/issuer1", "0001"], "sale")
        self.assertTrue(self.cli(False, "--preflight")["ok"])
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])
        path = self.root / "replay.csv"
        path.write_text(CARD.replace("3.17", "3.18"))
        parsed = match.parse_statement(path, provider="credit", options=dict(account_id="H", issuer="issuer1"))
        with closing(db.connect(self.db)) as conn:
            for op in ("reimport", "repeat"):
                preview = write.write(dict(book_id="candidate", action="import", mode="preview",
                    op_id=op, expected_revision=1, **parsed), True, conn=conn)
                self.assertEqual(preview["conflicts"][0]["code"], "source_conflict")
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 5)
                self.assertEqual(db.revision(conn), 1)

    def test_history_link_is_exact_and_continuous(self):
        events = self.legacy_link()
        base = deepcopy(self.book)
        for bad in ("cent", "source", "different_event", "gap", "live", "duplicate", "unsupported"):
            with self.subTest(case=bad):
                self.book = deepcopy(base)
                tests = deepcopy(events)
                first, second = tests[0]["changes"]
                if bad == "cent":
                    first["before"]["amount"] = 3.19
                if bad == "source":
                    first["before"]["sources"][0]["raw"]["交易说明"] = "altered"
                if bad == "different_event":
                    tests.insert(0, dict(id="separate", revision=1, changes=[tests[0]["changes"].pop(0)]))
                if bad == "gap":
                    tests[1]["changes"][0]["before"]["note"] = "gap"
                if bad == "live":
                    self.book["transactions"].append(first["before"])
                if bad == "duplicate":
                    self.book["transactions"][-1]["sources"] = first["before"]["sources"]
                if bad == "unsupported":
                    for r in (second["before"], second["after"], tests[1]["changes"][0]["before"],
                              tests[1]["changes"][0]["after"], self.book["transactions"][0]):
                        r["sources"][0]["raw"].pop("金额")
                self.shards(tests)
                self.reject("statement_amount|historical_link|row_owner")

    def batch_links(self):
        events = self.legacy_link()
        changes = events[0]["changes"]
        changes[1]["after"]["sources"].reverse()
        changes[1]["after"]["note"] = "joined"
        events[1]["changes"][0]["before"] = deepcopy(changes[1]["after"])
        self.book["transactions"][0]["sources"].reverse()
        events[1]["changes"][0]["after"] = deepcopy(self.book["transactions"][0])
        self.facts.pop("observations")
        for n in (2, 3):
            deleted = deepcopy(changes[0]["before"])
            source, = deleted["sources"]
            deleted["id"] = "card" + str(n)
            source.update(transaction_id=str(n), file_hash=str(n) * 64)
            source["raw"]["交易号"] = str(n)
            batch = deepcopy(self.book["imports"][1])
            batch.update(id="batch" + str(n), file_hash=source["file_hash"])
            batch["reconciliation"][0].update(id=deleted["id"], source_id=str(n))
            self.book["imports"].append(batch)
            changes.append(dict(collection="transactions", id=deleted["id"], before=deleted, after=None))
            if n == 2:
                before = deepcopy(changes[1]["before"])
                before.update(id="sale2", field_evidence={})
                before["sources"][0].update(file_hash="b"*64, transaction_id="separate")
                before["sources"][0]["raw"]["交易单号"] = "separate"
                after = dict(before, sources=[source, *before["sources"]], note="attached")
                self.facts["issuer_domains"]["sale2"] = {"credit": "issuer1"}
                changes.append(dict(collection="transactions", id="sale2", before=before, after=after))
                self.book["transactions"].append(deepcopy(after))
        self.facts["observations"] = {"3:1": {"confirmed_cash_balance": ["H"]}}
        return events

    def test_batch_deletion_maps_each_original_source_exactly_once(self):
        self.shards(self.batch_links())
        ready = self.cli(False, "--preflight")
        self.assertTrue(ready["ok"], ready)
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        receipt = want["receipt"]
        self.assertEqual(len(want["cash"]), 6)
        self.assertEqual(receipt["original_v2"]["accounts"]["H"], 10791)
        self.assertEqual(receipt["original_v2"]["months"]["2032-01"]["totals"]["expense"], 634)
        self.assertEqual([r["total_cents"] for r in receipt["imports"]], [317, 318, 318, 318])
        self.assertEqual({r["deleted_id"]: r["survivor"] for r in receipt["historical_links"]},
                         {"card": "sale", "card2": "sale2"})
        self.assertEqual([r["deleted_id"] for r in receipt["historical_deletions"]], ["card3"])
        self.assertEqual(want["refs"]["credit/issuer1", "2"], "sale2")
        self.assertNotIn(("row/" + "3"*64, "2"), want["refs"])
        self.assertNotIn("card3", receipt["id_map"])
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def test_historical_deletion_blocks_original_and_confirmed_issuer_reexport(self):
        events = self.batch_links()
        original = CARD.replace("3.17", "3.18").replace("0001", "3").encode()
        fingerprint = sha256(original).hexdigest()
        old = events[0]["changes"][-1]["before"]
        old["sources"][0]["file_hash"] = self.book["imports"][-1]["file_hash"] = fingerprint
        self.shards(events)
        self.facts["issuer_domains"]["card3"] = {"credit": "issuer1"}
        migrate_v2.migrate(self.path, digest(self.path), self.db, **self.options())
        result = check_v2.verify(self.path, digest(self.path), self.db, self.root, **self.options())
        self.assertTrue(result["ok"])
        path = self.root / "repeat.csv"
        with closing(db.connect(self.db, readonly=True)) as conn:
            for raw, issuer, blocked in ((original, "issuer2", True), (original + b"\n", "issuer1", True),
                                         (original + b"\n", "issuer2", False)):
                path.write_bytes(raw)
                parsed = match.parse_statement(path, provider="credit", options=dict(account_id="H", issuer=issuer))
                preview = write.write(dict(book_id="candidate", action="import", mode="preview",
                    op_id="again", expected_revision=1, **parsed), True, conn=conn)
                if blocked:
                    self.assertEqual(preview["conflicts"], [dict(code="deleted_match", row=2, tx_id="card3",
                                                                  blocking_op_ids=["init"])])
                    self.assertIsNone(preview["result_hash"])
                else:
                    self.assertEqual(preview["conflicts"], [])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 6)

    def test_deleted_issuer_requires_matching_evidence_and_a_known_target(self):
        events = self.batch_links()
        old = events[0]["changes"][-1]["before"]
        old["sources"][0]["issuer"] = "issuer1"
        self.shards(events)
        self.facts["issuer_domains"]["unknown"] = {"credit": "issuer1"}
        self.reject("confirmation_target")
        del self.facts["issuer_domains"]["unknown"]
        self.facts["issuer_domains"]["card3"] = {"credit": "other"}
        self.reject("issuer")
        self.facts["issuer_domains"]["card3"] = {"bank": "issuer1"}
        self.reject("issuer_target")

    def test_deleted_independent_sources_survive_migration_and_block_reimport(self):
        events = self.batch_links()
        old = events[0]["changes"][-1]["before"]
        data = SALE.replace("3.17", "3.18").replace("0001", "WX-extra").replace("2032-01-03", "2032-01-04")
        file_hash = sha256(data.encode()).hexdigest()
        fields, values = data.splitlines()
        old["sources"].extend([
            dict(provider="wechat", file_hash=file_hash, row=2, transaction_id="WX-extra",
                 raw=dict(zip(fields.split(","), values.split(",")))),
            dict(provider="bank", file_hash="f" * 64,
                 raw=dict(bank_statement_ref="B-extra", type="expense", amount="-3.18")),
            dict(provider="normalized", file_hash="e" * 64, row=7),
        ])
        old["alipay_transaction_id"] = "A-extra"
        self.facts["amount_formats"] = {"f" * 64: dict(provider="bank", negative="expense")}
        self.facts["issuer_domains"]["card3"] = {"bank": "issuer2", "credit": "issuer1"}
        self.shards(events)
        migrate_v2.migrate(self.path, digest(self.path), self.db, **self.options())
        self.assertTrue(check_v2.verify(self.path, digest(self.path), self.db, self.root, **self.options())["ok"])
        path = self.root / "repeat.csv"
        with closing(db.connect(self.db, readonly=True)) as conn:
            receipt = json.loads(conn.execute("SELECT receipt FROM operations WHERE action='init'").fetchone()[0])
            self.assertEqual(len(receipt["imports"]), 4)
            self.assertEqual(receipt["coverage"]["historical_deletions"], 5)
            self.assertEqual(receipt["coverage"]["unbatched_deletions"], 4)
            extra = {r["provider"]: r for r in receipt["historical_deletions"] if r.get("unbatched")}
            self.assertEqual(extra["wechat"]["file_hash"], file_hash)
            self.assertEqual(extra["wechat"]["row"], 2)
            self.assertIsNone(extra["bank"]["row"])
            self.assertEqual(extra["bank"]["issuer"], "issuer2")
            self.assertEqual(extra["bank"]["transaction_id"], "B-extra")
            self.assertIsNone(extra["alipay"]["file_hash"])
            self.assertIsNone(extra["alipay"]["row"])
            for raw, provider, options in (
                    (data, "wechat", {}), (data + "\n", "wechat", {}),
                    ("交易日期,摘要,支出金额,收入金额,流水号\n2032-01-04,消费,3.18,,B-extra\n", "bank", {"issuer": "issuer2"}),
                    ("交易创建时间,交易号,收/支,金额\n2032-01-04,A-extra,支出,3.18\n", "alipay", {})):
                with self.subTest(provider=provider):
                    path.write_text(raw, encoding="utf-8")
                    packet = match.parse_statement(path, provider=provider, options=dict(account_id="H", **options))
                    result = write.write(dict(book_id="candidate", op_id="again", expected_revision=1,
                                             action="import", mode="preview", **packet), True, conn=conn)
                    self.assertEqual(result["conflicts"], [dict(code="deleted_match", row=2, tx_id="card3",
                                                                 blocking_op_ids=["init"])])
                    self.assertIsNone(result["result_hash"])
            self.assertEqual(conn.execute("SELECT count(*) FROM transactions").fetchone()[0], 6)

    def test_unbatched_deletion_checks_identity_amount_and_live_owners(self):
        events = self.batch_links()
        old = events[0]["changes"][-1]["before"]
        old["sources"].append(dict(provider="wechat", transaction_id="extra"))
        for fields, check in (
                (dict(raw=dict(amount="3.19")), "historical_link"),
                (dict(raw={"交易单号": "different"}), "historical_deletion"),
                (dict(row=7), "row_reference"),
                (dict(file_hash="bad", row=2), "row_reference"),
                (dict(transaction_id="0001"), "historical_deletion"),
                (dict(file_hash="b" * 64, row=2), "row_owner")):
            with self.subTest(check=check):
                old["sources"][-1] = dict({"provider": "wechat", "transaction_id": "extra"}, **fields)
                self.shards(events)
                self.reject(check)

    def test_batch_deletion_cannot_hide_collisions_or_unrelated_updates(self):
        good = self.batch_links()
        base = deepcopy(self.book)
        for case in ("two_deleted", "two_surviving", "unmatched", "cent", "gap", "link", "amount", "control"):
            with self.subTest(case=case):
                self.book = deepcopy(base)
                events = deepcopy(good)
                deleted, update, other, second, independent = events[0]["changes"]
                if case == "two_deleted":
                    other["before"]["sources"] = deleted["before"]["sources"]
                elif case == "two_surviving":
                    second["after"]["sources"].append(deleted["before"]["sources"][0])
                    self.book["transactions"][-1] = deepcopy(second["after"])
                elif case == "unmatched":
                    deleted["before"]["sources"][0]["raw"]["交易说明"] = "other"
                elif case == "cent":
                    independent["before"]["amount"] = 3.19
                elif case == "gap":
                    events[1]["changes"][0]["before"]["note"] = "gap"
                elif case == "link":
                    second["before"]["related_transaction_id"] = "other"
                elif case == "amount":
                    update["before"]["amount"] = 3.16
                else:
                    self.book["imports"][-1]["source_total"] = 3.19
                self.shards(events)
                self.reject("historical_|statement_|source_totals|row_owner")

    def test_withdrawal_fee_exact_tokens_and_independent_posting(self):
        self.fees("wechat")
        main, fee = self.book["transactions"]
        bank = main["sources"][1]
        bank["raw"] = {"支出金额": "10.00", "交易时间": "2032-01-11"}
        fee["sources"][0]["transaction_id"] = "wechat:withdrawal-fee:A001"
        def seal():
            self.shards([dict(id="pair", revision=1, changes=[dict(id=r["id"], collection="transactions",
                         before=None, after=r) for r in (main, fee)])])
        seal()
        self.facts["issuer_domains"].clear()
        self.reject("issuer")
        self.facts["issuer_domains"]["move"] = {"bank": "issuer1"}
        for serial in ("wechat:withdrawal-fee:A0011", "wechat:withdrawal-fee:XA001", "wechat:other:A001"):
            fee["sources"][0]["transaction_id"] = serial
            seal()
            self.reject("fee_identity")
        fee["sources"][0]["transaction_id"] = "wechat:withdrawal-fee:A001"
        bank["raw"]["流水号"] = "different"
        seal()
        self.reject("fee_principal|source_id")
        del bank["raw"]["流水号"]
        seal()
        self.assertTrue(self.cli(False, "--preflight")["ok"])
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertEqual(want["cash"]["fee"]["cents"], 3)
        self.assertEqual(want["refs"]["bank/issuer1", "B01"], "move")
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

    def test_ledger_correction_to_exact_original_time_and_former_account(self):
        sale = self.book["transactions"][0]
        old = dict(id="former", name="prior", type="credit")
        sale["sources"][0]["raw"]["account_id"] = "former"
        self.book["imports"][0]["reconciliation"][0]["account_id"] = "former"
        before = dict(sale, account_id="former", occurred_at="2032-01-02T12:01:03+08:00")
        sale["occurred_at"] = "2032-01-03T12:01:03.125+08:00"
        with baseline(self.root):
            from ledger_core.services.proposals import mark_corrections
            mark_corrections(before, sale, {"reason": "original"})
        self.book["revision"] = self.seal["snapshot"]["revision"] = 4
        def event(n, collection, key, a, b):
            return dict(id="op"+str(n), revision=n, changes=[dict(collection=collection, id=key, before=a, after=b)])
        events = [event(4, "accounts", "former", old, None), event(2, "transactions", "sale", before, sale),
                  event(1, "accounts", "former", None, old)]
        for bad in ("too_early", "wrong_id", "wrong_before", "no_deletion", "unproven"):
            broken = deepcopy(events)
            if bad == "too_early":
                broken[1]["revision"] = 0
            if bad == "wrong_id":
                broken[0]["changes"][0]["before"] = dict(old, id="other")
            if bad == "wrong_before":
                broken[0]["changes"][0]["before"] = dict(old, name="unverified")
            if bad == "no_deletion":
                broken.pop(0)
            if bad == "unproven":
                broken[1]["changes"][0]["before"]["occurred_at"] = "2032-01-01"
            self.shards(broken)
            self.reject("correction_|history_binding")
        self.shards(events)
        want = check_v2.oracle(self.path, digest(self.path), self.root, **self.options())
        self.assertNotIn("former", want["accounts"])
        self.assertEqual(want["cash"]["sale"]["account_id"], "H")
        self.assertEqual(want["cash"]["sale"]["precision"], 3)
        self.assertEqual(want["cash"]["sale"]["at_us"] % 1000000, 125000)
        self.assertTrue(self.cli()["ok"])
        self.assertTrue(self.cli(True)["ok"])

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
