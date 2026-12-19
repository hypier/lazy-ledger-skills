"""Linked and standalone refunds, reimbursements and recognition dates."""
import sys

from sqlite_entry_case import ROOT, LedgerCase, ScratchCase, account, purchase
import test_sqlite_migration_fixture as legacy

sys.path.insert(0, str(ROOT))
from tools import migrate_v2
from tools.v2_source import Rejected

ZERO = dict(expense=0, income=0, refund=0, net=0)


class RefundLinkTest(LedgerCase):
    def setUp(self):
        super().setUp()
        self.save("account", account())
        self.coffee = purchase("38", merchant="Cafe", account_id="H")
        self.refund = dict(self.coffee, kind="refund", occurred_at="2032-11-03")

    def linked(self, expense):
        return dict(self.refund, original_id=expense["id"],
                    allocations=[dict(kind="refund", part="credit", cents=3800, parent_tx=expense["id"],
                                      parent_part=expense["allocations"][0]["part"])])

    def unmatched(self):
        return self.sql("SELECT id FROM transactions WHERE kind='refund' AND original_id IS NULL")

    def test_confident_refund_is_linked_to_its_expense(self):
        expense, = self.record(self.coffee)
        self.reject(self.request("record", dict(self.refund, original_id=expense["id"])), "invalid_reference")
        receipt = self.save("record", self.linked(expense))
        refund, = self.query("transactions", "--start", "2032-11-03")["rows"]
        self.assertEqual(refund["original_id"], expense["id"])
        part, = refund["allocations"]
        self.assertEqual((part["kind"], part["parent_tx"], part["parent_part"]),
                         ("refund", expense["id"], expense["allocations"][0]["part"]))
        self.assertEqual(receipt["stats_delta"]["refund"], 3800)
        self.assertEqual(self.query("summary")["totals"], dict(income=0, expense=3800, refund=3800, net=0))
        self.assertEqual(self.unmatched(), [])
        self.assertEqual(self.query("summary")["counts"]["refund"], 1)
        self.reject(self.request("delete", tx_id=expense["id"]), "refund_exists")

    def test_orphan_refund_is_still_surfaced(self):
        refund, = self.record(self.refund)
        self.assertEqual(self.unmatched(), [{"id": refund["id"]}])
        self.assertEqual(self.query("summary")["totals"], dict(income=0, expense=0, refund=3800, net=3800))
        self.assertEqual(self.query("accounts")["totals"]["net_assets"], 3800)

    def test_ambiguous_refunds_are_not_linked(self):
        self.record(self.coffee, dict(self.coffee, occurred_at="2032-11-02"))
        refund, = self.record(self.refund)
        self.assertEqual(self.unmatched(), [{"id": refund["id"]}])
        self.assertIsNone(refund["allocations"][0]["parent_tx"])
        self.assertEqual(self.query("summary")["totals"]["net"], -3800)

    def test_refund_rejects_excess_and_wrong_currency_without_mutation(self):
        row, = self.record(purchase("10"))
        refund = purchase("11", kind="refund", occurred_at="2032-11-02", original_id=row["id"],
                          allocations=[dict(part="r", kind="refund", cents=1100, parent_tx=row["id"], parent_part="1")])
        self.reject(self.request("record", refund), "refund_exceeded")
        self.reject(self.request("record", dict(refund, currency="USD")), "invalid_amount")
        self.assertEqual(self.query()["total"], 1)

    def test_partial_repayment_and_dated_writeoff_agree_with_budget_and_balance(self):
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


def settled(amount):
    return [legacy.tx("advance", "expense", amount, "11-01", advance="settled",
                      advance_settlements=[dict(transaction_id="repaid", amount=amount)]),
            legacy.tx("repaid", "income", amount, "12-01", relation="reimbursement",
                      related_transaction_id="advance")]


