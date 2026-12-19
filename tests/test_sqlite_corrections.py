"""Correction and undo regressions on isolated, synthetic SQLite books."""

import sqlite3
from unittest.mock import patch

from test_sqlite_core import LedgerCase, sample
from test_sqlite_integration import movement, part
from ledger_core import db, write


class Corrections(LedgerCase):
    def test_manual_default_is_a_fallback_only_for_ordinary_household_records(self):
        purchase = sample(refs=[], source="manual")
        del purchase["account_id"]
        unsourced = {k: v for k, v in purchase.items() if k != "source"}
        self.assertIsNone(self.preview("unsourced", items=[unsourced])["rows"][0]["account_id"])
        self.assertEqual(self.preview("house", items=[purchase])["balance_delta"], {"H": -317})
        self.assertEqual(self.save("house", items=[purchase])["rows"][0]["account_id"], "H")
        self.save("cash", items=[dict(purchase, account_id=None, amount="2")])
        self.save("external", items=[dict(purchase, source="bank", amount="3")])
        self.assertEqual(self.view("accounts")["unknown_count"], 2)
        self.assertEqual(self.code(self.preview("move", items=[
            dict(purchase, kind="transfer", to_account_id="K")])), "route_mismatch")
        self.save("work-default", "account", [dict(id="W", name="Work", type="bank", role="work", default=True)])
        trial = self.preview("income", items=[dict(purchase, kind="income")])
        self.assertIsNone(trial["rows"][0]["account_id"])

    def test_undo_checks_live_writers_even_when_the_value_changed_back(self):
        tx = self.save("purchase", items=[sample(amount="10")])["rows"][0]["id"]
        for op, amount in (("first", "20"), ("second", "30"), ("third", "20")):
            self.save(op, "edit", [dict(tx_id=tx, amount=amount)])
        self.save("note", "edit", [dict(tx_id=tx, note="retain")])
        rev = db.revision(self.conn)
        blocked = self.preview("early", "undo", target_op_id="first")
        self.assertEqual(self.code(blocked), "undo_conflict")
        self.assertEqual(blocked["conflicts"][0]["blocking_op_ids"], ["third", "second"])
        self.assertEqual(db.revision(self.conn), rev)
        self.assertEqual(self.view("summary")["totals"]["expense"], 2000)
        self.undo("third")
        self.undo("second")
        row, = self.undo("first")["rows"]
        self.assertEqual((row["cents"], row["note"]), (1000, "retain"))
        self.roundtrip()

    def test_undo_amount_rechecks_duplicates_but_unrelated_fields_stay_independent(self):
        item = sample(amount="10", refs=[], merchant="shop")
        tx = self.save("a", items=[item])["rows"][0]["id"]
        self.save("amount", "edit", [dict(tx_id=tx, amount="20")])
        other = self.save("b", items=[item])["rows"][0]["id"]
        edit = self.preview("normal", "edit", [dict(tx_id=tx, amount="10")])
        self.assertEqual(self.code(edit), "likely_duplicate")
        undo = self.preview("rollback", "undo", target_op_id="amount")
        self.assertEqual(self.code(undo), "likely_duplicate")
        self.assertEqual(undo["conflicts"][0]["candidates"], [other])
        self.assertEqual(self.view("summary")["totals"]["expense"], 3000)
        self.undo("b")
        self.undo("amount")
        self.save("category", "edit", [dict(tx_id=tx, category="food")])
        self.save("memo", "edit", [dict(tx_id=tx, note="receipt kept")])
        self.save("distinct", items=[dict(item, distinct_from=[tx])])
        self.assertIsNone(self.undo("category")["rows"][0]["category"])
        self.assertIsNone(self.undo("memo")["rows"][0]["note"])
        self.assertEqual(self.view("summary")["totals"]["expense"], 2000)

    def test_undo_evidence_rechecks_cash_identity(self):
        original = self.save("a", items=[sample(refs=[])])["rows"][0]
        self.save("proof", "link", [dict(tx_id=original["id"], refs=sample("A")["refs"])])
        other = self.save("b", items=[sample("B")])["rows"][0]["id"]
        trial = self.preview("remove", "undo", target_op_id="proof")
        self.assertEqual(self.code(trial), "likely_duplicate")
        self.assertEqual(trial["conflicts"][0]["candidates"], [other])
        self.undo("b")
        self.assertEqual(self.undo("proof")["rows"], [original])

    def test_undo_account_link_cannot_collapse_two_separate_cash_routes(self):
        item = sample(account_id=None, refs=[])
        tx = self.save("a", items=[item])["rows"][0]["id"]
        self.save("fund", "link", [dict(tx_id=tx, account_id="H")])
        other = self.save("b", items=[dict(item, account_id="K")])["rows"][0]["id"]
        trial = self.preview("clear", "undo", target_op_id="fund")
        self.assertEqual(self.code(trial), "likely_duplicate")
        self.assertEqual(trial["conflicts"][0]["candidates"], [other])
        self.assertEqual(self.view("accounts")["unknown_count"], 0)

    def test_split_recognition_is_retained_unless_explicitly_cleared_or_replaced(self):
        self.save("member", "settings", [dict(members={"M": "one"})])
        self.save("limit", "budget", [dict(cents=5000)])
        loss = part("expense", 8000)
        neutral = part("neutral", 2000)
        purchase = sample(amount="100", allocations=[dict(loss, recognized_on="2032-12-02"), neutral])
        original, = self.save("loss", items=[purchase])["rows"]
        item = dict(tx_id=original["id"], allocations=[dict(loss, member_id="M"), neutral])
        assigned = self.save("assign", "split", [item])
        row, = assigned["rows"]
        self.assertEqual(row["allocations"][0]["recognized_on"], "2032-12-02")
        self.assertEqual(assigned["stats_delta"]["budgets"], {"2032-12": {"": 0}})
        self.assertEqual(self.view("summary", start="2032-12-01", member_id="M")["totals"]["expense"], 8000)
        self.assertEqual(self.view("accounts", end="2032-12-01")["totals"]["owned"], -10000)
        for op, change in (
                ("clear", [dict(loss, member_id="M", recognized_on=None), neutral]),
                ("rename", [dict(loss, part="other"), neutral]),
                ("replace", [dict(loss, part="neutral"), dict(neutral, part="expense")])):
            with self.subTest(op=op):
                result = self.save(op, "split", [dict(item, allocations=change)])
                self.assertTrue(all(a["recognized_on"] is None for a in result["rows"][0]["allocations"]))
                self.assertEqual(result["stats_delta"]["budgets"], {"2032-11": {"": 8000}, "2032-12": {"": -8000}})
                self.assertEqual(self.undo(op)["rows"], [row])
        self.assertEqual(self.undo("assign")["rows"], [original])
        self.assertEqual([r["remaining"] for r in self.view("budget")["rows"]], [5000, -3000])
        self.roundtrip()

    def test_correct_internal_transfer_keeps_both_legs_and_evidence(self):
        item = sample(kind="transfer", amount="500", to_account_id="K")
        original, = self.save("move", items=[item])["rows"]
        change = dict(tx_id=original["id"], amount="540")
        trial = self.preview("correct", "edit", [change])
        self.assertEqual(trial["conflicts"], [])
        self.assertEqual(trial["balance_delta"], {"H": -4000, "K": 4000})
        self.assertEqual(trial["allocation_delta"], {"neutral": 4000})
        row, = self.save("correct", "edit", [change])["rows"]
        expected = dict(original, cents=54000, allocations=[dict(original["allocations"][0], cents=54000)])
        self.assertEqual(row, expected)
        self.assertEqual(self.view("summary")["count"], 0)
        self.assertEqual([a["balance"] for a in self.view("accounts")["rows"]], [-54000, 54000])
        self.assertEqual(self.undo("correct")["rows"], [original])
        self.direct("work", "account", [dict(id="W", type="bank", role="work", name="work")])
        work = movement("income", "transfer", "11-02", part("earned", 500), account_id="W", to_account_id="H")
        receipt, = self.save("received", items=[work])["rows"]
        invalid = self.preview("change-work", "edit", [dict(tx_id=receipt["id"], amount="6")])
        self.assertEqual(self.code(invalid), "invalid_allocation")
        self.roundtrip()

    def test_settlement_swap_checks_final_links_and_is_reversible(self):
        incoming = movement("in", "income", "11-01",
                            dict(part("custody", 5000), part="C1"), dict(part("custody", 5000), part="C2"))
        root = self.save("in", items=[incoming])["rows"][0]["id"]
        first = dict(part("pay", 1000, (root, "C1")), part="P1")
        second = dict(part("pay", 3000, (root, "C2")), part="P2")
        paid, = self.save("paid", items=[movement("pay", "expense", "11-02", first, second)])["rows"]
        before = [{k: v for k, v in p.items() if k != "tx_id"} for p in paid["allocations"]]
        change = dict(tx_id=paid["id"], evidence="corrected receipt", previous_allocations=before,
                      allocations=[dict(first, parent_part="C2"), dict(second, parent_part="C1")])
        bad = dict(change, allocations=[first, dict(second, parent_part="C1")])
        self.assertEqual(self.code(self.preview("invalid", "settle", [bad])), "invalid_allocation")
        trial = self.preview("swap", "settle", [change])
        self.assertEqual(trial["conflicts"], [])
        self.assertEqual(trial["balance_delta"], {"H": 0})
        prior = self.view("work_funds")
        self.assertEqual([r["custody_open"] for r in prior["rows"]], [4000, 2000])
        request = self.confirmed("swap", "settle", [change])
        with patch.object(write, "_log", side_effect=sqlite3.OperationalError("synthetic log failure")):
            failed = write.write(request, False, conn=self.conn)
        self.assertFalse(failed["saved"])
        self.assertEqual(db.revision(self.conn), request["expected_revision"])
        self.assertEqual(self.view("work_funds"), prior)
        saved = write.write(request, False, conn=self.conn)
        self.assertTrue(saved["saved"], saved)
        self.assertEqual(saved["rows"], trial["rows"])
        self.assertEqual([r["custody_open"] for r in self.view("work_funds")["rows"]], [2000, 4000])
        self.assertEqual(self.undo("swap")["rows"], [paid])
        self.assertEqual([r["custody_open"] for r in self.view("work_funds")["rows"]], [4000, 2000])
        self.roundtrip()

    def test_budget_undo_checks_successors_and_returns_the_full_inverted_update(self):
        budget = dict(month="", category="food", cents=20000)
        self.save("template", "budget", [budget])
        self.save("increase", "budget", [dict(budget, cents=30000)])
        self.save("decrease", "budget", [budget])
        blocked = self.preview("early", "undo", target_op_id="template")
        self.assertEqual(self.code(blocked), "undo_conflict")
        self.assertEqual(blocked["conflicts"][0]["blocking_op_ids"], ["decrease", "increase"])
        change, = self.undo("decrease")["config_changes"]
        self.assertEqual(change, dict(table="budgets", key=["", "food"], before=budget,
                                      after=dict(budget, cents=30000)))
        self.roundtrip()

    def test_undo_restores_deleted_configuration_and_previews_default_change(self):
        rule, = self.save("rule", "rule", [dict(match_key="cafe", category="food", confirm=True)])["rows"]
        self.save("clear", "rule", [dict(match_key="cafe", delete=True, confirm=True)])
        self.assertEqual(self.undo("clear")["config_changes"], [
            dict(table="merchant_rules", key=["cafe"], before=None, after=rule)])
        account, = self.save("new-default", "account", [dict(id="S", name="S", type="bank", default=True)])["rows"]
        preview = self.preview("reverse", "undo", target_op_id="new-default")
        changes = {c["table"]: c for c in preview["config_changes"]}
        self.assertEqual(changes["accounts"], dict(table="accounts", key=["S"], before=account, after=None))
        self.assertEqual(changes["meta"]["before"]["default_account_id"], "S")
        self.assertEqual(changes["meta"]["after"]["default_account_id"], "H")
        self.assertEqual(self.undo("new-default")["config_changes"], preview["config_changes"])
        self.roundtrip()

    def test_config_undo_reports_full_before_after_in_preview_commit_and_replay(self):
        budget = dict(month="", category="food", cents=20000)
        for op, action, item, table in (
                ("template", "budget", budget, "budgets"),
                ("rule", "rule", dict(match_key="cafe", confirm=True, fixed_cents=300), "merchant_rules"),
                ("other", "account", dict(id="S", name="savings", type="bank"), "accounts"),
                ("member", "settings", dict(members={"M": "one"}), "meta"),
                ("observation", "reconcile", dict(scope_key=["account", ["H"]], observed_on="2032-11-01",
                                                  cents=1234), "balance_observations")):
            with self.subTest(table=table):
                row, = self.save(op, action, [item])["rows"]
                preview = self.preview("reverse-" + op, "undo", target_op_id=op)
                change, = preview["config_changes"]
                self.assertEqual((change["table"], change["key"]), (table, list(db.key(table, row))))
                self.assertEqual(change["before"], row)
                self.assertEqual(change["after"], dict(row, settings={}) if table == "meta" else None)
                request = self.confirmed("reverse-" + op, "undo", target_op_id=op)
                saved = write.write(request, False, conn=self.conn)
                self.assertTrue(saved["saved"], saved)
                replay = write.write(request, False, conn=self.conn)
                self.assertTrue(replay["replayed"])
                self.assertEqual(saved["config_changes"], [change])
                self.assertEqual(replay["config_changes"], [change])
        self.roundtrip()
