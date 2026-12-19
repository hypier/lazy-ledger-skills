"""Disk-only synthetic contract tests for A, before the B and C integration."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ledger_core
from ledger_core import backup, db, write


class MatchFixture:
    @staticmethod
    def normalize(item, *, tz):
        assert tz == "Asia/Shanghai"
        return dict(item, cents=int(Decimal(item["amount"]) * 100), precision=-2, at_us=None,
                    day=item["occurred_at"], refs=item.get("refs", []))

    @staticmethod
    def match(row, candidates):
        for candidate in candidates:
            if any(ref in candidate["refs"] for ref in row["refs"]) or row.get("link_to") == candidate["id"]:
                status = "existing" if row["cents"] == candidate["cents"] else "conflict"
                if status == "existing" and row.get("link_to"):
                    status = "link"
                return dict(status=status, target_id=candidate["id"], reason="source_conflict",
                            candidate_ids=[candidate["id"]])
        if not row["refs"] and candidates and not row.get("distinct_from"):
            return dict(status="conflict", candidate_ids=[c["id"] for c in candidates], reason="likely_duplicate")
        return dict(status="new", target_id=None, candidate_ids=[], reason="fixture")

    @staticmethod
    def link_patch(row, target):
        result = dict(refs=target["refs"] + row["refs"])
        if row.get("channel"):
            result["channel"] = row["channel"]
        return result


class FundsFixture:
    @staticmethod
    def validate(snapshot):
        for tx in snapshot["transactions"]:
            parts = [a for a in snapshot["allocations"] if a["tx_id"] == tx["id"]]
            if sum(a["cents"] for a in parts) != tx["cents"]:
                raise ValueError("invalid_allocation", {"tx_id": tx["id"], "private": "omit"})

    @staticmethod
    def effects(snapshot):
        # Only the synthetic fixtures below, no production accounting code.
        balances = {a["id"]: a["opening_cents"] for a in snapshot["accounts"]}
        for tx in snapshot["transactions"]:
            if tx["account_id"]:
                sign = -1 if tx["kind"] in ("expense", "transfer") else 1
                balances[tx["account_id"]] += sign * tx["cents"]
            if tx["to_account_id"]:
                balances[tx["to_account_id"]] += tx["cents"]
        totals = {}
        members = {}
        for a in snapshot["allocations"]:
            totals[a["kind"]] = totals.get(a["kind"], 0) + a["cents"]
            if a["member_id"]:
                members.setdefault(a["member_id"], {"expense": 0})["expense"] += a["cents"]
        return dict(balances=balances, allocations=totals, stats=dict(members=members, expense=totals.get("expense", 0)))


def sample(ref="001", **overrides):
    return {**dict(kind="expense", amount="3.17", account_id="H", occurred_at="2032-11-01",
                   date_only=True, refs=[dict(namespace="test", ref=ref)]), **overrides}


class Core(unittest.TestCase):
    def setUp(self):
        fixtures = patch.multiple(ledger_core, create=True, funds=FundsFixture, match=MatchFixture)
        fixtures.start()
        self.addCleanup(fixtures.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.backups = self.root / "backups"
        self.backups.mkdir()
        self.path = self.root / "local ?#.db"
        self.assertEqual(db.initialize(self.path, book_id="demo"), 0)
        self.conn = db.connect(self.path)
        self.addCleanup(self.conn.close)
        self.direct("accounts", "account", [dict(id=i, type="cash", name=i, default=i == "H")
                                             for i in ("H", "K")])

    def request(self, op, action="record", items=None, **fields):
        req = dict(book_id="demo", expected_revision=db.revision(self.conn), op_id=op, action=action, **fields)
        if items is not None:
            req["items"] = items
        return req

    def direct(self, *args, **kwargs):
        req = self.request(*args, **kwargs)
        result = write.write(dict(req, mode="direct"), False, conn=self.conn, allow_direct=True)
        self.assertTrue(result["saved"], result)
        return result

    def preview(self, *args, **kwargs):
        return write.write(dict(self.request(*args, **kwargs), mode="preview"), True, conn=self.conn)

    def confirmed(self, *args, **kwargs):
        req = self.request(*args, **kwargs)
        preview = self.preview(*args, **kwargs)
        self.assertEqual(preview["conflicts"], [])
        return dict(req, mode="confirm", confirm=True, result_hash=preview["result_hash"])

    def save(self, *args, **kwargs):
        result = write.write(self.confirmed(*args, **kwargs), False, conn=self.conn)
        self.assertTrue(result["saved"], result)
        return result

    def undo(self, op):
        return self.save("undo-" + op, "undo", target_op_id=op)

    def code(self, result):
        self.assertFalse(result["saved"])
        self.assertIsNone(result["result_hash"])
        return result["conflicts"][0]["code"]

    def test_exact_modes_hash_replay_and_readonly_preview(self):
        conn = self.conn
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(len(db.columns(conn)), 9)
        req = self.request("p", items=[sample()])
        direct = dict(req, mode="direct")
        for bad in (req, direct, dict(req, mode="preview"), dict(req, mode="confirm", confirm=False)):
            self.assertIn(self.code(write.write(bad, False, conn=conn)), ("invalid_mode", "confirmation_required"))
        before = conn.total_changes
        with closing(db.connect(self.path, readonly=True)) as ro:
            preview = write.write(dict(req, mode="preview"), True, conn=ro)
            self.assertEqual(preview["balance_delta"]["H"], -317)
            self.assertEqual(self.code(write.write(direct, False, conn=ro, allow_direct=True)), "read_only")
        confirm = dict(req, mode="confirm", confirm=True)
        self.assertEqual(self.code(write.write(confirm, False, conn=conn)), "result_hash_required")
        confirm.update(result_hash=preview["result_hash"])
        for changed in (dict(confirm, result_hash="bad"), dict(confirm, items=[sample(note="change")])):
            self.assertEqual(self.code(write.write(changed, False, conn=conn)), "result_mismatch")
        self.assertEqual(conn.total_changes, before)
        result = write.write(confirm, False, conn=conn)
        self.assertTrue(result["saved"], result)
        self.assertEqual(result["rows"], preview["rows"])
        self.assertTrue(write.write(confirm, False, conn=conn)["replayed"])
        self.assertEqual(self.code(self.preview("p", items=[sample()])), "op_id_conflict")
        self.assertEqual(self.code(write.write(dict(confirm, result_hash="x"), False, conn=conn)), "op_id_conflict")
        self.assertEqual(db.revision(conn), 2)

    def test_two_connections_and_bad_batch(self):
        confirmed = [self.confirmed(i, items=[sample(i)]) for i in ("a", "b")]
        barrier = threading.Barrier(2)

        def save(req):
            with closing(db.connect(self.path)) as c:
                barrier.wait(timeout=5)
                return write.write(req, False, conn=c)

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(save, confirmed))
        self.assertEqual(sum(r["saved"] for r in results), 1)
        self.assertEqual([self.code(r) for r in results if not r["saved"]], ["stale_revision"])
        for bad in ("1.001", "0", 1.0, "1e6", "99999999999999999.00"):
            self.assertEqual(self.code(self.preview("x", items=[sample("3"), sample("4", amount=bad)])), "invalid_amount")
        bad = sample("bad", allocations=[dict(part="p", kind="expense", cents=316)])
        result = self.preview("x", items=[sample("3"), bad])
        self.assertEqual(self.code(result), "invalid_allocation")
        self.assertNotIn("private", result["conflicts"][0])
        self.assertEqual(db.revision(self.conn), 2)

    def test_atomic_log_failure_and_process_loss_before_and_after_commit(self):
        req = self.confirmed("crash", items=[sample()])
        with patch.object(write, "_log", side_effect=sqlite3.OperationalError()):
            self.assertFalse(write.write(req, False, conn=self.conn)["saved"])
        self.assertFalse(self.conn.in_transaction)
        script = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from test_sqlite_core import MatchFixture, FundsFixture, ledger_core, db, write
ledger_core.match, ledger_core.funds = MatchFixture, FundsFixture
c = db.connect(sys.argv[2])
if sys.argv[3] == 'before':
    write._log = lambda *a: os._exit(71)
r = write.write(json.loads(sys.argv[4]), False, conn=c)
os._exit(72 if r['saved'] else 1)
"""
        self.conn.close()
        for phase, code in (("before", 71), ("after", 72)):
            args = [sys.executable, "-I", "-B", "-c", script, str(Path(__file__).parent),
                    str(self.path), phase, json.dumps(req)]
            self.assertEqual(subprocess.run(args, timeout=10).returncode, code)
            with closing(db.connect(self.path)) as c:
                self.assertEqual(db.revision(c), 1 + (phase == "after"))
                self.assertEqual(c.execute("SELECT count(*) FROM transactions").fetchone()[0], phase == "after")
                db.check_integrity(c)
                if phase == "after":
                    self.assertTrue(write.write(req, False, conn=c)["replayed"])

    def test_import_controls_delete_and_dependency_undo(self):
        rows = [sample(str(i), amount="1.00", row=i) for i in range(1, 101)]
        fields = dict(file_hash="f" * 64, controls=dict(count=100, expense_cents=10000))
        bad = self.preview("batch", "import", rows, file_hash=fields["file_hash"], controls=dict(count=99))
        self.assertEqual(self.code(bad), "control_mismatch")
        req = self.confirmed("batch", "import", rows, **fields)
        result = write.write(req, False, conn=self.conn)
        self.assertEqual(result["balance_delta"]["H"], -10000)
        tx = result["rows"][38]["id"]
        delete = self.confirmed("drop", "delete", tx_id=tx)
        result = write.write(delete, False, conn=self.conn)
        self.assertEqual(result["balance_delta"]["H"], 100)
        self.assertEqual(write.write(req, False, conn=self.conn)["deleted_by"], ["drop"])
        self.assertTrue(write.write(delete, False, conn=self.conn)["replayed"])
        again = self.preview("again", "import", rows, **fields)
        self.assertEqual(self.code(again), "deleted_match")
        self.assertEqual(again["conflicts"][0]["row"], 39)
        blocked = self.preview("u", "undo", target_op_id="batch")
        self.assertEqual(self.code(blocked), "undo_conflict")
        self.assertEqual(blocked["conflicts"][0]["blocking_op_ids"], ["drop"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM transactions").fetchone()[0], 99)
        self.assertEqual(self.undo("drop")["balance_delta"]["H"], -100)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM transactions").fetchone()[0], 100)
        self.assertEqual(self.undo("batch")["balance_delta"]["H"], 10000)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM transactions").fetchone()[0], 0)
        self.roundtrip()

    def test_deleted_ref_occupied_never_overwrites(self):
        tx = self.direct("a", items=[sample()])["rows"][0]["id"]
        self.save("d", "delete", tx_id=tx)
        other = self.direct("b", items=[sample("other", amount="8.00")])["rows"][0]["id"]
        self.conn.execute("INSERT INTO source_refs VALUES ('test','001',?)", (other,))
        self.assertEqual(self.code(self.preview("u", "undo", target_op_id="d")), "undo_conflict")
        self.assertEqual(self.conn.execute("SELECT id FROM transactions").fetchone()[0], other)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM allocations").fetchone()[0], 1)

    def test_link_edit_field_images_and_undo(self):
        tx = self.direct("a", items=[sample()])["rows"][0]["id"]
        self.direct("b", "link", [dict(tx_id=tx, refs=[dict(namespace="card", ref="010")])])
        self.direct("c", "edit", [dict(tx_id=tx, note="keep")])
        self.direct("d", "edit", [dict(tx_id=tx, category="demo")])
        self.undo("c")
        self.undo("b")
        row = self.conn.execute("SELECT note,category FROM transactions").fetchone()
        self.assertEqual(tuple(row), (None, "demo"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM source_refs").fetchone()[0], 1)
        self.assertEqual(self.code(self.preview("u", "undo", target_op_id="a")), "undo_conflict")
        self.undo("d")
        self.undo("a")
        self.undo("accounts")
        self.assertIsNone(self.conn.execute("SELECT default_account_id FROM meta").fetchone()[0])
        self.roundtrip()

    def test_settings_members_transfer_budget_rule(self):
        self.direct("setup", "settings", [dict(members={"M1": "one", "M2": "two"})])
        parts = [dict(part="1", member_id="M1", kind="expense", cents=200),
                 dict(part="2", member_id="M2", kind="expense", cents=117)]
        result = self.direct("buy", items=[sample(allocations=parts)])
        self.assertEqual(result["stats_delta"]["members"]["M2"]["expense"], 117)
        self.assertEqual(self.code(self.preview("u", "undo", target_op_id="setup")), "dependency_exists")
        result = self.direct("move", items=[sample("t", kind="transfer", to_account_id="K", amount="1")])
        self.assertEqual(result["balance_delta"], {"K": 100, "H": -100})
        self.direct("limit", "budget", [dict(month="2032-11", amount="150")])
        rule = dict(match_key="coffee", aliases=["Cafe"], category="meal", fixed_cents=125)
        self.assertEqual(self.code(self.preview("r", "rule", [rule])), "confirmation_required")
        rule.update(confirm=True)
        self.assertEqual(self.code(self.preview("r", "rule", [dict(rule, expires_on="2032-02-31")])), "invalid_time")
        self.direct("r", "rule", [rule])
        self.assertEqual(self.code(self.preview("alias", "rule", [dict(rule, match_key="Cafe")])), "invalid_reference")
        item = sample("2", merchant="Cafe")
        del item["amount"]
        self.assertEqual(self.direct("auto", items=[item])["rows"][0]["cents"], 125)
        self.save("forget", "rule", [dict(confirm=True, delete=True, match_key="coffee")])
        self.assertIsNone(self.direct("next", items=[sample("3", merchant="Cafe")])["rows"][0]["category"])
        self.roundtrip()

    def test_expiry_and_file_digest_rechecked_under_lock(self):
        self.direct("rule", "rule", [dict(match_key="shop", category="meal", expires_on="2032-11-01",
                                         confirm=True)])
        with patch.object(write, "datetime") as clock:
            clock.now.return_value.date.return_value = date(2032, 11, 1)
            request = self.confirmed("expiry", items=[sample(merchant="shop")])
            clock.now.return_value.date.return_value = date(2032, 11, 2)
            self.assertEqual(self.code(write.write(request, False, conn=self.conn)), "result_mismatch")
        items = [sample(row=5), sample("x", row=6, skip=True), dict(row=7, source_cancelled=True)]
        request = self.confirmed("file", "import", items, file_hash="1" * 64, controls={"count": 3})
        changed = dict(request, file_hash="2" * 64)
        self.assertEqual(self.code(write.write(changed, False, conn=self.conn)), "result_mismatch")
        result = write.write(request, False, conn=self.conn)
        self.assertEqual([r["status"] for r in result["dispositions"]], ["new", "skipped", "cancelled"])
        self.assertIn("expense_cents", result["unchecked"])
        self.assertEqual(result["balance_delta"]["H"], -317)

    def test_source_direction_and_cancelled_rows(self):
        items = [sample("move", row=1, kind="transfer", to_account_id="K", source_type="income"),
                 sample("cancel", row=2, source_cancelled=True, source_type="expense")]
        controls = dict(count=2, expense_cents=0, income_cents=317, transfer_cents=0, refund_cents=None)
        wrong = self.preview("bad", "import", items, file_hash="a" * 64,
                             controls=dict(controls, transfer_cents=317))
        self.assertEqual(self.code(wrong), "control_mismatch")
        result = self.direct("good", "import", items, file_hash="a" * 64, controls=controls)
        self.assertEqual(result["unchecked"], ["refund_cents"])
        self.assertEqual(result["controls"]["income_cents"], 317)
        self.assertEqual(result["balance_delta"], {"H": -317, "K": 317})
        self.assertEqual(len(result["rows"]), 1)

    def test_match_candidate_scope_and_link_patch(self):
        target = self.direct("target", items=[sample("old", occurred_at="2032-10-01")])["rows"][0]["id"]
        owner = self.direct("owner", items=[sample("owner", occurred_at="2032-09-01")])["rows"][0]["id"]
        day = self.direct("day", items=[sample("day", occurred_at="2032-11-02")])["rows"][0]["id"]
        tomb = self.direct("delete-me", items=[sample("tomb")])["rows"][0]["id"]
        self.save("d", "delete", tx_id=tomb)
        rows = [sample("batch", row=1), sample("owner", row=2, link_to=target)]
        with patch.object(MatchFixture, "match", wraps=MatchFixture.match) as matcher:
            preview = self.preview("both", "import", rows, file_hash="f" * 64, controls={})
            candidates = {t["id"]: t for t in matcher.call_args.args[1]}
            self.assertEqual(set(candidates), {target, owner, day, tomb, preview["rows"][0]["id"]})
            self.assertTrue(candidates[tomb]["deleted"])
        with patch.object(MatchFixture, "link_patch", wraps=MatchFixture.link_patch) as link:
            proof = dict(tx_id=target, channel="app", refs=[dict(namespace="app", ref="12")])
            result = self.direct("proof", "link", [proof])
            self.assertEqual(link.call_count, 1)
            self.assertEqual(result["rows"][0]["channel"], "app")
            self.assertEqual(result["rows"][0]["id"], target)
            self.assertEqual({r["ref"] for r in result["rows"][0]["refs"]}, {"old", "12"})
        original = self.undo("proof")["rows"][0]
        self.assertIsNone(original["channel"])
        self.assertEqual(original["refs"], [dict(namespace="test", ref="old")])

    def test_split_and_undo_only_change_allocations(self):
        tx = self.direct("payment", items=[sample()])["rows"][0]["id"]
        parts = [dict(part="a", kind="expense", cents=200), dict(part="b", kind="expense", cents=117)]
        split = self.direct("split", "split", [dict(tx_id=tx, allocations=parts)])
        self.assertEqual(split["balance_delta"]["H"], 0)
        self.assertEqual(len(split["rows"][0]["allocations"]), 2)
        self.direct("edit", "edit", [dict(tx_id=tx, note="preserve")])
        self.assertEqual(self.undo("split")["rows"][0]["note"], "preserve")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM allocations").fetchone()[0], 1)
        self.roundtrip()

    def test_observation_fallback(self):
        item = dict(scope_key=["account", ["H"]], observed_on="2032-11-01", cents=12300)
        self.direct("first", "reconcile", [item])
        self.direct("second", "reconcile", [dict(item, cents=12500)])
        sql = "SELECT cents FROM balance_observations ORDER BY observed_on DESC, revision DESC, seq DESC"
        self.assertEqual(self.conn.execute(sql).fetchone()[0], 12500)
        self.assertEqual(self.undo("second")["balance_delta"]["H"], 0)
        self.assertEqual(self.conn.execute(sql).fetchone()[0], 12300)
        self.assertEqual(self.code(self.preview("remove", "undo", target_op_id="accounts")), "dependency_exists")
        self.roundtrip()

    def test_closure_and_reverse_order_across_refund_reuse(self):
        incoming = sample("in", kind="income", work_source="org", excluded_from_totals=True,
                          allocations=[dict(part="c", kind="custody", cents=317)])
        source = self.direct("in", items=[incoming])["rows"][0]["id"]
        pay = dict(part="p", kind="pay", parent_tx=source, parent_part="c", cents=317)
        out = self.direct("out", items=[sample("out", occurred_at="2032-11-02")])["rows"][0]["id"]
        settle = dict(tx_id=out, work_source="org", allocations=[pay], excluded_from_totals=True)
        self.assertEqual(self.direct("pay", "settle", [settle])["balance_delta"]["H"], 0)
        for target in (source, out):
            deletion = self.preview("d", "delete", tx_id=target)
            self.assertEqual(self.code(deletion), "settlement_exists")
            self.assertIn("pay", deletion["conflicts"][0]["blocking_op_ids"])
        self.assertEqual(self.code(self.preview("split", "split", [dict(settle, tx_id=source)])),
                         "settlement_exists")
        self.assertEqual(self.code(self.preview("u", "undo", target_op_id="in")), "settlement_exists")
        refund = sample("rf", kind="refund", original_id=out, occurred_at="2032-12-01", work_source="org",
                        allocations=[dict(part="r", kind="pay_refund", parent_tx=out, parent_part="p", cents=317)],
                        excluded_from_totals=True)
        refund_id = self.direct("refund", items=[refund])["rows"][0]["id"]
        self.assertEqual(self.code(self.preview("d", "delete", tx_id=out)), "refund_exists")
        reuse = sample("more", work_source="org", excluded_from_totals=True, occurred_at="2032-12-02",
                       allocations=[pay])
        with patch.object(FundsFixture, "validate", wraps=FundsFixture.validate) as check:
            later = self.direct("reuse", items=[reuse])["rows"][0]["id"]
            self.assertEqual({tx["id"] for tx in check.call_args.args[0]["transactions"]},
                             {source, out, refund_id, later})
        refused = self.preview("u", "undo", target_op_id="refund")
        self.assertEqual(self.code(refused), "undo_conflict")
        self.assertEqual(refused["conflicts"][0]["blocking_op_ids"], ["reuse"])
        self.undo("reuse")
        self.undo("refund")
        self.assertEqual(self.undo("pay")["balance_delta"]["H"], 0)
        self.assertEqual(self.conn.execute("SELECT kind FROM allocations WHERE tx_id=?", (out,)).fetchone()[0],
                         "expense")
        self.undo("in")
        self.roundtrip()

    def test_no_pending_parent_edit_bypass_or_untrusted_fields(self):
        rows = [sample("in", kind="income")]
        parent = "tx_" + db.digest(["same", 0])[:32]
        rows.append(sample("child", allocations=[dict(part="p", parent_tx=parent, parent_part="1",
                                                      cents=317, kind="pay")]))
        self.assertEqual(self.code(self.preview("same", items=rows)), "invalid_reference")
        for field in ("sql", "changes", "path", "table", "id", "allow_direct"):
            self.assertEqual(self.code(self.preview("forged", items=[sample(**{field: "fake"})])), "invalid_request")
        item = sample("one")
        first = self.direct("one", items=[item])["rows"][0]["id"]
        self.assertEqual(self.code(self.preview("weak", items=[sample(refs=[])])), "likely_duplicate")
        self.assertEqual(self.code(self.preview("wrong", items=[sample("one", amount="9.00")])), "source_conflict")
        self.assertEqual(self.code(self.preview("weak", "edit", [dict(tx_id=first, refs=[])])), "invalid_request")
        self.assertEqual(self.code(self.preview("role", "account", [dict(id="H", role="work")])), "dependency_exists")
        self.assertEqual(db.revision(self.conn), 2)

    def test_legacy_json_paths_fail_before_touching_disk(self):
        from ledger_core.services import business, maintenance
        from ledger_core.storage import documents, repository
        source = self.root / "source.json"
        for fn, args in ((business.execute, (source, "record", {})), (repository.save, (source, {})),
                         (documents.atomic_write_json, (source, {})), (documents.ledger_lock, (source,)),
                         (maintenance.prefer_command, (None,))):
            with self.assertRaisesRegex(ValueError, "read_only"):
                fn(*args)
        self.assertFalse(list(self.root.glob("source*")))

    def roundtrip(self):
        out = backup.backup(self.conn, self.backups)
        path = self.root / "restored.db"
        self.assertEqual(backup.restore(out, path), db.revision(self.conn))
        with closing(db.connect(path, readonly=True)) as other:
            self.assertEqual(backup.backup(other, self.backups).read_bytes(), out.read_bytes())
        with self.assertRaisesRegex(ValueError, "unsafe_path"):
            backup.restore(out, path)

    def test_init_load_restore_tamper_and_paths(self):
        tx = self.direct("buy", items=[sample()])["rows"][0]["id"]
        out = backup.backup(self.conn, self.backups)
        package = json.loads(out.read_bytes())
        tables = {t: package["tables"][t] for t in db.BUSINESS}
        path = self.root / "new.db"
        invalid = deepcopy(tables)
        invalid["allocations"][0]["cents"] -= 1
        with self.assertRaisesRegex(ValueError, "invalid_allocation"):
            write.load_initial(path, invalid, receipt={})
        self.assertFalse(path.exists())
        self.assertEqual(write.load_initial(path, tables, receipt={"source_count": 1}), 1)
        with closing(db.connect(path)) as other:
            req = dict(book_id="demo", mode="preview", expected_revision=1, action="undo", op_id="u", target_op_id="init")
            self.assertEqual(self.code(write.write(req, True, conn=other)), "undo_conflict")
            req.pop("target_op_id")
            req.update(action="delete", tx_id=tx)
            preview = write.write(req, True, conn=other)
            self.assertFalse(preview["conflicts"])
            delete = dict(req, mode="confirm", confirm=True, result_hash=preview["result_hash"])
            self.assertTrue(write.write(delete, False, conn=other)["saved"])
            deleted = backup.backup(other, self.backups)
        restored = self.root / "from-deleted.db"
        self.assertEqual(backup.restore(deleted, restored), 2)
        with closing(db.connect(restored)) as other:
            req = dict(book_id="demo", mode="preview", expected_revision=2, action="undo", op_id="v", target_op_id="u")
            preview = write.write(req, True, conn=other)
            undone = write.write(dict(req, mode="confirm", confirm=True, result_hash=preview["result_hash"]),
                                 False, conn=other)
            self.assertTrue(undone["saved"], undone)
            self.assertEqual(undone["rows"][0]["id"], tx)
        for bad in ("hash", "table", "type", "count", "revision"):
            p = deepcopy(package)
            p.pop("sha256")
            if bad == "table":
                p["tables"]["operations"][-1]["changes"][0]["table"] = "sql"
            if bad == "type":
                p["tables"]["transactions"][0]["cents"] = "317"
            if bad == "count":
                p["counts"]["accounts"] += 1
            if bad == "revision":
                p["tables"]["operations"][1]["revision"] = 3
            p["sha256"] = db.digest(p) if bad != "hash" else "x"
            out.write_text(db.canonical(p))
            with self.assertRaisesRegex(ValueError, "backup_invalid"):
                backup.restore(out, self.root / "invalid.db")
            self.assertFalse((self.root / "invalid.db").exists())

    def test_no_follow_no_replace(self):
        root = self.root / "reports"
        root.mkdir()
        original = backup.write_report(root, "ok.csv", "abc")
        (root / "link.csv").symlink_to(original)
        os.link(original, root / "hard.csv")
        alias = self.root / "alias"
        alias.symlink_to(root)
        for name in ("..", "../bad.csv", "a/b.csv", "/bad.csv", "ok.csv", "link.csv", "hard.csv", "x.db"):
            with self.assertRaisesRegex(ValueError, "unsafe_path"):
                backup.write_report(root, name, "bad")
        with self.assertRaisesRegex(ValueError, "unsafe_path"):
            backup.write_report(alias, "test.csv", "bad")
        with self.assertRaisesRegex(ValueError, "unsafe_path"):
            db.initialize(alias / "book", book_id="demo")
        with self.assertRaisesRegex(ValueError, "unsafe_path"):
            backup.backup(self.conn, self.root)
        (self.root / "reserved.db-wal").touch()
        with self.assertRaisesRegex(ValueError, "unsafe_path"):
            db.initialize(self.root / "reserved.db", book_id="demo")
        self.assertEqual(original.read_text(), "abc")
        self.assertEqual(len(list(root.iterdir())), 3)


if __name__ == "__main__":
    unittest.main()
