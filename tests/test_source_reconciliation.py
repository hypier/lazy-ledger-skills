"""Cross-check imported evidence against the independent review and audit paths."""
import datetime
import json
import unittest

from sqlite_entry_case import LedgerCase, account, purchase as expense
from ledger_audit import audit
from ledger_insight import find_duplicate_suspected
from ledger_core import match
from ledger_core.domain.metrics import summarize
from ledger_core.domain.model import empty_ledger
from ledger_core.services import analysis, findings
from ledger_core.services.inspections import build_review_queue, doctor_report


BANK = "交易日期,摘要,支出金额,收入金额,余额,流水号\n"
WECHAT = "交易时间,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号\n"


def purchase(identity, **extra):
    return {"id": identity, "type": "expense", "amount": 28, "merchant": "饭馆",
            "category": "餐饮", "occurred_at": "2026-10-01", **extra}


class ReconciliationTest(LedgerCase):
    def setUp(self):
        super().setUp()
        self.save("account", account("B", name="银行卡"), account("K", name="信用卡", type="credit"),
                  account("W", name="微信零钱", type="wechat"), account("C", name="现金", type="cash"))

    def statement(self, text, provider="bank", payer=None, labels=None, code=0):
        flags = ["--provider", provider, "--format", "csv", "--stdin", "--issuer", "demo"]
        if payer:
            flags += ["--account-id", payer]
        if labels:
            flags += ["--accounts", json.dumps(labels)]
        return self.cli("parse", *flags, stdin=text.encode(), code=code)

    def test_statement_direction_is_not_household_income_or_consumption(self):
        data = self.statement(BANK + "2026-10-01,信用卡还款,800,,100,b1\n"
                                     "2026-10-02,本人账户间调拨到账,,300,400,b2\n", payer="B")
        self.assertEqual([(r["kind"], r["source_type"], r["refs"][0]["ref"]) for r in data["items"]],
                         [("transfer", "expense", "b1"), ("transfer", "income", "b2")])
        rejected = self.write(self.request("import", **data), code=2)
        self.assertIsNone(rejected["result_hash"])
        self.assertEqual(rejected["conflicts"][0]["code"], "route_mismatch")
        for row in data["items"]:
            conflict = self.reject(self.request("import", **dict(data, items=[row])), "route_mismatch")
            self.assertEqual(conflict["row"], row["row"])
        self.assertEqual(self.query()["total"], 0)

    def test_repayment_needs_two_confirmed_accounts_and_retains_original_direction(self):
        header = "共2笔\n支出：1笔，800元\n收入：1笔，300元\n" + BANK.strip() + ",account,to_account\n"
        data = self.statement(header + "2026-10-01,信用卡还款,800,,100,b1,银行卡,信用卡\n"
                                       "2026-10-02,同名转入,,300,400,b2,微信零钱,银行卡\n",
                              payer="B", labels={"银行卡": "B", "信用卡": "K", "微信零钱": "W"})
        receipt = self.save("import", **data)
        self.assertEqual([(r["kind"], r["account_id"], r["to_account_id"]) for r in receipt["rows"]],
                         [("transfer", "B", "K"), ("transfer", "W", "B")])
        self.assertEqual(receipt["balance_delta"], {"B": -50000, "K": 80000, "W": -30000})
        self.assertEqual(receipt["allocation_delta"], {"neutral": 110000})
        self.assertEqual(receipt["controls"]["expense_cents"], 80000)
        self.assertEqual(receipt["controls"]["income_cents"], 30000)
        self.assertEqual(self.query("summary")["totals"], dict(expense=0, income=0, refund=0, net=0))
        # A new export adds only a file-row locator. Keep the already confirmed source.
        incoming = BANK + "2026-10-02,同名转入,,300,400,b2\n"
        same = self.save("import", **self.statement(incoming, payer="B"))
        self.assertEqual(same["dispositions"][0]["status"], "link")
        self.assertEqual(same["rows"][0]["id"], receipt["rows"][1]["id"])
        self.assertEqual(same["rows"][0]["account_id"], "W")
        self.assertFalse(any(same["balance_delta"].values()))
        self.reject(self.request("import", **self.statement(incoming, payer="C")), "source_conflict")
        self.assertEqual(self.query()["total"], 2)

    def test_credit_repayment_without_source_is_reviewable(self):
        data = self.statement("消费日期,交易说明,入账金额,交易性质,交易号\n2026-10-02,信用卡还款,88,还款,c1\n",
                              "credit", "K")
        row, = data["items"]
        self.assertEqual(row["refs"], [{"namespace": "credit/demo", "ref": "c1"}])
        self.assertEqual((row["kind"], row["to_account_id"]), ("transfer", "K"))
        self.assertIsNone(row.get("account_id"))
        self.assertEqual(self.reject(self.request("import", **data), "route_mismatch")["row"], 2)
        self.assertEqual(self.query()["total"], 0)
        row["account_id"] = "B"
        self.assertEqual(self.save("import", **data)["balance_delta"], {"K": 8800, "B": -8800})

    def test_real_fee_and_payment_to_another_person_are_not_own_transfers(self):
        data = self.statement(BANK + "2026-10-01,信用卡还款手续费,3,,97,b1\n"
                                     "2026-10-02,转账给朋友,20,,77,b2\n", payer="B")
        receipt = self.save("import", **data)
        self.assertEqual([r["kind"] for r in receipt["rows"]], ["expense", "expense"])
        self.assertEqual(receipt["balance_delta"], {"B": -2300})
        self.assertEqual(self.query("summary")["totals"]["expense"], 2300)

    def test_distinct_wechat_orders_agree_across_all_checks(self):
        data = self.statement(WECHAT.strip() + ",category\n"
                              "2026-10-01 12:00:00,饭馆,午饭,支出,28,零钱,支付成功,wx1,餐饮\n"
                              "2026-10-01 12:01:00,饭馆,午饭,支出,28,零钱,支付成功,wx2,餐饮\n", "wechat", "W")
        self.assertEqual(self.save("import", **data)["balance_delta"], {"W": -5600})
        again = self.save("import", **data)
        self.assertEqual([d["status"] for d in again["dispositions"]], ["existing", "existing"])
        self.assertEqual(self.query("summary")["count"], 2)
        self.assertEqual(self.query("summary")["totals"]["expense"], 5600)
        # Keep the independent evidence checks on the actual imported orders.
        ledger = empty_ledger()
        batch, = self.sql("SELECT committed_us FROM operations WHERE action='import' ORDER BY revision LIMIT 1")
        created = datetime.datetime.fromtimestamp(batch["committed_us"] / 1e6, datetime.timezone.utc).isoformat()
        book, = self.sql("SELECT currency FROM meta")
        for saved in self.query()["rows"]:
            wx, = [r for r in saved["refs"] if r["namespace"] == "wechat"]
            ledger["transactions"].append(dict(id=saved["id"], type=saved["kind"], amount=saved["cents"] / 100,
                                               occurred_at=saved["day"], merchant=saved["merchant"],
                                               created_at=created, updated_at=created, currency=book["currency"],
                                               source=saved["source"], category=saved["category"],
                                               wechat_transaction_id=wx["ref"]))
        self.assertCountEqual([r["wechat_transaction_id"] for r in ledger["transactions"]], ["wx1", "wx2"])
        self.assertTrue(audit(ledger)["ok"])
        self.assertTrue(doctor_report(ledger)["ok"], doctor_report(ledger))
        self.assertFalse(find_duplicate_suspected(ledger["transactions"], datetime.date(2026, 10, 2)))
        self.assertNotIn("duplicate_suspected", {r["code"] for r in build_review_queue(ledger)})

    def test_explicit_link_fills_missing_account_without_overwriting_conflicts(self):
        wx = WECHAT + "2026-10-01,饭馆,午饭,支出,28,,支付成功,wx1\n"
        original, = self.save("import", **self.statement(wx, "wechat"))["rows"]
        self.assertIsNone(original["account_id"])
        bank = BANK + "2026-10-02,微信支付-饭馆,28,,72,b1\n"
        data = self.statement(bank, payer="B")
        conflict = self.reject(self.request("import", **data), "likely_duplicate")
        self.assertEqual(conflict["candidates"], [original["id"]])
        data["items"][0]["link_to"] = original["id"]
        linked = self.save("import", **data)
        self.assertEqual(linked["dispositions"][0]["status"], "link")
        self.assertEqual(linked["balance_delta"], {"B": -2800})
        self.assertEqual(linked["stats_delta"]["expense"], 0)
        stored, = self.query()["rows"]
        self.assertEqual((stored["id"], stored["account_id"]), (original["id"], "B"))
        self.assertEqual({(r["namespace"], r["ref"]) for r in stored["refs"] if not r["namespace"].startswith("row/")},
                         {("bank/demo", "b1"), ("wechat", "wx1")})
        before = self.snapshot()
        wrong = self.statement(bank, payer="C")
        self.reject(self.request("import", **wrong), "source_conflict")
        wrong["items"][0]["link_to"] = original["id"]
        self.reject(self.request("import", **wrong), "source_conflict")
        another = self.statement(wx.replace("wx1", "wx2"), "wechat")
        another["items"][0]["link_to"] = original["id"]
        self.reject(self.request("import", **another), "source_conflict")
        self.assertEqual(self.snapshot(), before)
        same = self.save("import", **self.statement(bank, payer="B"))
        self.assertEqual(same["dispositions"][0]["status"], "existing")
        self.assertEqual(same["balance_delta"]["B"], 0)

    def test_three_receipts_one_purchase_and_no_reassignment_to_a_different_card(self):
        self.save("account", account("card", type="credit", name="测试银行信用卡(0123)"))
        manual, = self.record(expense("28", merchant="饭馆", occurred_at="2026-10-01", category="餐饮"))
        wx = WECHAT + "2026-10-01,饭馆,午饭,支出,28,测试银行信用卡(0123),支付成功,wx1\n"
        bank = BANK + "2026-10-02,微信支付-饭馆,28,,72,b1\n"
        labels = {"测试银行信用卡(0123)": "card"}
        wrong = self.statement(wx, "wechat", "W", labels, code=2)
        self.assertEqual(wrong["conflicts"], [{"code": "route_mismatch", "row": 2}])
        payment = self.statement(wx, "wechat", labels=labels)
        charge = self.statement(bank, payer="card")
        for data in (payment, charge):
            self.reject(self.request("import", **data), "likely_duplicate")
            linked = dict(data, items=[dict(data["items"][0], link_to=manual["id"])])
            receipt = self.save("import", **linked)
            self.assertEqual(receipt["dispositions"][0]["status"], "link")
            self.assertEqual(receipt["rows"][0]["account_id"], "card")
            self.assertEqual(receipt["stats_delta"]["expense"], 0)
        sole, = self.query()["rows"]
        self.assertEqual((sole["id"], sole["channel"], sole["account_id"]), (manual["id"], "wechat", "card"))
        self.assertCountEqual(sole["refs"], [
            {"namespace": "wechat", "ref": "wx1"}, {"namespace": "bank/demo", "ref": "b1"},
            {"namespace": "row/" + payment["file_hash"], "ref": "2"},
            {"namespace": "row/" + charge["file_hash"], "ref": "2"},
        ])
        self.assertEqual(sole["allocations"], manual["allocations"])
        self.assertEqual(self.query("summary")["totals"]["expense"], 2800)
        self.assertEqual(self.query("accounts")["totals"]["owned"], -2800)
        for data in (payment, charge):
            again = self.save("import", **data)
            self.assertEqual(again["dispositions"][0]["status"], "existing")
            self.assertEqual(again["balance_delta"]["card"], 0)
        self.assertEqual(self.query()["rows"], [sole])

    def test_ambiguous_old_reference_does_not_select_the_last_row(self):
        wx = WECHAT + "2026-10-01,饭馆,午饭,支出,28,,支付成功,wx1\n"
        data = self.statement(wx, "wechat")
        # The UNIQUE constraint forbids constructing this legacy corruption in SQLite.
        incoming = match.normalize(data["items"][0], tz="Asia/Shanghai")
        candidates = [dict(incoming, id=key) for key in ("a", "b")]
        for order in (candidates, candidates[::-1]):
            decision = match.match(incoming, order)
            self.assertEqual((decision["status"], decision["reason"]), ("conflict", "source_conflict"))
            self.assertIsNone(decision["target_id"])
            self.assertEqual(decision["candidate_ids"], ["a", "b"])

        # Two legal owners pointed to by one import must also block the entire batch.
        original, = self.save("import", **data)["rows"]
        bank, = self.record(expense("29", refs=[dict(namespace="bank/demo", ref="b1")]))
        mixed = self.statement(WECHAT.strip() + ",bank_statement_ref\n"
                               "2026-10-01,饭馆,午饭,支出,28,,支付成功,wx1,b1\n", "wechat")
        before = self.snapshot()
        conflict = self.reject(self.request("import", **mixed), "source_conflict")
        self.assertCountEqual(conflict["candidates"], [original["id"], bank["id"]])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.query()["total"], 2)


