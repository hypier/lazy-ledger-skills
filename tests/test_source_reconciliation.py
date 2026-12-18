"""Cross-check imported evidence against the independent review and audit paths."""
import datetime
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ledger_audit import audit
from ledger_insight import find_duplicate_suspected
from ledger_core.domain.metrics import summarize
from ledger_core.domain.model import empty_ledger
from ledger_core.services import analysis, findings, imports, proposals
from ledger_core.services.inspections import build_review_queue, doctor_report
from ledger_core.storage import repository


BANK = "交易日期,摘要,支出金额,收入金额,余额,流水号\n"
WECHAT = "交易时间,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号\n"


def purchase(identity, **extra):
    return {"id": identity, "type": "expense", "amount": 28, "merchant": "饭馆",
            "category": "餐饮", "occurred_at": "2026-10-01", **extra}


class ReconciliationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.json"
        repository.save(self.path, repository.load(self.path))

    def plan(self, text, **options):
        statement = self.path.with_suffix(".csv")
        statement.write_text(text)
        return imports.prepare(self.path, statement, **options)

    def commit(self, plan):
        self.assertTrue(plan["ready"], plan["review"])
        proposals.commit(self.path, plan["proposal"])
        return repository.load(self.path)

    def test_statement_direction_is_not_household_income_or_consumption(self):
        plan = self.plan(BANK + "2026-10-01,信用卡还款,800,,100,b1\n"
                                "2026-10-02,本人账户间调拨到账,,300,400,b2\n", account="银行卡")
        self.assertFalse(plan["ready"])
        self.assertNotIn("proposal", plan)
        self.assertEqual([item["source"]["transaction_id"] for item in plan["review"]], ["b1", "b2"])
        self.assertEqual([r["type"] for r in plan["preview_rows"]], ["transfer", "transfer"])
        self.assertEqual(repository.load(self.path)["transactions"], [])

    def test_repayment_needs_two_confirmed_accounts_and_retains_original_direction(self):
        header = BANK.strip() + ",account,to_account\n"
        text = header + "2026-10-01,信用卡还款,800,,100,b1,银行卡,信用卡\n" + \
            "2026-10-02,同名转入,,300,400,b2,微信零钱,银行卡\n"
        ledger = self.commit(self.plan(text, account="银行卡"))
        self.assertEqual([r["type"] for r in ledger["transactions"]], ["transfer", "transfer"])
        self.assertEqual(summarize(ledger["transactions"])["totals"]["net"], 0)
        self.assertTrue(self.plan(BANK + "2026-10-02,同名转入,,300,400,b2\n", account="银行卡")["ready"])
        self.assertFalse(self.plan(BANK + "2026-10-02,同名转入,,300,400,b2\n", account="现金")["ready"])

    def test_credit_repayment_without_source_is_reviewable(self):
        plan = self.plan("消费日期,交易说明,入账金额,交易性质,交易号\n2026-10-02,信用卡还款,88,还款,c1\n",
                         account="信用卡")
        self.assertFalse(plan["ready"])
        self.assertEqual(plan["review"][0]["source"]["raw"]["交易号"], "c1")

    def test_real_fee_and_payment_to_another_person_are_not_own_transfers(self):
        ledger = self.commit(self.plan(BANK + "2026-10-01,信用卡还款手续费,3,,97,b1\n"
                                              "2026-10-02,转账给朋友,20,,77,b2\n"))
        self.assertEqual(summarize(ledger["transactions"])["totals"]["expense"], 23)

    def test_distinct_wechat_orders_agree_across_all_checks(self):
        ledger = self.commit(self.plan(WECHAT + "2026-10-01 12:00:00,饭馆,午饭,支出,28,零钱,支付成功,wx1\n"
                                               "2026-10-01 12:01:00,饭馆,午饭,支出,28,零钱,支付成功,wx2\n"))
        self.assertTrue(audit(ledger)["ok"])
        self.assertTrue(doctor_report(ledger)["ok"], doctor_report(ledger))
        self.assertFalse(find_duplicate_suspected(ledger["transactions"], datetime.date.today()))
        self.assertFalse(any(r["code"] == "duplicate_suspected" for r in ledger["review_queue"]))

    def test_explicit_link_fills_missing_account_without_overwriting_conflicts(self):
        ledger = self.commit(self.plan(WECHAT + "2026-10-01,饭馆,午饭,支出,28,,支付成功,wx1\n"))
        identity = ledger["transactions"][0]["id"]
        bank = BANK + "2026-10-02,微信支付-饭馆,28,,72,b1\n"
        self.assertFalse(self.plan(bank, account="银行卡")["ready"])
        linked = self.commit(self.plan(bank, links={"2": identity}, account="银行卡"))
        self.assertEqual(len(linked["transactions"]), 1)
        self.assertEqual(linked["transactions"][0]["account_id"], "acc_bank")
        self.assertEqual(len(linked["transactions"][0]["sources"]), 2)
        self.assertFalse(self.plan(bank, links={"2": identity}, account="现金")["ready"])
        self.assertFalse(self.plan(bank, account="现金")["ready"])
        self.assertTrue(self.plan(bank, account="银行卡")["ready"])
        another = WECHAT + "2026-10-01,饭馆,午饭,支出,28,,支付成功,wx2\n"
        self.assertFalse(self.plan(another, links={"2": identity})["ready"])

    def test_three_receipts_one_purchase_and_no_reassignment_to_a_different_card(self):
        ledger = repository.load(self.path)
        ledger["accounts"].append({"id": "card", "type": "credit", "name": "测试银行信用卡(0123)"})
        repository.save(self.path, ledger)
        proposal = proposals.prepare(self.path, {"reason": "fixture", "operations": [
            {"action": "add", "after": purchase("manual")}]})
        proposals.commit(self.path, proposal)
        wx = WECHAT + "2026-10-01,饭馆,午饭,支出,28,测试银行信用卡(0123),支付成功,wx1\n"
        bank = BANK + "2026-10-02,微信支付-饭馆,28,,72,b1\n"
        links = {"2": "manual"}
        self.assertFalse(self.plan(wx, links=links, account="微信零钱")["ready"])
        ledger = self.commit(self.plan(wx, links=links))
        self.assertEqual(ledger["transactions"][0]["account_id"], "card")
        ledger = self.commit(self.plan(bank, links=links, account="card"))
        self.assertEqual(len(ledger["transactions"]), 1)
        self.assertEqual(len(ledger["transactions"][0]["sources"]), 2)
        self.assertEqual(summarize(ledger["transactions"])["totals"]["expense"], 28)
        self.assertEqual(self.plan(wx)["proposal"]["operations"], [])
        self.assertEqual(self.plan(bank)["proposal"]["operations"], [])

    def test_ambiguous_old_reference_does_not_select_the_last_row(self):
        ledger = repository.load(self.path)
        ledger["transactions"] = [purchase(i, wechat_transaction_id="wx1") for i in ("a", "b")]
        repository.save(self.path, ledger)
        wx = WECHAT + "2026-10-01,饭馆,午饭,支出,28,,支付成功,wx1\n"
        self.assertFalse(self.plan(wx)["ready"])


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
