"""Stock CLI/core as the oracle. No fixture shares state with another test."""
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

import lab
import measure
import projection
import store
from ledger_core.domain import metrics
from ledger_core.services import history, migrations, profile, proposals, runtime
from ledger_core.storage import change_history, repository, transaction
from ledger_core.storage.documents import atomic_write_json


class Suite(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.source.parent.parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.json = lab.make_copy(self.source, self.root / "json", "json")
        self.db = lab.make_copy(self.source, self.root / "stats", "stats")

    def context(self, path, task="record"):
        return lab.cli(path, ["context", "--task", task], "stats")

    def record(self, path, case="seven"):
        args = lab.command(case, self.context(path))
        with lab.fixed_inputs(case):
            return lab.cli(path, args, "stats")

    def cache(self):
        book = lab.raw(self.db)
        with closing(store.connect(self.db)) as db:
            return store.lookup(db, book, profile.read(self.db)[1], runtime.read(self.db, 2)[1])

    def assert_cache(self):
        book = lab.raw(self.db)
        cached = self.cache()
        self.assertIsNotNone(cached)
        self.assertEqual(cached, projection.rebuild(book))
        self.assertEqual(projection.balances(book, cached), metrics.account_balances(book))
        self.assertEqual(projection.trend(cached), projection.month_trend(book["transactions"]))

    def assert_same(self):
        left, right = lab.raw(self.json), lab.raw(self.db)
        for book, path in ((left, self.json), (right, self.db)):
            for change in book["changes"]:
                evidence = change.get("evidence", {}).get("input", {})
                if "context_token" in evidence:
                    self.assertEqual(len(evidence.pop("context_token")), 64)
                if change.get("undo_of"):
                    # Undo covers the whole prior record, including its path-bound
                    # evidence. Check each persisted proposal against its own digest.
                    key = change["id"]
                    plan = json.loads((profile.runtime_dir(path) / "work/proposals" / (key + ".json")).read_text())
                    digest = plan.pop("digest")
                    self.assertEqual(repository.fingerprint(plan), digest)
                    self.assertEqual(book["operations"][key].pop("request_hash"), digest)
                    self.assertEqual(plan["undo_of"], change["undo_of"])
        self.assertEqual(left, right)
        self.assertEqual(profile.read(self.json), profile.read(self.db))
        self.assertEqual(runtime.read(self.json, 2), runtime.read(self.db, 2))
        self.assertEqual(migrations.financial_snapshot(left), migrations.financial_snapshot(right))
        self.assert_cache()

    def test_isolation_profile_runtime_and_local_git(self):
        self.assertEqual(os.environ["GIT_ALLOW_PROTOCOL"], "")
        with self.assertRaises(ValueError):
            lab.bind_file(lab.HERE / "outside.json")
        for path in self.json, self.db:
            ctx = self.context(path)
            self.assertEqual(ctx["profile"]["defaults"]["account_id"], "acc_bank")
            self.assertIn("仅合成测试", ctx["profile_notes"])
            self.assertEqual(ctx["coverage"]["transactions"], 40)
            self.assertEqual(history.git(path, "remote").stdout, "")
            self.assertEqual(set(history.git(path, "ls-files").stdout.splitlines()), set(history.FILES))
            self.assertTrue(history.location(path).is_relative_to(self.root))
        self.assertNotEqual(self.context(self.db)["write_token"], self.context(self.json)["write_token"])

    def test_json_round_trip_current_and_split(self):
        for source in (self.json, lab.make_copy(self.source, self.root / "split", "split")):
            folder = source.parent.name
            sql = self.root / folder / "copy.db"
            out = self.root / folder / "fallback.json"
            store.import_json(source, sql, "stats")
            store.export_json(sql, out)
            self.assertEqual(lab.raw(source), change_history.read(out))
            self.assertEqual(profile.read(source), profile.read(out))
            self.assertEqual(runtime.read(source, 2), runtime.read(out, 2))
            self.assertEqual(repository.load(source), repository.load(out))
            with self.assertRaises(FileExistsError):
                store.export_json(sql, out)

    def test_legacy_migration_before_round_trip(self):
        old = self.root / "old.json"
        book = lab.raw(self.json)
        book.update(schema_version=1, unknown={"nested": ["kept"]})
        book.pop("changes")
        atomic_write_json(old, book)
        original = old.read_bytes()
        with self.assertRaises(ValueError):
            store.import_json(old, self.root / "unsupported.db", "stats")
        preview = migrations.migrate_core(old)
        self.assertEqual(old.read_bytes(), original)
        self.assertEqual(preview["before"], preview["after"])
        result = migrations.migrate_core(old, apply=True)
        self.assertEqual((Path(result["backup"]) / "ledger.json").read_bytes(), original)
        db, target = self.root / "converted.db", self.root / "restored.json"
        store.import_json(old, db, "stats")
        store.export_json(db, target)
        self.assertEqual(lab.raw(old), lab.raw(target))
        self.assertEqual(lab.raw(target)["unknown"], {"nested": ["kept"]})
        self.assertEqual(migrations.financial_snapshot(repository.load(target)), preview["before"])

    def test_corrupt_shard_and_mixed_currencies_refused(self):
        split = lab.make_copy(self.source, self.root / "split", "split")
        next(change_history.directory(split).glob("*.json")).write_text("{}")
        with self.assertRaisesRegex(ValueError, "Corrupt"):
            store.import_json(split, self.root / "bad.db", "stats")
        invalid = lab.raw(self.json)
        invalid["transactions"][0]["currency"] = "USD"
        atomic_write_json(self.json, invalid)
        with self.assertRaisesRegex(ValueError, "currency"):
            store.import_json(self.json, self.root / "bad.db", "stats")
        self.assertFalse((self.root / "bad.db").exists())

    def test_single_receipt_rounding_replay_and_conflict(self):
        receipts = []
        for path in self.json, self.db:
            ctx = self.context(path)
            args = lab.command("single", ctx)
            receipt = self.record(path, "single")
            self.assertEqual(receipt["added"][0]["amount"], 20)
            self.assertEqual(receipt["revision"], ctx["revision"] + 1)
            self.assertEqual(receipt["history"]["commit"], history.git(path, "rev-parse", "HEAD").stdout.strip())
            receipt["history"].pop("commit")
            receipts.append(receipt)
            saved = lab.raw(path)
            self.assertTrue(lab.cli(path, args, "stats")["replayed"])
            with self.assertRaisesRegex(SystemExit, "different input"):
                lab.cli(path, [s.replace("19.995", "22.03") for s in args], "stats")
            with self.assertRaisesRegex(SystemExit, "Stale"):
                lab.cli(path, lab.command("seven", ctx), "stats")
            self.assertEqual(lab.raw(path), saved)
        self.assertEqual(*receipts)
        self.assert_same()

    def test_mixed_batch_all_views_and_undo(self):
        receipts = []
        for path in self.json, self.db:
            receipt = self.record(path)
            self.assertEqual(receipt["count"], 7)
            receipt["history"].pop("commit")
            receipts.append(receipt)
        self.assertEqual(*receipts)
        self.assert_same()
        for case, args in lab.READS.items():
            for path in self.json, self.db:
                self.context(path, lab.TASKS[case])
            self.assertEqual(lab.cli(self.json, args), lab.cli(self.db, args, "stats"))
        for path in self.json, self.db:
            self.context(path, "audit")
            data_token = repository.fingerprint(lab.raw(path))
            with lab.fixed_inputs("undo"):
                result = lab.cli(path, ["proposal", "undo", "--operation", "seven", "--apply"], "stats")
            self.assertEqual(result["revision"], 4)
            plan = next((profile.runtime_dir(path) / "work/proposals").glob("*.json"))
            self.assertEqual(json.loads(plan.read_text())["context"]["data"], data_token)
            self.assertEqual(lab.raw(path)["transactions"], lab.raw(self.source)["transactions"])
            with self.assertRaisesRegex(SystemExit, "already undone"):
                lab.cli(path, ["proposal", "undo", "--operation", "seven", "--apply"], "stats")
        self.assert_same()

    def test_edit_move_delete_metadata_and_proposal_replay(self):
        request = {"reason": "Synthetic corrections", "operations": [
            {"action": "update", "id": "seed11", "set": {"amount": "6.675", "x_member": "丙",
                                                        "occurred_at": "2026-09-01", "account": "acc_bank"}},
            {"action": "delete", "id": "seed12"}]}
        for path in self.json, self.db:
            self.context(path)
            with lab.fixed_inputs("proposal"), ExitStack() as stack:
                if path == self.db:
                    stack.enter_context(store.Adapter(path, "stats").bind())
                plan = proposals.prepare(path, request, persist=False)
                result = proposals.commit(path, plan, receipt_details=True)
                self.assertEqual(result["changed"], 2)
                self.assertEqual(result["transactions"][0]["amount"], 6.68)
                self.assertTrue(proposals.commit(path, plan, receipt_details=True)["replayed"])
        self.assert_same()

    def test_reject_stale_profile_runtime_and_data(self):
        with store.Adapter(self.db, "stats").bind():
            for target in profile.profile_path(self.db), profile.runtime_dir(self.db) / "runtime.json":
                ledger = repository.load(self.db)
                original = target.read_text()
                target.write_text(original + "\n")
                with self.assertRaisesRegex(ValueError, "changed"):
                    repository.save(self.db, ledger)
                target.write_text(original)
            ledger = repository.load(self.db)
            stale = repository.load(self.db)
            ledger["accounts"][0]["opening_balance"] = 19.03
            repository.save(self.db, ledger)
            with self.assertRaises(repository.ConflictError):
                repository.save(self.db, stale)
            with self.assertRaises(repository.ConflictError):
                repository.save(self.db, repository.load(self.db, read_only=True))
        self.assertEqual(lab.raw(self.db)["revision"], 3)
        self.assert_cache()

    def test_projection_invalidation_no_read_side_effects_and_rebuild(self):
        expected = lab.cli(self.json, lab.READS["summary"])
        for sql in ("UPDATE stats SET body='{}'", "UPDATE stats SET token='v0'",
                    "UPDATE tx SET body=body WHERE id='seed11'", "DELETE FROM stats"):
            with closing(store.connect(self.db)) as db, db:
                db.execute(sql)
            self.assertIsNone(self.cache())
            self.assertEqual(lab.cli(self.db, lab.READS["summary"], "stats"), expected)
            self.assertIsNone(self.cache())
            store.rebuild(self.db)
            self.assert_cache()
        target = profile.profile_path(self.db)
        target.write_text(target.read_text() + "新备注")
        self.assertIsNone(self.cache())
        self.record(self.db)
        self.assert_cache()

    def test_validation_failure_rolls_back_batch(self):
        for path in self.json, self.db:
            saved = lab.raw(path)
            args = lab.command("seven", self.context(path))
            with self.assertRaises(SystemExit):
                lab.cli(path, [s.replace('"0.01"', '"0.001"') for s in args], "stats")
            self.assertEqual(lab.raw(path), saved)
        self.assert_same()

    def test_uncacheable_legacy_precision_uses_full_core(self):
        book = lab.raw(self.json)
        book["transactions"][1]["amount"] = 0.165
        atomic_write_json(self.json, book)
        path = self.root / "subcent.db"
        store.import_json(self.json, path, "stats")
        with closing(store.connect(path)) as db:
            self.assertFalse(db.execute("SELECT 1 FROM stats").fetchone())
        for args in lab.READS.values():
            self.assertEqual(lab.cli(path, args, "stats"), lab.cli(self.json, args))

    def test_index_preserves_equal_timestamps_and_destination_accounts(self):
        book = lab.raw(self.json)
        book["transactions"][4]["occurred_at"] = book["transactions"][9]["occurred_at"]
        atomic_write_json(self.json, book)
        args = ["list", "--month", lab.MONTH, "--account", "acc_wechat", "--json"]
        expected = lab.cli(self.json, args)
        self.assertEqual([r["id"] for r in expected["transactions"][:2]], ["seed4", "seed9"])
        for variant in ("scan", "index", "stats"):
            path = self.root / (variant + ".db")
            store.import_json(self.json, path, variant)
            self.assertEqual(lab.cli(path, args, variant), expected)
            with closing(store.connect(path)) as db:
                sql = "EXPLAIN QUERY PLAN " + store.FILTER
                plan = db.execute(sql, ("2026-10-01", "2026-10-31")).fetchone()[3]
                self.assertEqual("tx_day" in plan, variant != "scan")

    def test_local_git_restore_revision_profile_runtime_and_fallback(self):
        for path in self.json, self.db:
            head = history.git(path, "rev-parse", "HEAD").stdout.strip()
            self.record(path)
            self.context(path, "audit")
            with lab.fixed_inputs("restore"), ExitStack() as stack:
                if path == self.db:
                    stack.enter_context(store.Adapter(path, "stats").bind())
                ledger = repository.load(path)
                ledger.profile_override = dict(ledger.profile, defaults={"account_id": "acc_cash"})
                ledger.runtime["custom_fields"]["x_new"] = dict(type="string", affects_totals=False)
                repository.save(path, ledger)
                self.assertEqual(profile.read(path)[0]["defaults"]["account_id"], "acc_cash")
                preview = history.restore(path, head)
                self.assertEqual(preview["transactions_before"], 47)
                result = history.restore(path, head, apply=True)
                self.assertEqual(result["revision"], 5)
                self.assertEqual(result["transactions_after"], 40)
            self.assertEqual(profile.read(path), profile.read(self.source))
            self.assertEqual(runtime.read(path, 2), runtime.read(self.source, 2))
            latest = history.git(path, "rev-parse", "HEAD").stdout.strip()
            self.assertEqual(history.snapshot(path, latest)[0], lab.raw(path))
        self.assert_same()
        target = self.root / "fallback.json"
        store.export_json(self.db, target)
        history.configure(target, "local")
        self.assertEqual(history.record(target)["state"], "recorded")
        self.assertEqual(self.record(target, "single")["revision"], 6)
        self.assertEqual(lab.raw(self.db)["revision"], 5)

    def test_interrupted_sql_before_commit_after_commit_and_after_git(self):
        for stage in ("before_commit", "after_commit", "after_snapshot"):
            path = lab.make_copy(self.source, self.root / stage, "stats")
            ctx = self.context(path)
            proc = measure.launch(path, "stats", "single", ctx, stage)
            self.assertEqual(proc.returncode, 73, proc.stderr)
            saved = lab.raw(path)
            with closing(store.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            if stage == "before_commit":
                self.assertEqual(saved, lab.raw(self.source))
                self.record(path, "single")
            else:
                self.assertEqual(saved["revision"], 3)
                self.assertTrue(self.context(path)["git"]["snapshot_pending"])
                status = lab.cli(path, ["history", "save"], "stats")
                self.assertEqual(status["state"], "recorded")
                self.assertFalse(self.context(path)["git"]["snapshot_pending"])
                self.assertTrue(lab.cli(path, lab.command("single", ctx), "stats")["replayed"])
            self.assertEqual(len(history.list_history(path)["versions"]), 3)
            head = history.git(path, "rev-parse", "HEAD").stdout.strip()
            self.assertEqual(lab.raw(path), history.snapshot(path, head)[0])

    def test_interrupted_sidecars_and_git_retry(self):
        with store.Adapter(self.db, "stats").bind():
            ledger = repository.load(self.db)
            ledger.profile_override = dict(ledger.profile, defaults={"account_id": "acc_credit"})
            ledger.runtime["custom_fields"]["x_new"] = dict(type="string", affects_totals=False)
            def fail(stage):
                if stage == "after_commit":
                    raise OSError("interrupted")
            with patch.object(store, "checkpoint", fail), self.assertRaises(OSError):
                repository.save(self.db, ledger)
            current = repository.load(self.db)
            self.assertEqual(current.profile["defaults"]["account_id"], "acc_credit")
            self.assertIn("x_new", current.runtime["custom_fields"])
            with self.assertRaisesRegex(ValueError, "Retry history save"):
                repository.save(self.db, current)
            self.assertEqual(history.record(self.db)["state"], "recorded")
        with patch.object(history, "git", side_effect=OSError("Git offline")):
            self.assertEqual(self.record(self.db, "single")["history"]["state"], "pending")
        status = lab.cli(self.db, ["history", "save"], "stats")
        self.assertEqual(history.snapshot(self.db, status["commit"])[0], lab.raw(self.db))
        self.assert_cache()

    def test_json_pending_bundle_recovers_before_conversion(self):
        original = transaction._install
        with patch.object(transaction, "_install", side_effect=OSError("interrupted")), \
                self.assertRaises(SystemExit):
            self.record(self.json, "single")
        self.assertIs(transaction._install, original)
        with self.assertRaisesRegex(ValueError, "Finish JSON recovery"):
            store.import_json(self.json, self.root / "refused.db", "stats")
        self.assertEqual(repository.load(self.json)["revision"], 3)
        self.assertEqual(lab.cli(self.json, ["history", "save"])["state"], "recorded")
        self.assertTrue(self.record(self.json, "single")["replayed"])
        self.record(self.db, "single")
        self.assert_same()