class EvidenceTest(unittest.TestCase):
    def test_reading_all_refund_findings_does_not_modify_prior_decisions(self):
        ledger = empty_ledger()
        ledger["transactions"] = [purchase(str(i), type="refund") for i in range(11)]
        ledger["review_queue"] = [{"key": "gone", "status": "open"}]
        self.assertEqual(len(analysis.unmatched_refunds(ledger["transactions"], ledger["transactions"])), 8)
        issues = build_review_queue(ledger)
        self.assertEqual(sum(i["code"] == "unmatched_refund" for i in issues), 11)
        self.assertEqual(ledger["review_queue"], [{"key": "gone", "status": "open"}])

    def test_automatic_refund_links_still_require_one_candidate_within_tolerance(self):
        for values, matched in [([100], True), ([100, 100], False), ([96], True), ([95], False), ([106], False)]:
            expenses = [purchase(str(i), amount=value) for i, value in enumerate(values)]
            refund = purchase("refund", type="refund", amount=100)
            with self.subTest(values=values):
                self.assertEqual(bool(analysis.unmatched_refunds(expenses, [refund])), not matched)
                self.assertEqual(bool(analysis.link_unmatched_refunds({}, expenses, [refund])), matched)
                self.assertEqual(refund.get("related_transaction_id"), "0" if matched else None)

    def test_legacy_and_nested_refs_agree_even_when_financial_values_conflict(self):
        ledger = empty_ledger()
        ledger["transactions"] = [
            purchase("a", alipay_transaction_id="p1"),
            purchase("b", amount=50, sources=[{"provider": "alipay", "transaction_id": "p1"}]),
        ]
        self.assertEqual(audit(ledger)["duplicate_source_reference_count"], 1)
        self.assertIn("likely_duplicate", {i["code"] for i in doctor_report(ledger)["issues"]})
        self.assertIn("source_conflict", {i["code"] for i in build_review_queue(ledger)})

    def test_different_providers_cannot_disprove_a_duplicate(self):
        ledger = empty_ledger()
        ledger["transactions"] = [purchase("a", bank_statement_ref="b1"), purchase("b", credit_statement_ref="c1")]
        self.assertEqual(audit(ledger)["cross_source_candidate_count"], 1)
        self.assertIn("likely_duplicate", {i["code"] for i in doctor_report(ledger)["issues"]})

    def test_only_matching_confirmed_categories_quiet_old_scores(self):
        ledger = empty_ledger()
        for evidence, should_warn in [
            ({"kind": "user", "value": "餐饮"}, False),
            ({"kind": "user", "value": "其他"}, True),
            ({"kind": "correction", "value": "餐饮", "evidence": {"user_confirmed": True}}, False),
            ({"kind": "correction", "value": "餐饮", "evidence": {"reason": "automatic"}}, True),
        ]:
            with self.subTest(evidence=evidence):
                ledger["transactions"] = [purchase("a", confidence=0.6, field_evidence={"category": evidence})]
                self.assertEqual("low_confidence" in {i["code"] for i in build_review_queue(ledger)}, should_warn)
                self.assertEqual(bool(summarize(ledger["transactions"])["needs_review"]), should_warn)

    def test_summary_respects_a_deliberate_other_category(self):
        confirmed = purchase("a", category="其他", field_evidence={"category": {"kind": "user", "value": "其他"}})
        unknown = purchase("b", category="其他")
        self.assertEqual([r["id"] for r in summarize([confirmed, unknown])["needs_review"]], ["b"])

    def test_existing_transfer_warning_respects_resolution_and_reopens_on_new_evidence(self):
        ledger = empty_ledger()
        ledger["transactions"] = [purchase("a", note="信用卡还款")]
        item = next(i for i in build_review_queue(ledger) if i["code"] == "credit_repayment")
        ledger["review_queue"] = [findings.transition(item, "dismissed")]
        self.assertFalse(build_review_queue(ledger))
        ledger["transactions"][0]["amount"] = 150
        self.assertIn("credit_repayment", {i["code"] for i in build_review_queue(ledger)})
        ledger["transactions"][0]["excluded_from_totals"] = True
        self.assertFalse(build_review_queue(ledger))