class HistoricalEvents(ScratchCase):
    """Each destination starts absent. Convert the actual frozen package format."""
    def convert(self, rows, filename="history.json"):
        pkg = legacy.package()
        pkg["ledger"].update(imports=[], identity_aliases={}, transactions=rows)
        pkg["confirmed"].update(rows={}, merge={}, changes=["archive:retired", "role:" + legacy.W])
        path = self.root / filename
        digest = legacy.seal(path, pkg)
        result = migrate_v2.migrate(path, digest, self.db)
        self.assertEqual(result["revision"], 1)
        self.revision = 1
        return result


class AdvanceStateTest(HistoricalEvents):
    def test_advance_marked_open_and_excluded_from_expense(self):
        # A later reimbursement supplies the evidence to convert. In November
        # the cash has already left but only the coffee belongs in expenses.
        rows = settled(800)
        rows.append(legacy.tx("coffee", "expense", 38, "11-03"))
        self.convert(rows)
        november = self.query("summary", "--end", "2032-12-01")
        self.assertEqual(november["totals"], dict(income=0, expense=3800, refund=0, net=-3800))
        self.assertEqual(november["counts"]["expense"], 1)
        home, = self.query("accounts", "--account-id", "H", "--end", "2032-12-01")["rows"]
        self.assertEqual((home["outflow"], home["inflow"]), (83800, 0))
        self.assertEqual(self.query("budget", "--start", "2032-11-01", "--end", "2032-12-01")["rows"][0]["spent"],
                         3800)

    def test_explicit_advance_flag(self):
        # An unresolved advance must block conversion rather than become spending.
        with self.assertRaises(Rejected) as error:
            self.convert([legacy.tx("monitor", "expense", 1200, "11-01", advance="open")])
        self.assertEqual(error.exception.args[1]["check"], "open_advance")
        self.assertFalse(self.db.exists())
        self.initialize()
        self.reject(self.request("record", purchase("1200", advance="open")), "invalid_request")
        self.assertEqual(self.query("summary")["totals"], ZERO)

    def test_advance_settles_when_reimbursement_arrives(self):
        rows = settled(800)
        wrong = [rows[0], dict(rows[1], related_transaction_id="other"), legacy.tx("other", "expense", 800, "11-02")]
        with self.assertRaises(Rejected) as error:
            self.convert(wrong, "mismatched.json")
        self.assertEqual(error.exception.args[1]["check"], "advance_link")
        self.assertFalse(self.db.exists())
        self.convert(rows)
        actual = self.sql("SELECT t.id,t.kind,a.kind AS allocation,t.cents FROM transactions t "
                          "JOIN allocations a ON t.id=a.tx_id ORDER BY t.day")
        self.assertEqual(actual, [dict(id="advance", kind="expense", allocation="neutral", cents=80000),
                                  dict(id="repaid", kind="income", allocation="neutral", cents=80000)])
        self.assertEqual(self.query("summary")["totals"], ZERO)
        home, = self.query("accounts", "--account-id", "H")["rows"]
        self.assertEqual((home["inflow"], home["outflow"], home["balance"]), (80000, 80000, 10000))

    def test_writeoff_turns_advance_into_spending(self):
        self.convert([legacy.tx("loan", "expense", 200, "11-30", advance="written_off",
                                written_off_amount=200, writeoff_transaction_id="loss"),
                      legacy.tx("loss", "expense", 200, "12-02", None, balance_effect=False,
                                relation="writeoff", related_transaction_id="loan", category="loss")])
        self.assertEqual(self.query("summary", "--end", "2032-12-01")["totals"], ZERO)
        self.assertEqual(self.query("summary", "--start", "2032-12-01")["totals"]["expense"], 20000)
        row, = self.query()["rows"]
        self.assertEqual((row["id"], row["day"], row["allocations"][0]["recognized_on"]),
                         ("loan", "2032-11-30", "2032-12-02"))
        account_row, = self.query("accounts", "--account-id", "H", "--start", "2032-12-01")["rows"]
        self.assertEqual((account_row["outflow"], account_row["period_outflow"]), (20000, 0))
