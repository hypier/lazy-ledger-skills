"""Statement decisions through the shared SQLite preview, confirmation and replay path."""
from copy import deepcopy

from test_sqlite_core import LedgerCase
from ledger_core import db, write
from ledger_core.adapters.commands import parse_request


BANK = "交易日期,摘要,支出金额,收入金额,流水号,account_id,to_account_id\n"
CARD = "交易日期,摘要,支出金额,收入金额,流水号,交易性质\n"
WX = "交易时间,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号\n"


class ImportReview(LedgerCase):
    def parse(self, text, provider="bank", account="H", issuer="I"):
        options = dict(account_id=account) if account else {}
        if provider in ("bank", "credit"):
            options["issuer"] = issuer
        return parse_request(self.path, text.encode(), provider=provider, format="csv", options=options)

    def test_work_receipt_on_household_statement(self):
        statement = ("共2笔\n收入：2笔，10020元\n" + BANK +
                     "2032-02-01,同名转入,,10000,001,,\n"
                     "2032-02-01,其他收入,,20,002,,\n")
        packet = self.parse(statement)
        incoming, other = packet["items"]
        self.assertEqual(self.code(self.preview("plain", "import", **packet)), "route_mismatch")
        self.assertTrue(incoming["work_receipt_eligible"] and other["work_receipt_eligible"])
        incoming["work_receipt"] = dict(source="工行工作款", account_id="H", earned="10000.01")
        self.assertEqual(self.code(self.preview("large", "import", **packet)), "invalid_amount")
        incoming["work_receipt"]["earned"] = "6000"
        receipt = self.save("work", "import", **packet)
        self.assertEqual(receipt["balance_delta"], {"H": 1002000})
        self.assertEqual(receipt["controls"]["income_cents"], 1002000)
        self.assertEqual(receipt["stats_delta"]["income"], 602000)
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 400000)
        again = self.preview("again", "import", **self.parse(statement))
        self.assertEqual(again["dispositions"][0]["status"], "existing")
        self.assertFalse(any(again["balance_delta"].values()))
        incoming["work_receipt"]["earned"] = "0"
        self.assertEqual(self.code(self.preview("different", "import", **packet)), "source_conflict")

    def test_dual_columns_preserve_payment_direction_and_refund(self):
        packet = self.parse("共2笔\n收入：2笔，545元\n" + CARD +
                            "2032-02-01,自动还款,,500,004,还款\n"
                            "2032-02-01,消费退款,,45,005,退款\n", "credit", "K")
        repayment, _ = packet["items"]
        self.assertFalse(any(r.get("work_receipt_eligible") for r in packet["items"]))
        self.assertEqual([r["source_type"] for r in packet["items"]], ["income", "income"])
        self.assertEqual([r["kind"] for r in packet["items"]], ["transfer", "refund"])
        self.assertEqual(repayment["to_account_id"], "K")
        self.assertNotIn("account_id", repayment)
        self.assertEqual(self.code(self.preview("pending", "import", **packet)), "route_mismatch")
        self.assertEqual(self.view("transactions")["total"], 0)
        repayment["account_id"] = "H"
        receipt = self.save("card", "import", **packet)
        self.assertEqual(receipt["balance_delta"], {"H": -50000, "K": 54500})
        self.assertEqual(receipt["controls"]["income_cents"], 54500)
        self.assertEqual(self.view("summary")["totals"], dict(income=0, refund=4500, net=4500, expense=0))

    def test_explicit_payment_debit_fee_and_inconsistent_refund(self):
        packet = self.parse(CARD + "2032-02-01,自动还款,500,,004,还款\n"
                                   "2032-02-01,还款手续费,1,,005,支出\n")
        payment, fee = packet["items"]
        self.assertEqual((payment["kind"], payment["account_id"], payment["source_type"]),
                         ("transfer", "H", "expense"))
        self.assertNotIn("to_account_id", payment)
        self.assertEqual(fee["kind"], "expense")
        with self.assertRaisesRegex(ValueError, "confirmation_required"):
            self.parse(CARD + "2032-02-01,消费退款,45,,005,退款\n")

    def test_repayment_fees_are_expenses_even_under_repayment_heading(self):
        packet = self.parse(CARD + "2032-02-01,信用卡还款手续费,1,,005,还款\n"
                                   "2032-02-01,还款服务费,2,,006,还款\n")
        self.assertEqual([item["kind"] for item in packet["items"]], ["expense", "expense"])
        self.assertEqual(self.save("fees", "import", **packet)["stats_delta"]["expense"], 300)
        with self.assertRaisesRegex(ValueError, "confirmation_required"):
            self.parse(CARD + "2032-02-01,自动还款失败,500,,007,还款\n")

    def test_unknown_transfer_side_is_reviewed_before_pairing(self):
        initial = dict(kind="transfer", occurred_at="2032-01-01", amount="100", account_id="H",
                       to_account_id="K", refs=[dict(namespace="bank/I", ref="001")])
        target = self.save("old", items=[initial])["rows"][0]["id"]
        packet = self.parse(BANK + "2032-01-01,同名转入,,100,002,H,K\n", account="K")
        pending = self.preview("unknown", "import", **packet)
        self.assertEqual(self.code(pending), "likely_duplicate")
        self.assertEqual(pending["conflicts"][0]["candidates"], [target])

    def test_pair_transfer_sides_in_both_orders_and_preserve_independent_orders(self):
        out = self.parse(BANK + "2032-01-01,同名转出,100,,001,H,K\n")
        inc = self.parse(BANK + "2032-01-01,同名转入,,100,002,H,K\n", account="K")
        other = self.parse(BANK + "2032-01-01,同名转出,100,,003,H,K\n")
        for n, (a, b) in enumerate(((out, inc), (inc, out))):
            first = self.save(f"first{n}", "import", **a)["rows"][0]["id"]
            trial = self.preview("second", "import", **b)
            self.assertEqual(self.code(trial), "likely_duplicate")
            self.assertEqual(trial["conflicts"][0]["candidates"], [first])
            decision = deepcopy(b)
            decision["items"][0]["link_to"] = first
            receipt = self.save(f"pair{n}", "import", **decision)
            self.assertEqual(receipt["dispositions"][0]["status"], "link")
            self.assertFalse(any(receipt["balance_delta"].values()))
            refs = receipt["rows"][0]["refs"]
            self.assertEqual(sorted(r["ref"] for r in refs if r["namespace"] == "bank/I"), ["001", "002"])
            for packet in (out, inc):
                replay = self.preview("again", "import", **packet)
                self.assertEqual(replay["dispositions"][0]["status"], "existing")
            self.assertEqual(self.view("transactions")["total"], 1)
            clash = deepcopy(other)
            clash["items"][0]["link_to"] = first
            self.assertEqual(self.code(self.preview("blocked", "import", **clash)), "source_conflict")
            self.assertEqual(self.save(f"other{n}", "import", **other)["balance_delta"], {"H": -10000, "K": 10000})
            self.undo(f"other{n}")
            self.undo(f"pair{n}")
            self.assertEqual(self.code(self.preview("unpaired", "import", **b)), "likely_duplicate")
            self.undo(f"first{n}")

    def test_opposite_sides_can_be_marked_distinct_in_one_batch(self):
        packet = self.parse(BANK + "2032-01-01,同名转出,100,,001,H,K\n"
                                   "2032-01-01,同名转入,,100,002,H,K\n", account=None)
        preview = self.preview("batch", "import", **packet)
        self.assertEqual(self.code(preview), "likely_duplicate")
        packet["items"][1]["distinct_from"] = preview["conflicts"][0]["candidates"]
        self.assertEqual(self.save("batch", "import", **packet)["balance_delta"], {"H": -20000, "K": 20000})

    def test_shared_serial_can_prove_both_legs_and_undo_one_leg(self):
        out = self.parse(BANK + "2032-01-01,同名转出,100,,001,H,K\n")
        inc = self.parse(BANK + "2032-01-01,同名转入,,100,001,H,K\n", account="K")
        other = self.parse(BANK + "2032-01-01,同名转入,,100,002,H,K\n", account="K")
        self.assertEqual(self.save("debit", "import", **out)["transfer_sides"], [["bank/I", "001", "expense"]])
        credit = self.save("credit", "import", **inc)
        self.assertEqual(credit["transfer_sides"], [["bank/I", "001", "income"]])
        self.assertFalse(any(credit["balance_delta"].values()))
        self.assertEqual(self.preview("separate", "import", **other)["dispositions"][0]["status"], "new")
        self.undo("credit")
        self.assertEqual(self.code(self.preview("unpaired", "import", **other)), "likely_duplicate")

    def test_distinct_platform_ids_can_share_an_unscoped_order_number(self):
        packet = self.parse(WX + "2032-03-01,甲店,面包,支出,3,银行卡,支付成功,W01,001\n"
                                 "2032-03-01,乙店,矿泉水,支出,3,银行卡,支付成功,W02,001\n", "wechat")
        saved = self.save("shops", "import", **packet)
        self.assertEqual(saved["stats_delta"]["expense"], 600)
        self.assertEqual(self.save("again", "import", **packet)["stats_delta"]["expense"], 0)
        changed = deepcopy(packet)
        changed["items"][0]["refs"][1]["ref"] = "002"
        self.assertEqual(self.code(self.preview("invalid", "import", **changed)), "source_conflict")

    def test_merchant_order_number_alone_does_not_merge_unrelated_purchases(self):
        text = ("共2笔\n支出：2笔，6元\n" + WX +
                "2032-03-01,甲店,面包,支出,3,银行卡,支付成功,/,001\n"
                "2032-03-01,乙店,矿泉水,支出,3,银行卡,支付成功,/,001\n")
        packet = self.parse(text, "wechat")
        preview = self.preview("shops", "import", **packet)
        self.assertEqual(self.code(preview), "likely_duplicate")
        self.assertEqual(preview["conflicts"][0]["row"], 5)
        resolved = deepcopy(packet)
        resolved["items"][1]["distinct_from"] = preview["conflicts"][0]["candidates"]
        saved = self.save("shops", "import", **resolved)
        self.assertEqual(saved["controls"]["expense_cents"], 600)
        self.assertEqual(saved["stats_delta"]["expense"], 600)
        self.assertEqual([r["merchant"] for r in saved["rows"]], ["甲店", "乙店"])
        self.assertEqual([r["refs"] for r in saved["locators"]], [["001"], ["001"]])
        replay = self.save("same", "import", **packet)
        self.assertEqual([r["status"] for r in replay["dispositions"]], ["existing", "existing"])
        self.assertEqual(self.view("transactions")["total"], 2)
        self.assertEqual(self.view("summary")["totals"]["expense"], 600)
        self.undo("shops")
        self.assertEqual(self.code(self.preview("repeat", "import", **packet)), "likely_duplicate")

    def initial(self, receipt):
        tables = {t: [db.decode(r) for r in self.conn.execute(f"SELECT * FROM {t}")]
                  for t in ("meta", "accounts")}
        self.conn.close()
        self.path = self.root / "migrated.db"
        write.load_initial(self.path, tables, receipt=receipt)
        self.conn = db.connect(self.path)
        self.addCleanup(self.conn.close)

    def test_old_deletion_same_file_and_strong_reference_on_another_export(self):
        raw = WX + "2032-03-01,甲店,面包,支出,3,银行卡,支付成功,W01,001\n"
        packet = self.parse(raw, "wechat")
        self.initial(dict(historical_deletions=[dict(deleted_id="old", provider="wechat", transaction_id="W01",
                                                      file_hash=packet["file_hash"], row=2)]))
        for p in (packet, self.parse(raw + "\n", "wechat")):
            r = self.preview("old", "import", **p)
            self.assertEqual(self.code(r), "deleted_match")
            self.assertEqual(r["conflicts"][0]["blocking_op_ids"], ["init"])
        packet["items"][0]["skip"] = True
        self.save("skip", "import", **packet)
        self.assertEqual(self.view("transactions")["total"], 0)

    def test_old_deletion_missing_details_warns_without_blocking_other_rows(self):
        self.initial(dict(coverage=dict(historical_deletions=49)))
        packet = self.parse(BANK + "2032-01-01,消费,100,,001,H,\n")
        result = self.preview("review", "import", **packet)
        self.assertEqual(result["historical_deletions_unverified"], 49)
        direct = dict(self.request("direct", "import", **packet), mode="direct")
        self.assertEqual(self.code(write.write(direct, False, conn=self.conn, allow_direct=True)),
                         "confirmation_required")
        self.assertEqual(self.save("review", "import", **packet)["historical_deletions_unverified"], 49)

    def test_deleted_platform_reference_is_also_reserved_for_manual_record_and_link(self):
        self.initial(dict(coverage=dict(historical_deletions=2),
                          historical_deletions=[dict(deleted_id="old", provider="wechat", transaction_id="W01",
                                                     file_hash="a"*64, row=2)]))
        purchase = dict(kind="expense", occurred_at="2032-02-03", amount="9", account_id="H")
        manual = self.direct("manual", items=[purchase])
        self.assertNotIn("historical_deletions_unverified", manual)
        target = manual["rows"][0]["id"]
        refs = [dict(namespace="wechat", ref="W01")]
        for action, item in (("record", dict(purchase, refs=refs, distinct_from=[target])),
                             ("link", dict(tx_id=target, refs=refs))):
            trial = self.preview("reserved", action, [item])
            self.assertEqual(self.code(trial), "deleted_match")
            self.assertEqual(trial["conflicts"][0]["blocking_op_ids"], ["init"])
        safe = self.direct("separate", items=[dict(purchase, amount="4", refs=[dict(namespace="wechat", ref="W02")])])
        self.assertNotIn("historical_deletions_unverified", safe)
        self.assertEqual(self.view("transactions")["total"], 2)

    def test_old_deletion_unknown_issuer_is_not_a_strong_match(self):
        self.initial(dict(coverage=dict(historical_deletions=1),
                          historical_deletions=[dict(deleted_id="old", provider="bank", transaction_id="001",
                                                     file_hash="a"*64, row=2)]))
        packet = self.parse(BANK + "2032-01-01,消费,100,,001,H,\n")
        trial = self.preview("old", "import", **packet)
        self.assertEqual(trial["historical_deletions_unverified"], 1)
        self.assertEqual(trial["historical_deletion_rows"], [2])
        self.assertEqual(trial["conflicts"], [])
        other = self.parse(BANK + "2032-01-01,消费,100,,002,H,\n")
        self.assertNotIn("historical_deletions_unverified", self.preview("other", "import", **other))

    def test_no_locator_or_verified_id_counts_as_missing_even_when_an_entry_is_present(self):
        self.initial(dict(coverage=dict(historical_deletions=2), historical_deletions=[
            dict(deleted_id="weak", provider="normalized", transaction_id="001", file_hash=None, row=None)]))
        packet = self.parse(BANK + "2032-01-01,消费,100,,001,H,\n")
        result = self.preview("weak", "import", **packet)
        self.assertEqual(result["historical_deletions_unverified"], 2)
        self.assertNotIn("historical_deletion_rows", result)
        self.assertEqual(result["conflicts"], [])

    def test_unbatched_deletion_never_invents_a_row_and_still_reserves_strong_numbers(self):
        packet = self.parse(BANK + "2032-01-01,消费,100,,001,H,\n")
        self.initial(dict(historical_deletions=[
            dict(deleted_id="A", provider="wechat", transaction_id="WX", file_hash=packet["file_hash"]),
            dict(deleted_id="B", provider="bank", transaction_id="002", issuer="I", row=2),
            dict(deleted_id="C", provider="bank", transaction_id="003")]))
        ordinary = self.preview("unrelated", "import", **packet)
        self.assertEqual(ordinary["conflicts"], [])
        self.assertNotIn("historical_deletions_unverified", ordinary)
        wx = self.parse(WX + "2032-03-01,甲店,面包,支出,3,银行卡,支付成功,WX,001\n", "wechat")
        self.assertEqual(self.code(self.preview("wx", "import", **wx)), "deleted_match")
        bank = self.parse(BANK + "2032-01-01,消费,100,,002,H,\n")
        self.assertEqual(self.code(self.preview("bank", "import", **bank)), "deleted_match")
        unscoped = self.parse(BANK + "2032-01-01,消费,100,,003,H,\n")
        self.assertEqual(self.preview("unknown", "import", **unscoped)["historical_deletion_rows"], [2])
