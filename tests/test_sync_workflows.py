"""Keep the seven sync regressions traceable across the move to a single local WAL book.

Two clients now write against a revision. Only explicit local backups move a
snapshot between files. Old Git settings grant no capability to the SQLite CLI.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
from test_sqlite_core import LedgerCase, sample
from ledger_core import backup, db, query, write
from ledger_core.adapters import commands
from ledger_core.services import history, profile, proposals
from ledger_core.storage import documents, repository


class SyncWorkflowTest(LedgerCase):
    def seed(self):
        return self.save("seed", items=[sample("seed", amount="10.00")])["rows"][0]["id"]

    def test_conflicting_edits_preserve_both_then_explicitly_resolve(self):
        tx = self.seed()
        left = self.confirmed("left", "edit", [dict(tx_id=tx, amount="20.00")])
        choice = [dict(tx_id=tx, amount="30.00")]
        right = self.confirmed("right", "edit", choice)
        with closing(db.connect(self.path)) as other:
            winner = write.write(left, False, conn=self.conn)
            self.assertTrue(winner["saved"])
            stale = write.write(right, False, conn=other)
            self.assertEqual(self.code(stale), "stale_revision")
            self.assertEqual(stale["revision"], winner["revision"])
            # Advancing just the revision cannot authorize a stale preview.
            forced = dict(right, expected_revision=winner["revision"])
            self.assertEqual(self.code(write.write(forced, False, conn=other)), "result_mismatch")
            self.assertEqual(self.view("summary")["totals"]["expense"], 2000)
            self.assertEqual(db.revision(other), winner["revision"])

            resolved = self.confirmed("right", "edit", choice)
            self.assertNotEqual(resolved["result_hash"], right["result_hash"])
            receipt = write.write(resolved, False, conn=other)
            self.assertTrue(receipt["saved"])
            self.assertEqual(receipt["balance_delta"], {"H": -1000})
            self.assertEqual(self.code(write.write(right, False, conn=other)), "op_id_conflict")
        self.assertEqual(self.view("summary")["totals"]["expense"], 3000)
        # Both confirmed versions must survive in the log, in order.
        self.assertEqual(self.undo("right")["rows"][0]["cents"], 2000)
        self.assertEqual(self.undo("left")["rows"][0]["cents"], 1000)
        self.assertEqual(self.view("transactions")["total"], 1)

    def test_fetch_does_not_hold_write_lock_and_concurrent_write_prevents_install(self):
        self.seed()
        revision = db.revision(self.conn)
        reading, resume = Event(), Event()

        def export():
            # Pause between actual table reads, after SQLite has pinned the snapshot.
            reads = 0

            def trace(sql):
                nonlocal reads
                if sql.startswith("SELECT ") and " FROM " in sql and reader.in_transaction:
                    reads += 1
                    if reads == 2:
                        reading.set()
                        resume.wait(timeout=10)

            with closing(db.connect(self.path, readonly=True)) as reader:
                reader.set_trace_callback(trace)
                return backup.backup(reader, self.backups)

        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(export)
            try:
                self.assertTrue(reading.wait(timeout=5))
                saved = self.save("concurrent", items=[sample("next", amount="9.00")])
                self.assertEqual(saved["revision"], revision + 1)
                self.assertFalse(pending.done())
            finally:
                resume.set()
            snapshot = pending.result(timeout=5)
        with self.assertRaisesRegex(ValueError, "unsafe_path"):
            backup.restore(snapshot, self.path)
        target = self.root / "prior.db"
        self.assertEqual(backup.restore(snapshot, target), revision)
        with closing(db.connect(target, readonly=True)) as restored:
            prior = query.query(restored, {"view": "summary"})
            self.assertEqual(prior["revision"], revision)
            self.assertEqual(prior["data"]["totals"]["expense"], 1000)
        self.assertEqual(self.view("summary")["totals"]["expense"], 1900)
        self.roundtrip()

    def test_same_source_on_two_devices_is_not_double_counted(self):
        row = sample("0001", row=2, amount="8.00")
        fields = dict(controls={"count": 1, "expense_cents": 800})
        left = self.save("left", "import", [row], file_hash="a" * 64, **fields)
        tx = left["rows"][0]["id"]
        # Different exports, same issuer and number. Keep both file locators.
        req = self.confirmed("right", "import", [row], file_hash="b" * 64, **fields)
        with closing(db.connect(self.path)) as other:
            right = write.write(req, False, conn=other)
            self.assertTrue(right["saved"])
            self.assertEqual(right["dispositions"], [dict(row=2, status="link", id=tx)])
            self.assertEqual(right["balance_delta"]["H"], 0)
            self.assertEqual(right["stats_delta"]["expense"], 0)
            canonical = right["rows"][0]["id"]
            self.save("edit", "edit", [dict(tx_id=canonical, note="verified")])
            observed = query.query(other, {"view": "transactions"})["data"]
            self.assertEqual(observed, self.view("transactions"))
        only, = observed["rows"]
        self.assertEqual((only["id"], only["note"], only["cents"]), (tx, "verified", 800))
        self.assertEqual({(r["namespace"], r["ref"]) for r in only["refs"]},
                         {("bank/I", "0001"), ("row/" + "a" * 64, "2"), ("row/" + "b" * 64, "2")})
        self.assertEqual(self.view("summary")["counts"]["expense"], 1)
        self.assertEqual(self.view("accounts")["totals"]["owned"], -800)

    def test_same_source_with_differing_amounts_requires_conflict_choice(self):
        tx = self.save("first", items=[sample("0001", amount="8.00")])["rows"][0]["id"]
        good = sample("0002", row=2, amount="1.00")
        bad = sample("0001", row=3, amount="9.00")
        fields = dict(file_hash="c" * 64, controls={"count": 2, "expense_cents": 1000})
        before = backup.backup(self.conn, self.backups).read_bytes()
        for decision in ({}, {"link_to": tx}, {"distinct_from": [tx]}):
            with self.subTest(decision=decision):
                batch = [good, dict(bad, **decision)]
                result = self.preview("second", "import", batch, **fields)
                self.assertEqual(self.code(result), "source_conflict")
                self.assertEqual(result["conflicts"][0]["candidates"], [tx])
                self.assertEqual(result["conflicts"][0]["row"], 3)
                # Even the trusted single-step route must reject the whole batch.
                direct = self.request("second", "import", batch, mode="direct", dry_run=False, **fields)
                rejected = commands.write_request(self.path, direct, direct=True)
                self.assertEqual(self.code(rejected), "source_conflict")
                self.assertEqual(rejected["conflicts"], result["conflicts"])
        self.assertEqual(backup.backup(self.conn, self.backups).read_bytes(), before)
        # Explicitly retain the first amount. Only the unrelated line can post.
        resolved = self.save("second", "import", [good, dict(bad, skip=True)], **fields)
        self.assertEqual([d["status"] for d in resolved["dispositions"]], ["new", "skipped"])
        self.assertEqual(resolved["balance_delta"], {"H": -100})
        self.assertEqual(resolved["controls"]["expense_cents"], 1000)
        self.assertEqual({r["id"]: r["cents"] for r in self.view("transactions")["rows"]},
                         {tx: 800, resolved["rows"][0]["id"]: 100})

    def test_offline_failure_leaves_saved_rows_and_reports_pending(self):
        req = self.confirmed("payment", items=[sample("payment", amount="10.00")])
        with closing(db.connect(self.path, readonly=True)) as reader:
            self.assertEqual(self.code(write.write(req, False, conn=reader)), "read_only")
        self.assertEqual(db.revision(self.conn), req["expected_revision"])
        saved = write.write(req, False, conn=self.conn)
        self.assertTrue(saved["saved"])
        self.assertFalse(saved["replayed"])
        # A disconnected backup destination fails separately from the local commit.
        unavailable = self.root / "offline"
        with self.assertRaisesRegex(ValueError, "unsafe_path"):
            backup.backup(self.conn, unavailable)
        self.assertFalse(unavailable.exists())
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(self.view("summary")["totals"]["expense"], 1000)
        self.assertEqual(history.sync_status(self.path), {"state": "never_synced"})
        unavailable.mkdir(mode=0o700)
        snapshot = backup.backup(self.conn, unavailable)
        restored = self.root / "retry.db"
        self.assertEqual(backup.restore(snapshot, restored), saved["revision"])
        with closing(db.connect(restored)) as other:
            retry = write.write(req, False, conn=other)
            self.assertTrue(retry["replayed"])
            self.assertEqual(retry["rows"], saved["rows"])
            self.assertEqual(retry["current_revision"], saved["revision"])
            changed = dict(req, items=[sample("payment", amount="11.00")])
            self.assertEqual(self.code(write.write(changed, False, conn=other)), "op_id_conflict")
            self.assertEqual(backup.backup(other, unavailable).read_bytes(), snapshot.read_bytes())
            self.assertEqual(query.query(other, {"view": "transactions"})["data"]["total"], 1)

    def test_auto_sync_requires_local_opt_in_and_retries_after_offline_save(self):
        # A previous opt-in cannot start a worker or authorize a legacy side write.
        legacy = profile.runtime_dir(self.path)
        legacy.mkdir()
        config = legacy / "git-local.json"
        config.write_text('{"mode":"remote","sync":"after-write"}', encoding="utf-8")
        original = config.read_bytes()
        packet = self.confirmed("offline", items=[sample("offline", amount="13.00")])
        with self.assertRaisesRegex(ValueError, "invalid_request"):
            commands.write_request(self.path, dict(packet, dry_run=False, proposal={"operations": []}))
        self.assertEqual(db.revision(self.conn), packet["expected_revision"])
        # Limit the audit hook to the child. Exercise the real CLI on save and retry.
        driver = """
