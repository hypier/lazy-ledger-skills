"""Local recording uses book/revision, operations and portable backup bytes.

No split JSON history, profile prose, background Git queue or automatic recovery
is exposed by this CLI. A restore always targets an unused scratch database.
"""
import json
import sys
from unittest.mock import patch

from sqlite_entry_case import LedgerCase, account, purchase


class DailyRecordTest(LedgerCase):
    def test_record_and_undo_do_not_load_history_or_ui(self):
        self.save("account", account("A"), account("B"))
        req = self.request("record", purchase("38", account_id="A"), purchase("36", account_id="B"))
        with patch.dict(sys.modules, {"ledger_server": None, "ledger_core.services.history": None}):
            confirmed = self.confirmed(req)
            receipt = self.commit(confirmed)
            self.assertEqual([r["cents"] for r in receipt["rows"]], [3800, 3600])
            self.assertEqual(receipt["balance_delta"], {"A": -3800, "B": -3600})
            self.assertTrue(self.write(confirmed)["replayed"])
        self.assertEqual(self.query()["total"], 2)
        self.save("undo", target_op_id=req["op_id"])
        self.assertEqual(self.query()["total"], 0)

    def test_wrong_context_invalid_item_and_corrupt_backup_leave_ledger_intact(self):
        before = self.snapshot()
        for item in (purchase(None), purchase(extra=True), purchase(True), purchase(kind="transfer"),
                     purchase(confidence=float("nan"))):
            self.reject(self.request("record", purchase("10"), item))
        self.reject(self.request("record", purchase(), book_id="different"))
        self.cli("restore", "--stdin", db=self.root / "new.db", stdin=before[:-10], code=2)
        self.assertEqual(before, self.snapshot())

    def test_active_rules_are_local_to_the_book_and_change_revision(self):
        old = self.confirmed(self.request("record", purchase()))
        self.save("rule", dict(match_key="Tea", category="Drink", confirm=True),
                  dict(match_key="Water", enabled=False, confirm=True))
        statement = "SELECT match_key FROM merchant_rules WHERE enabled=1"
        self.assertEqual(self.sql(statement), [{"match_key": "Tea"}])
        other = self.root / "other.db"
        self.cli("init", "--book-id", "other", db=other)
        self.assertEqual(self.sql(statement, db=other), [])
        self.reject(old, "stale_revision")

    def test_structured_batch_preserves_original_evidence_and_does_not_reparse_notes(self):
        rows = self.record(purchase("14", note="refund 200", source="voice"),
                           purchase("36", note="transfer 5", source="manual"))
        self.assertEqual([(r["note"], r["source"], r["kind"], r["cents"]) for r in rows],
                         [("refund 200", "voice", "expense", 1400), ("transfer 5", "manual", "expense", 3600)])

    def test_restore_recovers_only_the_selected_snapshot(self):
        self.record(purchase("14"))
        data = self.snapshot()
        self.record(purchase("20"))
        target = self.root / "recovered.db"
        self.cli("restore", "--stdin", db=target, stdin=data)
        self.assertEqual(self.query("summary", db=target)["totals"]["expense"], 1400)
        self.assertEqual(self.query("summary")["totals"]["expense"], 3400)

    def test_duplicate_confirmation_is_scoped_to_one_row(self):
        original, = self.record(purchase())
        distinct = purchase(distinct_from=[original["id"]])
        self.reject(self.request("record", purchase(), allow_duplicate=True))
        self.reject(self.request("record", distinct, purchase()), "likely_duplicate")
        self.record(distinct)
        self.assertEqual(self.query()["total"], 2)

    def test_corrupt_snapshot_never_replaces_history(self):
        self.record(purchase())
        original = self.snapshot()
        corrupt = json.loads(original)
        corrupt["tables"]["operations"][0]["op_id"] = "tamper"
        self.cli("restore", "--stdin", stdin=corrupt, code=2)
        target = self.root / "new.db"
        self.cli("restore", "--stdin", stdin=corrupt, db=target, code=2)
        self.assertFalse(target.exists())
        self.assertEqual(self.snapshot(), original)

    def test_snapshots_are_exact_ordered_and_retryable(self):
        for n in range(1, 4):
            req = self.confirmed(self.request("record", purchase(str(n))))
            self.commit(req)
            data = self.snapshot()
            self.assertTrue(self.write(req)["replayed"])
            self.assertEqual(data, self.snapshot())
            self.assertEqual([op["revision"] for op in json.loads(data)["tables"]["operations"]],
                             list(range(1, n + 1)))

    def test_recover_interrupted_snapshot_and_reject_wrong_book_token(self):
        request = self.confirmed(self.request("record", purchase()))
        self.reject(dict(request, book_id="other"))
        self.commit(request)
        target = self.root / "new.db"
        data = self.snapshot()
        self.cli("restore", "--stdin", stdin=data[:20], db=target, code=2)
        self.cli("restore", "--stdin", stdin=data, db=target)
        self.assertTrue(self.write(request, db=target)["replayed"])
        self.assertEqual(self.query(db=target)["total"], 1)
