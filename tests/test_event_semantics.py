"""Linked and standalone refunds, reimbursements and recognition dates."""
from sqlite_entry_case import LedgerCase, account, purchase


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
