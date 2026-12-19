"""SQLite equivalents of the former runtime CLI regressions.

The portable boundary is a checked SQLite backup, never a mutable JSON bundle,
migration, profile, extension registry or Git remote. Partial reimbursements
are explicit neutral movements and dated allocations, with no advance inference.
"""
import json
from unittest.mock import patch

from sqlite_entry_case import LedgerCase, account, purchase


class CoreTest(LedgerCase):
    def test_context_is_neutral_and_reads_do_not_change_book(self):
        before = self.snapshot()
        self.assertEqual(self.sql("SELECT default_account_id FROM meta"), [{"default_account_id": None}])
        self.query("summary")
        self.query("accounts")
        self.assertEqual(before, self.snapshot())
        self.assertFalse((self.root / ".git").exists())

    def test_mixed_currency_is_refused(self):
        self.reject(self.request("record", purchase(), purchase("5", currency="USD")), "invalid_amount")
        self.assertEqual(self.query()["total"], 0)

    def test_force_init_cannot_erase_identity_or_configuration(self):
        self.save("account", account(default=True))
        before = self.snapshot()
        self.cli("init", "--book-id", "other", "--force", code=2)
        self.cli("init", "--book-id", "other", code=2)
        self.assertEqual(self.snapshot(), before)

    def test_same_directory_ledgers_have_independent_defaults(self):
        other = self.root / "other.db"
        self.cli("init", "--book-id", "other", db=other)
        self.save("account", account(default=True))
        sql = "SELECT default_account_id FROM meta"
        self.assertEqual(self.sql(sql), [{"default_account_id": "H"}])
        self.assertEqual(self.sql(sql, db=other), [{"default_account_id": None}])

    def test_confirmed_rules_survive_observation_and_keep_explicit_notes(self):
        self.save("rule", dict(match_key="Example", fixed_cents=1800, confirm=True))
        explicit, = self.record(purchase(note="keep this"))
        self.assertEqual((explicit["cents"], explicit["note"]), (317, "keep this"))
        item = purchase()
        del item["amount"]
        self.assertEqual(self.record(item)[0]["cents"], 1800)

    def test_disabled_and_expired_rules_never_supply_amount(self):
        self.save("rule", dict(match_key="A", fixed_cents=1, enabled=False, confirm=True),
                  dict(match_key="B", fixed_cents=1, expires_on="2001-01-01", confirm=True))
        for merchant in ("A", "B"):
            item = purchase(merchant=merchant)
            del item["amount"]
            self.reject(self.request("record", item), "invalid_amount")
        self.assertEqual(self.query()["total"], 0)

    def test_revision_and_external_change_guards(self):
        req = self.confirmed(self.request("record", purchase()))
        self.reject(dict(req, items=[purchase("20")]), "result_mismatch")
        self.record(purchase("10"))
        self.reject(req, "stale_revision")

    def test_settings_changes_invalidate_loaded_writer(self):
        req = self.confirmed(self.request("record", purchase()))
        self.save("settings", dict(display={"compact": True}))
        self.reject(req, "stale_revision")
        self.assertEqual(self.query()["total"], 0)

    def test_idempotent_add_and_stale_proposal(self):
        req = self.confirmed(self.request("record", purchase()))
        receipt = self.commit(req)
        self.assertEqual(self.write(req)["rows"], receipt["rows"])
        self.reject(dict(req, items=[purchase("10")]), "op_id_conflict")
        self.cli("proposal", "commit", code=2)
        self.assertEqual(self.query()["total"], 1)

    def test_exact_decimal_and_excluded_cash_flow(self):
        for value in (True, "NaN", "Infinity", "2.675"):
            self.reject(self.request("record", purchase(value)), "invalid_amount")
        self.save("account", account(opening_confirmed=False))
        self.record(purchase("2.68", account_id="H", excluded_from_totals=True,
                             allocations=[dict(part="n", kind="neutral", cents=268)]))
        self.assertEqual(self.query("summary")["totals"]["expense"], 0)
        cash, = self.query("accounts")["rows"]
        self.assertEqual(cash["balance"], -268)
        self.assertFalse(cash["opening_confirmed"])

    def test_partial_repayment_and_dated_writeoff_agree_with_budget_and_balance(self):
        self.save("account", account())
        self.record(purchase("100.10", account_id="H", occurred_at="2032-08-01", allocations=[
            dict(part="n", kind="neutral", cents=4005),
            dict(part="e", kind="expense", cents=6005, recognized_on="2032-10-01")]),
            purchase("40.05", kind="income", account_id="H", occurred_at="2032-09-01",
                     excluded_from_totals=True, allocations=[dict(part="n", kind="neutral", cents=4005)]))
        self.save("budget", dict(month="2032-10", amount="100"))
        self.assertEqual(self.query("accounts")["rows"][0]["balance"], -6005)
        self.assertEqual(self.query("summary", "--end", "2032-10-01")["totals"]["expense"], 0)
        october = ("--start", "2032-10-01", "--end", "2032-11-01")
        self.assertEqual(self.query("summary", *october)["totals"]["expense"], 6005)
        self.assertEqual(self.query("summary")["totals"]["income"], 0)
        self.assertEqual(self.query("budget", *october)["rows"][0]["spent"], 6005)

    def test_salary_or_vague_arrival_does_not_settle_equal_advance(self):
        self.record(purchase("8", note="advance", excluded_from_totals=True,
                             allocations=[dict(part="n", kind="neutral", cents=800)]),
                    purchase("8", kind="income", note="salary"))
        self.assertEqual(self.query("summary")["totals"]["income"], 800)
        self.assertEqual(self.sql("SELECT parent_tx FROM allocations WHERE parent_tx IS NOT NULL"), [])
        self.cli("advance", "settle", code=2)

    def test_refund_rejects_excess_and_wrong_currency_without_mutation(self):
        row, = self.record(purchase("10"))
        refund = purchase("11", kind="refund", occurred_at="2032-11-02", original_id=row["id"],
                          allocations=[dict(part="r", kind="refund", cents=1100, parent_tx=row["id"], parent_part="1")])
        self.reject(self.request("record", refund), "refund_exceeded")
        self.reject(self.request("record", dict(refund, currency="USD")), "invalid_amount")
        self.assertEqual(self.query()["total"], 1)

    def test_interrupted_write_rolls_back_before_read(self):
        from ledger_core import write
        req = self.confirmed(self.request("record", purchase()))
        with patch.object(write, "_log", side_effect=OSError("interrupted")) as log:
            self.write(req, code=2)
            log.assert_called_once()
        self.assertEqual(self.query()["total"], 0)
        self.assertEqual(self.commit(req)["revision"], 1)

    def test_record_uses_one_connection_and_reports_only_affected_balances(self):
        from ledger_core import db
        self.save("account", account(), account("other"))
        req = self.confirmed(self.request("record", purchase("27.65", account_id="H")))
        with patch.object(db, "connect", wraps=db.connect) as connect:
            receipt = self.commit(req)
            connect.assert_called_once()
        self.assertEqual(receipt["balance_delta"], {"H": -2765})
        self.assertTrue(self.write(req)["replayed"])

    def test_mixed_batch_receipt_matches_one_revision_and_portable_history(self):
        receipt = self.save("record", purchase("5"), purchase("7", kind="income"))
        data = json.loads(self.snapshot())
        self.assertEqual(data["revision"], 1)
        self.assertEqual(data["counts"]["transactions"], 2)
        self.assertEqual(data["tables"]["operations"][0]["receipt"], receipt)

    def test_snapshot_checks_prior_parts_and_history_identity(self):
        self.record(purchase())
        for table, field in (("allocations", "tx_id"), ("operations", "op_id")):
            data = json.loads(self.snapshot())
            data["tables"][table][0][field] = "wrong"
            self.cli("restore", "--stdin", db=self.root / "new.db", stdin=data, code=2)
            self.assertFalse((self.root / "new.db").exists())

    def test_portable_snapshot_survives_later_writes(self):
        self.record(purchase())
        before = self.snapshot()
        self.record(purchase("20"))
        other = self.root / "other.sqlite"
        self.cli("restore", "--stdin", db=other, stdin=before)
        self.assertEqual(self.query(db=other)["total"], 1)
        self.assertEqual(self.query()["total"], 2)

    def test_interrupted_restore_rejects_missing_tables(self):
        data = json.loads(self.snapshot())
        del data["tables"]["operations"]
        other = self.root / "other.sqlite"
        self.cli("restore", "--stdin", db=other, stdin=data, code=2)
        self.cli("restore", "--stdin", db=other, stdin=self.snapshot())
        self.assertEqual(self.query(db=other), self.query())

    def test_unknown_versions_or_malformed_collections_are_not_erased(self):
        original = self.snapshot()
        for change in (dict(format="future"), dict(tables=[])):
            self.cli("restore", "--stdin", stdin=json.loads(original) | change, db=self.root / "x.db", code=2)
        self.assertEqual(self.snapshot(), original)

    def test_optional_registry_is_retired_and_financial_change_is_refused(self):
        self.cli("schema", "register", "--name", "amount", code=2)
        self.reject(self.request("record", purchase(x_project="demo")))
        self.reject(self.request("record", purchase(cents=10)))

    def test_legacy_migration_is_outside_the_distribution(self):
        raw = b'{"transactions": [], "x_field": "keep"}'
        legacy = self.root / "legacy.json"
        legacy.write_bytes(raw)
        self.cli("migrate", "--apply", "--ledger", str(legacy), code=2)
        self.cli("restore", "--stdin", stdin=raw, db=self.root / "new.db", code=2)
        self.assertEqual(legacy.read_bytes(), raw)
        self.assertFalse((self.root / "new.db").exists())

    def test_local_history_is_isolated_and_undo_adds_revision(self):
        self.record(purchase(), op_id="first")
        self.save("undo", target_op_id="first")
        self.assertEqual(self.sql("SELECT revision,undo_of FROM operations ORDER BY revision"),
                         [{"revision": 1, "undo_of": None}, {"revision": 2, "undo_of": "first"}])
        self.assertEqual(self.query()["total"], 0)

    def test_backup_failure_does_not_repeat_the_saved_transaction(self):
        from ledger_core import backup
        req = self.confirmed(self.request("record", purchase()))
        self.commit(req)
        with patch.object(backup, "backup", side_effect=OSError("unavailable")):
            self.cli("backup", code=2)
        self.assertTrue(self.write(req)["replayed"])
        self.assertEqual(self.query()["total"], 1)

    def test_remote_configuration_is_retired(self):
        self.cli("history", "configure", "--mode", "remote", code=2)
        self.assertFalse((self.root / ".git").exists())

    def test_sync_is_retired_and_diverging_books_cannot_overwrite_each_other(self):
        self.record(purchase())
        before = self.snapshot()
        other = self.root / "fork.db"
        self.cli("restore", "--stdin", db=other, stdin=before)
        self.record(purchase("10"))
        self.cli("history", "sync", code=2)
        self.cli("restore", "--stdin", db=other, stdin=self.snapshot(), code=2)
        self.assertEqual(self.query(db=other)["total"], 1)
        self.assertEqual(self.query()["total"], 2)
