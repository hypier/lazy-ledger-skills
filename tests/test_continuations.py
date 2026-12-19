"""Continuation invariants after retirement of save-clear and resume-operation.

Incomplete rows stay with the caller. Re-preview the complete batch, address
corrections by transaction ID and use explicit import row skips. A failed
preview or an undone receipt cannot silently append a pending entry.
"""
from sqlite_entry_case import LedgerCase, account, purchase


class ContinuationTest(LedgerCase):
    def batch(self):
        return self.request("record", purchase("12"), purchase("36"), purchase(None))

    def test_answer_and_correction_are_atomic_and_receipt_scoped(self):
        req = self.batch()
        self.assertEqual(self.reject(req, "invalid_amount")["row"], 3)
        self.assertEqual(self.query()["total"], 0)
        self.record(purchase("59"))
        req["expected_revision"] = self.revision
        req["items"][1]["amount"] = "32"
        req["items"][2]["amount"] = "18"
        confirmed = self.confirmed(req)
        saved = self.commit(confirmed)
        self.assertEqual([r["cents"] for r in saved["rows"]], [1200, 3200, 1800])
        self.assertTrue(self.write(confirmed)["replayed"])
        self.assertEqual(self.query()["total"], 4)

    def test_structured_correction_keeps_original_indices_and_account(self):
        self.save("account", account())
        req = self.batch()
        req["items"][2]["account_id"] = "H"
        self.assertEqual(self.reject(req)["row"], 3)
        req["items"][2]["amount"] = "12.05"
        saved = self.commit(self.confirmed(req))
        self.assertEqual([d["row"] for d in saved["dispositions"]], [1, 2, 3])
        self.assertEqual(saved["balance_delta"], {"H": -1205})

    def test_reject_dependent_or_invalid_batch(self):
        for item in (purchase(kind="refund", original_id="missing"), purchase("0"), purchase("abc")):
            self.reject(self.request("record", purchase("12"), item))
        self.cli("record", "--save-clear", code=2)
        self.assertEqual(self.query()["total"], 0)

    def test_conflicting_changes_in_one_followup_save_nothing(self):
        one, two = self.record(purchase("12"), purchase("36"))
        self.reject(self.request("edit", dict(tx_id=one["id"], amount="10"), dict(tx_id=one["id"], amount="9")))
        self.assertEqual(self.query("summary")["totals"]["expense"], 4800)
        self.save("edit", dict(tx_id=one["id"], amount="10"), dict(tx_id=two["id"], amount="32"))
        self.assertEqual(self.query("summary")["totals"]["expense"], 4200)

    def test_duplicate_in_clear_rows_does_not_leave_a_pending_receipt(self):
        self.record(purchase("36"))
        self.assertEqual(self.reject(self.batch(), "likely_duplicate")["row"], 2)
        self.assertEqual(len(self.sql("SELECT op_id FROM operations")), 1)

    def test_pending_repayment_cannot_silently_settle_an_unrelated_advance(self):
        self.record(purchase("18", note="advance"))
        self.reject(self.request("record", purchase("20"), purchase(None, kind="income", note="repay")))
        self.assertEqual(self.query()["total"], 1)
        self.assertEqual(self.query()["rows"][0]["allocations"][0]["kind"], "expense")

    def test_invalid_line_stale_row_or_ambiguous_amount_never_partially_saves(self):
        row, = self.record(purchase())
        edit = dict(tx_id=row["id"], amount="35")
        for item in (dict(tx_id="unknown", amount="2"), dict(tx_id=row["id"], amount="1 or 2")):
            self.reject(self.request("edit", edit, item))
        confirmed = self.confirmed(self.request("edit", edit))
        self.save("edit", dict(edit, amount="36"))
        self.reject(confirmed, "stale_revision")
        self.assertEqual(self.query()["rows"][0]["cents"], 3600)

    def test_plain_receipt_and_correction_only(self):
        row, = self.record(purchase("36"))
        corrected, = self.save("edit", dict(tx_id=row["id"], amount="32"))["rows"]
        self.assertEqual((corrected["id"], corrected["cents"]), (row["id"], 3200))
        self.assertEqual(self.query()["total"], 1)

    def test_matching_revision_in_another_book_cannot_accept_old_context(self):
        other = self.root / "other.db"
        self.cli("init", "--book-id", "other", db=other)
        confirmed = self.confirmed(self.request("record", purchase()))
        self.write(confirmed, db=other, code=2)
        self.assertEqual(self.query(db=other)["total"], 0)

    def test_undo_of_initial_batch_drops_pending_amounts(self):
        row, = self.record(purchase(), op_id="first")
        self.save("undo", target_op_id="first")
        self.reject(self.request("edit", dict(tx_id=row["id"], amount="18")), "tx_not_found")
        self.cli("record", "--resume-operation", "first", code=2)
        self.assertEqual(self.query()["total"], 0)

    def test_skipping_requires_explicit_confirmation_and_preserves_rows(self):
        req = self.request("import", **self.parse())
        req["items"][0]["skip"] = 1
        self.reject(req)
        req["items"][0]["skip"] = True
        preview = self.write(req)
        self.assertEqual(preview["dispositions"], [{"row": req["items"][0]["row"], "status": "skipped"}])
        self.reject(dict(req, mode="confirm", dry_run=False, result_hash=preview["result_hash"]),
                    "confirmation_required")
        self.assertEqual(self.query()["total"], 0)

    def test_undo_answer_does_not_repeat_the_original_rows(self):
        self.record(purchase("12"), purchase("36"))
        req = self.confirmed(self.request("record", purchase("18")))
        self.commit(req)
        undone = self.save("undo", target_op_id=req["op_id"])
        self.assertEqual(self.write(req)["undone_by"], undone["op_id"])
        self.assertEqual(self.query()["total"], 2)

    def test_undo_of_import_allows_explicit_new_decision_on_skipped_rows(self):
        parsed = self.parse()
        parsed["items"].append(dict(purchase("7"), row=8, skip=True))
        parsed["controls"] = {"count": 2, "expense_cents": 1200}
        saved = self.save("import", **parsed)
        self.assertEqual([r["status"] for r in saved["dispositions"]], ["new", "skipped"])
        self.save("undo", target_op_id=saved["op_id"])
        parsed["items"][1]["skip"] = False
        self.save("import", **parsed)
        self.assertEqual(self.query()["total"], 2)

    def test_correction_of_a_followup_keeps_the_original_group(self):
        first, = self.record(purchase("12"))
        follow, = self.record(purchase("18"))
        self.save("edit", dict(tx_id=follow["id"], amount="19"))
        self.assertEqual({r["id"]: r["cents"] for r in self.query()["rows"]},
                         {first["id"]: 1200, follow["id"]: 1900})

    def test_changed_default_never_assigns_an_unassigned_pending_purchase(self):
        req = self.confirmed(self.request("record", purchase(account_id=None)))
        self.save("account", account(default=True))
        self.reject(req, "stale_revision")
        row, = self.record(*req["items"])
        self.assertIsNone(row["account_id"])
