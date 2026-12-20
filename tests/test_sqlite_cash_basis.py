"""Cash-day receipts, reimbursements and optional pass-through amounts."""
from test_sqlite_core import LedgerCase, sample
from ledger_core.adapters.commands import parse_request


class CashBasis(LedgerCase):
    def test_cash_dates_and_cross_account_pass_through(self):
        spend = sample("trip", amount="1200", category="出差")
        reimbursed = sample("repay", kind="income", category="报销收入", amount="1200",
                            occurred_at="2032-12-02", account_id="K")
        paid = sample("paid", amount="3000", pass_through="3000")
        received = sample("received", kind="income", account_id="K", amount="5000",
                          pass_through="3000", occurred_at="2032-12-01")
        receipt = self.save("cash", items=[spend, paid, received, reimbursed])
        self.assertEqual(receipt["balance_delta"], {"H": -420000, "K": 620000})
        self.assertEqual(receipt["stats_delta"]["owned"], 200000)
        self.assertEqual(receipt["stats_delta"]["custody_open"], 0)
        nov = self.view("summary", end="2032-12-01")
        self.assertEqual(nov["totals"], dict(income=0, expense=120000, refund=0, net=-120000))
        self.assertEqual(nov["budgets"], {"2032-11": {"": 120000, "出差": 120000}})
        dec = self.view("summary", start="2032-12-01")
        self.assertEqual(dec["categories"]["income"], {"未分类": 200000, "报销收入": 120000})
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 0)
        row, = self.view("transactions", basis="income", exact_category="未分类")["rows"]
        self.assertEqual((row["cents"], row["report_cents"]), (500000, 200000))
        self.assertEqual(self.view("transactions")["total"], 4)
        self.undo("cash")
        self.assertEqual(self.view("transactions")["total"], 0)

    def test_reclassify_existing_cash_in_one_reversible_batch(self):
        self.save("originals", items=[sample("one", amount="30"),
                                      sample("two", kind="income", amount="50", account_id="K")])
        before = self.view("transactions")
        items = [dict(tx_id=t["id"], pass_through="30") for t in before["rows"]]
        trial = self.preview("mark", "split", items)
        self.assertEqual(trial["conflicts"], [])
        self.assertEqual(before, self.view("transactions"))
        saved = self.save("mark", "split", items)
        self.assertEqual(saved["balance_delta"], {"H": 0, "K": 0})
        self.assertEqual(saved["stats_delta"]["owned"], 0)
        self.assertEqual(saved["stats_delta"]["net"], 0)
        self.assertEqual(self.view("summary")["totals"], dict(income=2000, expense=0, refund=0, net=2000))
        for new, old in zip(self.view("transactions")["rows"], before["rows"]):
            self.assertEqual({k: new[k] for k in old if k not in {"allocations", "excluded_from_totals"}},
                             {k: old[k] for k in old if k not in {"allocations", "excluded_from_totals"}})
        self.save("restore", "split", [dict(i, pass_through="0") for i in items])
        self.assertEqual(self.view("transactions"), before)
        self.undo("restore")
        self.undo("mark")
        self.assertEqual(self.view("transactions"), before)

    def test_does_not_overwrite_advanced_allocations_or_bypass_links(self):
        self.save("members", "settings", [dict(members={"M": "one"})])
        advanced = [dict(part="trip", kind="expense", cents=317, recognized_on="2032-12-02")]
        saved = self.save("existing", items=[sample("dated", allocations=advanced),
                                              sample("named", member_id="M"), sample("linked"),
                                              sample("multiple", allocations=[dict(part=str(i), kind="expense", cents=c)
                                                                              for i, c in enumerate([200, 117])])])
        linked = saved["rows"][2]["id"]
        self.save("refund", items=[sample("refund", kind="refund", original_id=linked, occurred_at="2032-11-02",
                                         allocations=[dict(part="refund", kind="refund", cents=317,
                                                           parent_tx=linked, parent_part="1")])])
        for i, row in enumerate(saved["rows"]):
            result = self.preview("attempt", "split", [dict(tx_id=row["id"], pass_through="1")])
            self.assertEqual(self.code(result), "refund_exists" if i == 2 else "invalid_allocation")
        for change in [dict(pass_through=v) for v in ("3.18", "0", "-1", "0.001", 1, None)] + [
            dict(kind="transfer", to_account_id="K"), dict(kind="refund"), dict(work_source="X"),
            dict(excluded_from_totals=0), dict(allocations=advanced)]:
            item = dict(sample("bad", pass_through="1"), **change)
            self.assertIn(self.code(self.preview("bad", items=[item])), ("invalid_amount", "invalid_allocation"))

    def test_correct_whole_pass_through_without_converting_it_to_an_expense(self):
        row, = self.save("cash", items=[sample(pass_through="3.17")])["rows"]
        edit = dict(tx_id=row["id"], amount="4.17")
        result = self.save("fix", "edit", [edit])
        self.assertEqual(result["balance_delta"], {"H": -100})
        self.assertEqual(self.view("summary")["totals"]["expense"], 0)
        self.assertEqual(result["rows"][0]["allocations"][0]["cents"], 417)
        self.assertEqual(self.code(self.preview("bad", "edit", [dict(edit, kind="income")])), "invalid_allocation")

    def test_import_keeps_controls_and_does_not_silently_change_pass_through(self):
        data = ("交易日期,摘要,支出金额,收入金额,流水号\n2032-02-01,入账,,800,001\n"
                "2032-02-02,同名转入,,900,002\n2032-02-03,同名转入,,700,003\n").encode()
        packet = parse_request(self.path, data, provider="bank", format="csv", options=dict(account_id="H", issuer="I"))
        a, b, c = packet["items"]
        a["pass_through"] = "10"
        b["work_receipt"] = dict(source="公司", earned="200", remainder="neutral")
        c["work_receipt"] = dict(source="公司", earned="0", remainder="neutral")
        result = self.save("import-1", "import", **packet)
        self.assertEqual(result["controls"]["income_cents"], 240000)
        self.assertEqual(result["balance_delta"], {"H": 240000})
        self.assertEqual(result["stats_delta"]["income"], 99000)
        self.assertEqual(result["stats_delta"]["owned"], 240000)
        self.assertEqual(self.view("work_funds")["income"], 20000)
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 0)
        repeat = self.preview("repeat", "import", **packet)
        self.assertEqual(repeat["conflicts"], [])
        self.assertTrue(all(d["status"] == "existing" for d in repeat["dispositions"]))
        a["pass_through"] = "20"
        self.assertEqual(self.code(self.preview("different", "import", **packet)), "source_conflict")
