"""Follow-up requests must apply to the named receipt and nothing else."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ledger_tool
from ledger_core.adapters.runtime_cli import context
from ledger_core.storage import repository


class ContinuationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book = Path(tmp.name) / "test.json"
        self.parser = ledger_tool.build_parser()
        self.run_command("init", "--git-mode", "off")
        self.run_command("history", "split-local")

    def run_command(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            command = self.parser.parse_args([*args, "--ledger", str(self.book)])
            command.func(command)
        text = output.getvalue()
        return json.loads(text) if text.startswith("{") else text

    def record(self, op, *args, ctx=None, plain=False):
        ctx = ctx or context(self.book, "record")
        return self.run_command("record", "--operation-id", op, "--expected-revision", str(ctx["revision"]),
                                "--context-token", ctx["write_token"], *args, *([] if plain else ["--json"]))

    def start(self):
        return self.record("first", "--text", "昨天早餐12，打车36，咖啡忘了多少钱", "--save-clear")

    def test_answer_and_correction_are_atomic_and_receipt_scoped(self):
        first = self.start()
        self.assertEqual(first["count"], 2)
        self.assertEqual(first["batch_totals"]["expense"], 48)
        pending, = first["pending"]
        self.assertEqual(pending["line"], 3)
        self.assertEqual(pending["occurred_at"][:10], first["added"][0]["occurred_at"][:10])
        self.assertEqual(context(self.book, "record")["pending_entries"][0]["operation_id"], "first")
        unrelated = self.record("other", "--text", "今天打车59")["added"][0]
        snapshot = context(self.book, "record")
        args = ("--resume-operation", "first", "--answers", '[{"line":3,"amount":18}]',
                "--corrections", '[{"line":2,"amount":32}]')
        result = self.record("next", *args)
        self.assertEqual(result["revision"], snapshot["revision"] + 1)
        self.assertEqual(result["batch_totals"]["expense"], 62)
        self.assertEqual(self.start()["batch_totals"]["expense"], 62)
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["added"][0]["occurred_at"], pending["occurred_at"])
        self.assertEqual(result["corrected"][0]["id"], first["added"][1]["id"])
        self.assertFalse(context(self.book, "record")["pending_entries"])
        saved = self.book.read_bytes()
        self.assertTrue(self.record("next", *args, ctx=snapshot)["replayed"])
        with self.assertRaises(SystemExit):
            self.record("new", "--resume-operation", "first", "--answers", '[{"line":3,"amount":18}]')
        self.assertEqual(saved, self.book.read_bytes())
        ledger = repository.load(self.book)
        self.assertEqual(len(ledger["transactions"]), 4)
        self.assertIn(unrelated["id"], [row["id"] for row in ledger["transactions"] if row["amount"] == 59])
        self.assertEqual(len([c for c in ledger["changes"][-1]["changes"] if c["collection"] == "transactions"]), 2)

    def test_structured_partial_keeps_original_indices_and_account(self):
        items = [{"type": "expense", "amount": None, "merchant": "茶馆", "account": "acc_cash", "date": "2026-01-01"},
                 {"type": "expense", "amount":16, "merchant": "车站", "date": "2026-02-02"},
                 {"type": "expense", "amount": None, "note": "晚饭", "date": "2026-01-03"}]
        first = self.record("first", "--save-clear", "--items", json.dumps(items), "--source", "voice",
                            "--original", "茶馆、车站16、晚饭")
        self.assertEqual(first["added"][0]["field_evidence"]["amount"]["input"]["item"], 2)
        self.assertEqual(first["saved_lines"], [2])
        result = self.record("second", "--resume-operation", "first", "--answers", '[{"line":1,"amount":"12.05"}]')
        self.assertEqual([item["line"] for item in result["pending"]], [3])
        self.assertEqual(result["added"][0]["account_id"], "acc_cash")
        self.assertEqual(result["added"][0]["source"], "voice")
        self.assertEqual(result["month"]["key"], "2026-01")
        self.assertEqual(result["balances"][0]["balance"], -12.05)
        self.assertEqual(result["added"][0]["field_evidence"]["amount"]["kind"], "user")
        self.assertEqual([item["line"] for item in context(self.book, "record")["pending_entries"][0]["pending"]], [3])
        result = self.record("third", "--resume-operation", "first", "--answers", '[{"line":3,"amount":6}]')
        self.assertEqual(result["batch_totals"]["expense"], 34.05)
        self.assertFalse(result["pending"])

    def test_reject_dependent_or_invalid_batch(self):
        before = self.book.read_bytes()
        for text in ["早餐12，咖啡忘了多少钱", "分摊早餐12，咖啡忘了多少钱", "早餐12，信用卡还款忘了多少钱",
                     "垫付12，咖啡忘了多少钱", "早餐12，退款忘了多少钱", "咖啡忘了多少钱",
                     "早餐12，忘了多少钱", "AA制早餐12，咖啡忘了多少钱", "共12，咖啡忘了多少钱",
                     "早餐12，咖啡忘了多少钱，总额50", "早餐12，咖啡忘了多少钱，一起花了50"]:
            flags = [] if text == "早餐12，咖啡忘了多少钱" else ["--save-clear"]
            with self.subTest(text=text), self.assertRaises(SystemExit):
                self.record("first", "--text", text, *flags)
        for row in [dict(account="acc_unknown"), dict(type="transfer"), dict(advance="open"), dict(category="未知分类")]:
            items = [{"amount": 12, "type": "expense"}, {"type": "expense", "amount": None, "note": "早饭", **row}]
            with self.assertRaises(SystemExit):
                self.record("first", "--items", json.dumps(items), "--save-clear", "--original", "咖啡12，早饭忘了多少钱")
        self.assertEqual(before, self.book.read_bytes())

    def test_conflicting_changes_in_one_followup_save_nothing(self):
        self.record("rides", "--text", "打车12，打车36，咖啡忘了多少钱", "--save-clear")
        before = self.book.read_bytes()
        with self.assertRaises(SystemExit):
            self.record("edit", "--resume-operation", "rides", "--answers", '[{"line":3,"amount":18}]',
                        "--corrections", '[{"line":1,"amount":32},{"line":2,"amount":32}]')
        self.assertEqual(self.book.read_bytes(), before)
        result = self.record("swap", "--resume-operation", "rides",
                             "--corrections", '[{"line":1,"amount":36},{"line":2,"amount":12}]')
        self.assertEqual([row["amount"] for row in result["corrected"]], [36, 12])

    def test_duplicate_in_clear_rows_does_not_leave_a_pending_receipt(self):
        self.record("ride", "--text", "昨天打车36")
        before = self.book.read_bytes()
        with self.assertRaises(SystemExit):
            self.start()
        self.assertEqual(self.book.read_bytes(), before)
        self.assertFalse(context(self.book, "record")["pending_entries"])

    def test_pending_repayment_cannot_silently_settle_an_unrelated_advance(self):
        self.record("ticket", "--amount", "18", "--type", "expense", "--note", "代同事买票", "--advance", "open")
        before = self.book.read_bytes()
        with self.assertRaises(SystemExit):
            self.record("pair", "--text", "车站20，朋友还给我忘了多少钱", "--save-clear")
        items = [{"type": "expense", "amount": 20}, {"type": "income", "amount": None, "note": "朋友还给我"}]
        with self.assertRaises(SystemExit):
            self.record("pair", "--items", json.dumps(items), "--original", "车站和朋友", "--save-clear")
        self.assertEqual(before, self.book.read_bytes())

    def test_invalid_line_stale_row_or_ambiguous_amount_never_partially_saves(self):
        first = self.start()
        saved = self.book.read_bytes()
        for answers in [[], [{"line":1, "amount":12}], [{"line": True, "amount":1}], [{"line":3, "amount": False}],
                        [{"line":3, "amount":1}, {"line":3, "amount":2}], [{"line":3, "amount":0}],
                        [{"line":3, "amount":18, "category": "交通"}]]:
            with self.assertRaises(SystemExit):
                self.record("second", "--resume-operation", "first", "--answers", json.dumps(answers))
        self.assertEqual(saved, self.book.read_bytes())
        stale = context(self.book, "record")
        self.run_command("update", "--id", first["added"][1]["id"], "--amount", "35")
        saved = self.book.read_bytes()
        for ctx in [stale, None]:
            with self.assertRaises(SystemExit):
                self.record("next", "--resume-operation", "first", "--answers", '[{"line":3,"amount":18}]',
                            "--corrections", '[{"line":2,"amount":32}]', ctx=ctx)
        self.assertEqual(saved, self.book.read_bytes())

    def test_plain_receipt_and_correction_only(self):
        receipt = self.record("batch", "--text", "早餐12，咖啡忘了多少钱", "--save-clear", plain=True)
        self.assertIn("咖啡", receipt)
        self.assertIn("待补", receipt)
        self.record("ride", "--text", "昨天打车36")
        result = self.record("fix", "--resume-operation", "ride", "--corrections", '[{"line":1,"amount":32}]')
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["batch_totals"]["expense"], 32)
        self.assertEqual(result["corrected"][0]["amount"], 32)
        self.assertEqual(len(repository.load(self.book)["transactions"]), 2)

    def test_matching_receipt_and_revision_in_another_book_cannot_accept_old_context(self):
        self.start()
        prior = context(self.book, "record")
        self.book = self.book.with_name("different.json")
        self.run_command("init", "--git-mode", "off")
        self.run_command("history", "split-local")
        self.start()
        self.assertEqual(context(self.book, "record")["revision"], prior["revision"])
        before = self.book.read_bytes()
        with self.assertRaises(SystemExit):
            self.record("answer", "--resume-operation", "first", "--answers", '[{"line":3,"amount":18}]', ctx=prior)
        self.assertEqual(before, self.book.read_bytes())

    def test_undo_of_initial_batch_drops_pending_amounts(self):
        self.start()
        self.run_command("proposal", "undo", "--operation", "first", "--apply")
        self.assertFalse(context(self.book, "record")["pending_entries"])
        with self.assertRaises(SystemExit):
            self.record("late", "--resume-operation", "first", "--answers", '[{"line":3,"amount":18}]')
        self.assertFalse(repository.load(self.book)["transactions"])

    def test_skipping_requires_explicit_confirmation_and_preserves_rows(self):
        self.start()
        before = self.book.read_bytes()
        for entry in ['{"line":3,"skip":1}', '{"line":3,"skip":false}', '{"line":3,"amount":5,"skip":true}']:
            with self.assertRaises(SystemExit):
                self.record("cancel", "--resume-operation", "first", "--answers", "[" + entry + "]")
        self.assertEqual(self.book.read_bytes(), before)
        rows = repository.load(self.book)["transactions"]
        result = self.record("cancel", "--resume-operation", "first", "--answers", '[{"line":3,"skip":true}]')
        self.assertEqual((result["skipped_lines"], result["count"], result["pending"]), ([3], 0, []))
        self.assertEqual(repository.load(self.book)["transactions"], rows)
        self.assertFalse(context(self.book, "record")["pending_entries"])
        self.assertFalse(self.start()["pending"])

    def test_undo_answer_reopens_pending_line_and_does_not_repeat_the_original_rows(self):
        self.start()
        args = ("--resume-operation", "first", "--answers", '[{"line":3,"amount":18}]')
        first = self.record("answer", *args)["added"][0]
        self.run_command("proposal", "undo", "--operation", "answer", "--apply")
        self.assertEqual(context(self.book, "record")["pending_entries"][0]["pending"][0]["line"], 3)
        second = self.record("answer-again", *args)["added"][0]
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(repository.load(self.book)["transactions"]), 3)
        coffee, = [h for h in repository.load(self.book)["habits"] if h["phrase"] == "咖啡"]
        self.assertEqual((coffee["count"], coffee["recent_amounts"]), (1, [18]))

    def test_undo_reopens_skips_alone_or_with_an_answer(self):
        self.record("batch", "--text", "早餐12，咖啡忘了多少钱，打车忘了多少钱", "--save-clear")
        for op, answers in [("skip", [{"line": 2, "skip": True}]),
                            ("both", [{"line": 2, "skip": True}, {"line": 3, "amount": 15}])]:
            self.record(op, "--resume-operation", "batch", "--answers", json.dumps(answers))
            self.run_command("proposal", "undo", "--operation", op, "--apply")
            pending = context(self.book, "record")["pending_entries"][0]["pending"]
            self.assertEqual([draft["line"] for draft in pending], [2, 3])
            self.assertEqual(len(repository.load(self.book)["transactions"]), 1)

    def test_correction_of_a_followup_keeps_the_original_group(self):
        self.start()
        self.record("answer", "--resume-operation", "first", "--answers", '[{"line":3,"amount":18}]')
        fixed = self.record("edit", "--resume-operation", "answer", "--corrections", '[{"line":3,"amount":19}]')
        self.assertEqual(fixed["batch_totals"]["expense"], 67)
        self.assertEqual(fixed["continued_from"], "first")
        self.assertFalse(context(self.book, "record")["pending_entries"])
        coffee, = [h for h in repository.load(self.book)["habits"] if h["phrase"] == "咖啡"]
        self.assertEqual(coffee["recent_amounts"], [19])

    def test_changed_default_never_assigns_an_unassigned_pending_purchase(self):
        self.start()
        self.run_command("account", "update", "--id", "acc_cash", "--default")
        row = self.record("resume", "--resume-operation", "first", "--answers", '[{"line":3,"amount":18}]')["added"][0]
        self.assertNotIn("account_id", row)
        self.assertNotIn("忘了", row.get("merchant", ""))
        self.assertNotIn("忘了", row.get("note", ""))
        self.assertEqual(row["field_evidence"]["amount"]["input"]["operation_id"], "resume")
