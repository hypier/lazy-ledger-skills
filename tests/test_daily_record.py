"""Regression coverage for the short local record path, without any installed book."""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ledger_tool
from ledger_core.adapters.runtime_cli import context
from ledger_core.services import history, profile
from ledger_core.storage import change_history, repository, transaction


class DailyRecordTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book = Path(tmp.name) / "sample.json"
        self.run_cli("init", "--git-mode", "off")
        self.run_cli("history", "split-local")

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ledger_tool.main([*args, "--ledger", str(self.book)])
        return json.loads(out.getvalue()) if out.getvalue().startswith("{") else out.getvalue()

    def items(self, ctx, rows, operation="first", *extra):
        return self.run_cli("record", "--items", json.dumps(rows), "--original", "两杯咖啡38，昨晚8点打车36",
                            "--expected-revision", str(ctx["revision"]), "--context-token", ctx["write_token"],
                            "--operation-id", operation, "--json", *extra)

    def test_split_current_path_does_not_decode_history_or_load_ui(self):
        before = repository.load(self.book)
        rows = [{"amount": 38, "type": "expense", "account": "acc_cash", "note": "两杯咖啡"},
                {"amount": 36, "type": "expense", "account": "acc_bank", "category": "交通"}]
        with patch.object(change_history, "hydrate", side_effect=AssertionError("unnecessary expansion")):
            ctx = context(self.book, "record")
            self.assertNotIn("presentation", ctx["capabilities"])
            receipt = self.items(ctx, rows)
            self.assertEqual([r["amount"] for r in receipt["added"]], [38, 36])
            self.assertEqual({a["id"] for a in receipt["balances"]}, {"acc_cash", "acc_bank"})
            self.assertTrue(self.items(ctx, rows)["replayed"])
        after = repository.load(self.book)
        self.assertEqual(after["changes"][:-1], before["changes"])
        self.assertEqual(len(after["transactions"]), 2)
        self.assertEqual(after["changes"][-1]["id"], "first")
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.run_cli("proposal", "undo", "--operation", "first", "--apply")
        self.assertFalse(repository.load(self.book)["transactions"])

    def test_wrong_context_invalid_item_and_corrupt_history_leave_ledger_intact(self):
        ctx = context(self.book, "record")
        saved = self.book.read_bytes()
        single = {"amount": 38, "type": "expense"}
        for bad in [[], [single, {"type": "income"}], [dict(single, extra=True)],
                    [dict(single, amount=True)], [dict(single, type="transfer")],
                    [dict(single, type="transfer", method="cash", to_account="acc_bank")],
                    [dict(single, confidence=float("nan"))], [dict(single, category="收入")]]:
            with self.assertRaises(SystemExit):
                self.items(ctx, bad)
        doc = profile.profile_path(self.book)
        doc.write_text(doc.read_text() + "\nChanged\n")
        with self.assertRaisesRegex(SystemExit, "context"):
            self.items(ctx, [single])
        before = repository.load(self.book, current_only=True)
        shard = json.loads(saved)["changes"]["files"][0]
        (change_history.directory(self.book) / (shard + ".json")).write_text("{}")
        with self.assertRaisesRegex(ValueError, "Corrupt"):
            repository.save(self.book, before)
        self.assertEqual(self.book.read_bytes(), saved)

    def test_record_context_is_path_bound_and_includes_only_active_rules_and_notes(self):
        doc = profile.profile_path(self.book)
        rules = profile.empty_profile()
        rules["habits"] = [{"phrase": "茶", "amount": 5, "amount_locked": False},
                           {"phrase": "饮料", "category": "餐饮"}, {"phrase": "水", "enabled": False}]
        doc.write_text(profile.render(rules) + "保留此说明\n## 已替代历史（仅供追溯）\n旧做法")
        ctx = context(self.book, "record")
        self.assertIn("保留此说明", ctx["profile_notes"])
        self.assertNotIn("旧做法", ctx["profile_notes"])
        self.assertEqual(ctx["profile"]["habits"], [rules["habits"][1]])
        copy = self.book.parent / "copy.json"
        shutil.copy(self.book, copy)
        shutil.copytree(profile.runtime_dir(self.book), profile.runtime_dir(copy))
        self.assertNotEqual(ctx["write_token"], context(copy, "record")["write_token"])
        doc.write_text(doc.read_text() + "新说明")
        self.assertNotEqual(ctx["write_token"], context(self.book, "record")["write_token"])

    def test_structured_batch_preserves_original_evidence_and_does_not_reparse_notes(self):
        ctx = context(self.book, "record")
        rows = [{"type": "expense", "amount": 38, "note": "两杯咖啡38，昨晚8点打车36"},
                {"type": "transfer", "amount": 36, "account": "acc_bank", "to_account": "acc_credit"}]
        with self.assertRaises(SystemExit):
            self.items(ctx, rows, "multi", "--allow-duplicate")
        result = self.items(ctx, rows, "multi")
        self.assertEqual(result["after"]["expense"], 38)
        saved = change_history.read(self.book)
        self.assertEqual(saved["changes"][-1]["evidence"]["input"]["original"], rows[0]["note"])
        self.assertEqual(result["added"][1]["field_evidence"]["account_id"]["input"],
                         {"operation_id": "multi", "item": 2})

    def test_reconfigure_lost_repository_recovers_only_queued_versions(self):
        self.run_cli("history", "configure", "--mode", "local")
        with patch.object(history, "start_worker"):
            self.items(context(self.book, "record"), [{"amount": 14, "type": "expense"}], "one", "--background-history")
        queued = change_history.read(self.book)
        history.location(self.book).rename(self.book.parent / "separate-history")
        with self.assertRaisesRegex(ValueError, "missing"):
            history.drain(self.book)
        self.assertTrue(history.pending(self.book))
        self.run_cli("history", "configure", "--mode", "local")
        self.assertFalse(history.pending(self.book))
        self.assertEqual(json.loads(history.git(self.book, "show", "HEAD^:ledger.json").stdout), queued)
        self.assertEqual(repository.load(self.book)["transactions"], queued["transactions"])

    def test_duplicate_confirmation_is_scoped_to_one_text_row(self):
        before = self.book.read_bytes()
        with self.assertRaisesRegex(SystemExit, "single item"):
            self.run_cli("record", "--text", "午饭28，打车36", "--allow-duplicate", "--json")
        self.assertEqual(before, self.book.read_bytes())

    def test_corrupt_pending_snapshot_never_replaces_history(self):
        self.run_cli("history", "configure", "--mode", "local")
        head = history.git(self.book, "rev-parse", "HEAD").stdout
        with patch.object(history, "start_worker"):
            self.items(context(self.book, "record"), [{"type": "expense", "amount": 12}], "one", "--background-history")
        file, = transaction.snapshot_dir(self.book).glob("*.json")
        file.write_text("{}")
        with self.assertRaisesRegex(ValueError, "Corrupt pending snapshot"):
            history.drain(self.book)
        self.assertEqual(head, history.git(self.book, "rev-parse", "HEAD").stdout)
        self.assertTrue(history.pending(self.book))
        self.assertEqual(len(repository.load(self.book)["transactions"]), 1)

    def test_pending_snapshots_are_exact_ordered_and_retryable(self):
        self.run_cli("history", "configure", "--mode", "local")
        first_head = history.git(self.book, "rev-parse", "HEAD").stdout.strip()
        with patch.object(history, "start_worker", side_effect=OSError("offline")):
            for i in range(2):
                ctx = context(self.book, "record")
                result = self.items(ctx, [{"amount": 10 + i, "type": "expense"}], f"daily-{i}", "--background-history")
                self.assertEqual(result["history"]["state"], "pending")
                self.assertEqual(len(repository.load(self.book)["transactions"]), i + 1)
                if not i:
                    first = change_history.read(self.book)
                    doc = profile.profile_path(self.book)
                    original = doc.read_text()
                    doc.write_text(original + "\nnew preference\n")
        with patch.object(history, "git", side_effect=OSError("no disk")):
            with self.assertRaises(OSError):
                history.drain(self.book)
        self.run_cli("history", "save")
        self.assertEqual(history.git(self.book, "rev-parse", "HEAD~2").stdout.strip(), first_head)
        self.assertEqual(json.loads(history.git(self.book, "show", "HEAD^:ledger.json").stdout), first)
        self.assertEqual(history.git(self.book, "show", "HEAD^:user-profile.md").stdout, original)
        self.assertEqual(json.loads(history.git(self.book, "show", "HEAD:ledger.json").stdout), change_history.read(self.book))
        self.assertFalse(history.pending(self.book))

    def test_recover_interrupted_snapshot_and_reject_wrong_book_token(self):
        self.run_cli("history", "configure", "--mode", "local")
        ctx = context(self.book, "record")
        rows = [{"amount": 38, "type": "expense"}]
        with self.assertRaisesRegex(SystemExit, "context"):
            self.items({**ctx, "write_token": "wrong"}, rows)
        with patch.object(transaction, "write_text_secure", side_effect=OSError("interruption")):
            with self.assertRaises(SystemExit):
                self.items(ctx, rows, "recover", "--background-history")
        self.assertEqual(len(repository.load(self.book)["transactions"]), 1)
        self.assertTrue(history.pending(self.book))
        history.drain(self.book)
        self.assertEqual(json.loads(history.git(self.book, "show", "HEAD:ledger.json").stdout), change_history.read(self.book))