import sys
sys.path.insert(0, sys.argv[1])
def audit(event, args):
    if event in ("subprocess.Popen", "os.system", "os.posix_spawn", "os.exec",
                 "os.fork", "socket.connect", "socket.getaddrinfo"):
        raise SystemExit("unexpected external action: " + event)
sys.addaudithook(audit)
import ledger_tool
sys.exit(ledger_tool.main(["write", "--db", sys.argv[2], "--stdin"]))
"""
        for replay in (False, True):
            run = subprocess.run([sys.executable, "-IB", "-c", driver, str(ROOT / "scripts"), self.path],
                                 input=json.dumps(dict(packet, dry_run=False)), text=True,
                                 capture_output=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr)
            receipt = json.loads(run.stdout)
            self.assertTrue(receipt["saved"])
            self.assertIs(receipt["replayed"], replay)
        self.assertEqual(self.view("summary")["totals"]["expense"], 1300)
        self.assertEqual(db.revision(self.conn), packet["expected_revision"] + 1)
        for retired, args in ((history.queue_auto_sync, (self.path,)), (history.flush_auto_sync, (self.path,)),
                              (history.sync, (self.path,)), (documents.ledger_lock, (self.path,)),
                              (repository.save, (self.path, {}))):
            with self.subTest(retired=retired), self.assertRaisesRegex(ValueError, "read_only"):
                retired(*args)
        self.assertFalse(hasattr(proposals, "commit"))
        self.assertEqual(list(legacy.iterdir()), [config])
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_remote_snapshot_with_missing_profile_account_is_rejected(self):
        self.seed()
        self.save("default", "settings", [dict(default_account_id="K")])
        good = backup.backup(self.conn, self.backups)
        payload = json.loads(good.read_bytes())
        # Keep the operation image consistent and recompute the envelope digest:
        # a valid checksum alone must not authorize a dangling default account.
        tables = payload["tables"]
        tables["meta"][0]["default_account_id"] = "missing"
        op = tables["operations"][-1]
        change, = op["changes"]
        self.assertEqual(change["after"], {"default_account_id": "K"})
        change["after"]["default_account_id"] = "missing"
        op["receipt"]["rows"][0]["default_account_id"] = "missing"
        del payload["sha256"]

        def encode(data):
            return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()

        payload["sha256"] = hashlib.sha256(encode(payload)).hexdigest()
        broken = self.root / "invalid.json"
        broken.write_bytes(encode(payload))
        target = self.root / "fresh.db"
        with self.assertRaisesRegex(ValueError, "backup_invalid"):
            backup.restore(broken, target)
        self.assertFalse(list(self.root.glob("fresh.db*")))
        self.assertEqual(backup.backup(self.conn, self.backups).read_bytes(), good.read_bytes())
        self.assertEqual(backup.restore(good, target), payload["revision"])
        with closing(db.connect(target, readonly=True)) as restored:
            db.check_integrity(restored)
        # The restricted SELECT interface needs a dedicated single-database connection.
        with closing(db.connect(target, readonly=True)) as restored:
            self.assertEqual(query.read_sql(restored, "SELECT default_account_id FROM meta"),
                             [{"default_account_id": "K"}])
            self.assertEqual(query.query(restored, {"view": "summary"})["data"]["totals"]["expense"], 1000)


if __name__ == "__main__":
    unittest.main()
