"""Read-only reconciliation and change attribution using only synthetic data."""
import copy
import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ledger_core.domain.model import empty_ledger
from ledger_core.services import checkup, common, findings, imports, proposals
from ledger_core.services.inspections import build_review_queue
from ledger_core.storage import repository


def row(key, amount, day="2026-10-04", **fields):
    return {"id": key, "type": "expense", "category": "餐饮", "account_id": "acc_bank", "currency": "CNY",
            "occurred_at": day, "amount": amount, **fields}


class ReviewExplanationsTest(unittest.TestCase):
    def setUp(self):
        self.ledger = repository.Ledger(empty_ledger())
        self.ledger.profile = {}
        self.rows = self.ledger["transactions"]
        clock = patch.object(checkup, "local_today", return_value=datetime.datetime(2026, 10, 18))
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def test_month_explains_one_off_offset_without_calling_unmarked_expenses_routine(self):
        self.rows.extend([row("before", 3800.01, "2026-09-01"), row("now", 3600.01),
                          row("fix", 800, tags=["一次性"], category="维修"),
                          row("later", 700, "2026-10-19")])
        before = copy.deepcopy(self.ledger)
        report = checkup.month_check(self.ledger)
        explanation = report["comparison"]["explanation"]
        self.assertEqual((explanation["one_off_delta"], explanation["other_delta"]), (800, -200))
        self.assertIn("已记录", explanation["summary"])
        self.assertIn("减少", explanation["summary"])
        self.assertIn("800.00", explanation["summary"])
        self.assertIn("200.00", explanation["summary"])
        self.assertIsNone(explanation["drivers"][0]["count_effect"])
        self.assertIsNone(explanation["drivers"][0]["average_effect"])
        self.assertEqual(explanation["drivers"][0]["current"]["ids"], ["fix"])
        self.assertEqual(checkup.month_check(self.ledger, exclude=["fix"])["comparison"]["explanation"]["one_off_delta"], 0)
        self.assertEqual(self.ledger, before)

    def test_quantity_and_average_use_unrounded_prices_and_reconcile(self):
        self.rows.extend([row("a", 30, "2026-09-01"), row("b", 31, "2026-09-02"), row("c", 39, "2026-09-03")])
        self.rows.extend(row(str(i), 25 + i, f"2026-10-0{i}") for i in range(1, 6))
        report = checkup.month_check(self.ledger)
        driver, = report["comparison"]["explanation"]["drivers"]
        self.assertEqual(driver["delta"], 40)
        self.assertEqual(driver["count_effect"], 66.67)
        self.assertEqual(driver["average_effect"], -26.67)
        self.assertIn("3 笔", driver["reason"])
        self.assertIn("5 笔", driver["reason"])
        self.assertIn("均价", driver["reason"])
        self.assertIn("66.67", driver["reason"])
        self.assertIn("26.67", driver["reason"])

    def test_explanation_limits_and_ambiguous_transactions(self):
        self.rows.append(row("current", 500, note="信用卡还款"))
        self.assertIsNone(checkup.month_check(self.ledger)["comparison"]["explanation"])
        self.rows.append(row("prior", 50, "2026-09-01"))
        result = checkup.month_check(self.ledger)
        explanation = result["comparison"]["explanation"]
        self.assertIn("待核", explanation["summary"])
        self.assertEqual(explanation["flagged_ids"], ["current"])
        self.assertEqual(explanation["flagged_delta"], 500)
        self.assertTrue(result["comparison"]["limitations"])
        self.assertEqual(checkup.month_check(self.ledger, exclude=["current"])["review"], [])

    def test_clamped_comparison_does_not_include_the_extra_day_in_attribution(self):
        self.clock.return_value = datetime.datetime(2024, 3, 30)
        self.rows.extend([row("base", 45, "2024-02-29"), row("current", 47, "2024-03-29"),
                          row("after", 60, "2024-03-30", note="信用卡还款")])
        report = checkup.month_check(self.ledger)
        self.assertEqual(report["totals"]["expense"], 107)
        self.assertEqual(report["comparison"]["explanation"]["flagged_ids"], [])
        self.assertIn("2024-03-29", report["comparison"]["explanation"]["summary"])

    def test_contiguous_statement_periods_and_remaining_categories(self):
        self.rows.append(row("base", 1, "2026-09-01", source="bank", category="其他"))
        self.rows.extend(row(key, n, source="bank", category=key) for n, key in enumerate("甲乙丙丁", 2))
        self.ledger["imports"] = [
            {"provider": "bank", "coverage": {"start": "2026-09-01", "end": "2026-10-03"}},
            {"provider": "bank", "coverage": {"start": "2026-10-04", "end": "2026-10-19"}},
        ]
        result = checkup.month_check(self.ledger)["comparison"]
        self.assertFalse(result["coverage"]["unverified_providers"])
        self.assertFalse(result["previous_coverage"]["unverified_providers"])
        explanation = result["explanation"]
        self.assertEqual(len(explanation["drivers"]), 3)
        self.assertEqual(sum(d["delta"] for d in explanation["drivers"]) + explanation["remaining_category_delta"],
                         result["delta"]["expense"])
        self.ledger["imports"][1]["coverage"]["start"] = "2026-10-05"
        report = checkup.month_check(self.ledger)
        self.assertEqual(report["coverage"]["unverified_providers"], ["bank"])
        self.assertEqual(checkup.checkup(self.ledger, code="statement_mismatch")["issue_count"], 0)

    def test_observation_uses_historical_values_and_respects_scope_and_decision(self):
        item = {"account_id": "acc_bank", "reported_balance": 80, "book_balance": 90, "scope_confirmed": True}
        self.ledger["imports"] = [{"provider": "user-confirmed-balance-observation", "observed_on": "2026-10-05",
                                   "observations": [item]}]
        self.rows.extend([row("past", 10), row("later", 12, "2026-10-10")])
        self.ledger["accounts"][3].update(opening_confirmed=True, opening_balance=100)
        args = dict(account="银行卡", month="2026-10", code="balance_difference")
        before = copy.deepcopy(self.ledger)
        report = checkup.checkup(self.ledger, **args)
        issue = report["groups"][0]["items"][0]
        self.assertEqual(issue["facts"]["book_minus_reported"], 10)
        self.assertEqual(report["current_accounts"][0]["later_ids"], ["later"])
        self.assertEqual(report["current_accounts"][0]["balance"], 78)
        self.assertEqual(before, self.ledger)
        for other in [{"month": "2026-09"}, {"account": "现金"}, {"source": "wechat"}]:
            self.assertEqual(checkup.checkup(self.ledger, **{**args, **other})["issue_count"], 0)
        self.assertEqual(checkup.checkup(self.ledger, month="2026-09")["current_accounts"], [])
        decision = next(i for i in build_review_queue(self.ledger) if i["key"] == issue["key"])
        self.ledger["review_queue"] = [findings.transition(decision, "dismissed")]
        self.assertEqual(checkup.checkup(self.ledger, **args)["issue_count"], 0)
        item["reported_balance"] = 89
        self.assertIn("reopened", checkup.checkup(self.ledger, **args)["groups"][0]["items"][0])
        item["scope_confirmed"] = False
        self.assertEqual(checkup.checkup(self.ledger, **args)["issue_count"], 0)
        self.assertTrue(checkup.checkup(self.ledger, **args)["current_accounts"][0]["limitations"])

    def test_missing_observation_basis_does_not_imply_a_cash_shortfall(self):
        self.ledger["imports"] = [{"provider": "user-confirmed-cash-balance", "observed_on": "2026-10-05",
                                   "observations": [{"account_id": "acc_bank", "confirmed_cash_balance": 40,
                                                     "scope_confirmed": True}]}]
        self.rows.append(row("later", 12, "2026-10-07"))
        report = checkup.checkup(self.ledger, account="acc_bank", code="balance_difference")
        self.assertEqual(report["issue_count"], 0)
        self.assertTrue(report["current_accounts"][0]["limitations"])

    def test_statement_is_checked_by_original_lines_with_exclusions_and_reimports(self):
        with tempfile.TemporaryDirectory() as folder:
            path, source = Path(folder) / "synthetic.json", Path(folder) / "statement.csv"
            repository.save(path, repository.load(path))
            source.write_text("交易时间,交易对方,收/支,金额(元),当前状态,交易单号\n"
                              "2026-10-03,午饭,支出,20,支付成功,wx1\n2026-10-05,早餐,支出,8,交易取消,wx2\n")
            plan = imports.prepare(path, source, expected_count=2, expected_total=28, account="银行卡")
            self.assertTrue(plan["ready"])
            proposals.commit(path, plan["proposal"])
            ledger = repository.load(path)
            self.assertEqual(imports.prepare(path, source, account="银行卡")["proposal"]["operations"], [])
            self.assertEqual(checkup.checkup(ledger, code="statement_mismatch")["issue_count"], 0)
            self.assertNotIn("raw", json.dumps(ledger["imports"]))
            ledger["transactions"][0]["amount"] = 22
            report = checkup.checkup(ledger, code="statement_mismatch", source="wechat", account="acc_bank")
            issue = report["groups"][0]["items"][0]
            self.assertEqual(issue["amount"], 2)
            self.assertEqual(issue["facts"]["line"], 2)
            old = next(i for i in build_review_queue(ledger) if i["key"] == issue["key"])
            ledger["review_queue"] = [findings.transition(old, "resolved")]
            self.assertEqual(checkup.checkup(ledger, code="statement_mismatch")["issue_count"], 0)
            ledger["transactions"] = []
            before = copy.deepcopy(ledger)
            issue = checkup.checkup(ledger, month="2026-10", code="statement_mismatch")["groups"][0]["items"][0]
            self.assertEqual(issue["amount"], 20)
            self.assertIn("reopened", issue)
            self.assertEqual(checkup.checkup(ledger, month="2026-09", code="statement_mismatch")["issue_count"], 0)
            self.assertEqual(checkup.checkup(ledger, account="现金", code="statement_mismatch")["issue_count"], 0)
            self.assertEqual(before, ledger)

    def test_an_unlinked_legacy_total_is_not_evidence_of_omission(self):
        self.ledger["imports"] = [{"id": "old", "provider": "bank", "source_total": 150, "count": 20,
                                   "file_hash": "legacy", "reconciliation": [],
                                   "coverage": {"min": "2026-10-02", "max": "2026-10-15"}}]
        self.assertEqual(checkup.checkup(self.ledger, code="statement_mismatch")["issue_count"], 0)
        self.assertFalse(checkup.checkup(self.ledger)["coverage"]["statements"][0]["line_evidence"])

    def test_unreadable_legacy_evidence_cannot_block_a_new_purchase(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.json"
            ledger = repository.load(path)
            ledger["imports"] = [
                {"id": "old", "file_hash": "file", "provider": "wechat", "source_total": 20,
                 "coverage": {"min": "2026-10-01", "max": "2026-10-31"},
                 "reconciliation": [{"line": 1, "state": "new", "source_id": "wx",
                                     "amount": None, "day": "2026-10-01"}]},
                {"id": "observation", "provider": "user-confirmed-balance-observation", "observed_on": "2026-10-05",
                 "observations": [{"account_id": "acc_bank", "reported_balance": "1,234.00",
                                   "scope_confirmed": False, "book_balance": 200}]},
            ]
            original = copy.deepcopy(ledger["imports"])
            repository.save(path, ledger)
            ledger = repository.load(path)
            ledger["transactions"].append(row("lunch", 20))
            common.save_ledger(path, ledger)
            saved = repository.load(path)
            self.assertEqual(saved["imports"], original)
            self.assertEqual(saved["transactions"][0]["id"], "lunch")
            result = checkup.checkup(saved, account="银行卡")
            self.assertFalse(result["coverage"]["statements"][0]["line_evidence"])
            self.assertIn("格式无效", str(result["current_accounts"][0]["limitations"]))
            self.assertFalse({item["code"] for item in result["groups"]} & {"balance_difference", "statement_mismatch"})

    def test_statement_compares_money_direction_and_confirmed_account_not_household_type(self):
        with tempfile.TemporaryDirectory() as folder:
            path, source = Path(folder) / "synthetic.json", Path(folder) / "statement.csv"
            repository.save(path, repository.load(path))
            source.write_text("交易时间,交易对方,收/支,金额(元),当前状态,交易单号\n"
                              "2026-10-03,午饭,支出,20,支付成功,wx1\n2026-10-04,到账,收入,80,收款成功,wx2\n")
            proposals.commit(path, imports.prepare(path, source, account="银行卡")["proposal"])
            ledger = repository.load(path)
            expense, deposit = sorted(ledger["transactions"], key=lambda tx: tx["amount"])
            args = {"code": "statement_mismatch", "source": "wechat"}
            expense.pop("account_id")  # Older transactions can store the account by name alone.
            self.assertEqual(checkup.checkup(ledger, **args)["issue_count"], 0)
            self.assertNotIn("account_id", expense)
            expense.update(account_id="acc_cash", account="现金")
            issue = checkup.checkup(ledger, **args)["groups"][0]["items"][0]
            self.assertEqual(issue["facts"]["reason"], "account")
            self.assertEqual(issue["facts"]["expected_flow"]["account_id"], "acc_bank")
            self.assertEqual(issue["facts"]["actual_flow"]["account_id"], "acc_cash")
            expense.update(account_id="acc_bank", account="银行卡", type="income")
            issue = checkup.checkup(ledger, **args)["groups"][0]["items"][0]
            self.assertEqual(issue["facts"]["reason"], "direction")
            expense.update(type="transfer", to_account_id="acc_credit")
            deposit.update(type="refund")
            self.assertEqual(checkup.checkup(ledger, **args)["issue_count"], 0)
            deposit.update(type="transfer", account_id="acc_wechat", to_account_id="acc_bank")
            self.assertEqual(checkup.checkup(ledger, **args)["issue_count"], 0)
            deposit.update(to_account_id="acc_cash")
            self.assertEqual(checkup.checkup(ledger, **args)["issue_count"], 1)

    def test_corrected_transfer_matches_source_account_and_direction(self):
        with tempfile.TemporaryDirectory() as folder:
            path, source = Path(folder) / "synthetic.json", Path(folder) / "statement.csv"
            repository.save(path, repository.load(path))
            source.write_text("交易日期,摘要,支出金额,收入金额,余额,流水号,account,to_account\n"
                              "2026-10-03,同名转入,,300,400,b1,微信零钱,银行卡\n")
            proposals.commit(path, imports.prepare(path, source, account="银行卡")["proposal"])
            ledger = repository.load(path)
            imported, = ledger["imports"][0]["reconciliation"]
            self.assertEqual((imported["source_type"], imported["type"]), ("income", "transfer"))
            tx, = ledger["transactions"]
            tx.update(type="income", account_id="acc_bank", account="银行卡")
            tx.pop("to_account_id")
            tx.pop("to_account")
            self.assertEqual(checkup.checkup(ledger, code="statement_mismatch")["issue_count"], 0)
            tx.update(type="expense")
            self.assertEqual(checkup.checkup(ledger, code="statement_mismatch")["issue_count"], 1)

    def test_statement_problem_is_visible_on_both_dates_not_intervening_months(self):
        self.clock.return_value = datetime.datetime(2026, 12, 18)
        self.ledger["imports"] = [{
            "id": "original", "file_hash": "file", "provider": "wechat", "source_total": 20,
            "reconciliation": [{"line": 1, "state": "linked", "source_id": "wx",
                                "amount": 20, "day": "2026-10-01", "account_id": "acc_bank"}],
        }]
        self.rows.extend([row("linked", 22, "2026-12-01", wechat_transaction_id="wx"),
                          row("prior", 15, "2026-11-01")])
        args = {"code": "statement_mismatch", "source": "wechat"}
        for month, count in (("2026-10", 1), ("2026-11", 0), ("2026-12", 1)):
            self.assertEqual(checkup.checkup(self.ledger, month=month, **args)["issue_count"], count)
        self.assertEqual(checkup.checkup(self.ledger, account="现金", **args)["issue_count"], 0)
        self.assertEqual(checkup.checkup(self.ledger, code="statement_mismatch", source="bank")["issue_count"], 0)
        comparison = checkup.month_check(self.ledger)["comparison"]
        self.assertEqual(comparison["explanation"]["flagged_ids"], ["linked"])

    def test_statement_row_without_order_uses_file_identity_and_control_totals(self):
        with tempfile.TemporaryDirectory() as folder:
            path, source = Path(folder) / "synthetic.json", Path(folder) / "statement.csv"
            repository.save(path, repository.load(path))
            source.write_text("交易时间,交易对方,收/支,金额(元),当前状态,交易单号\n"
                              "2026-10-03,午饭,支出,20,支付成功,-\n")
            proposals.commit(path, imports.prepare(path, source, account="银行卡")["proposal"])
            ledger = repository.load(path)
            self.assertEqual(checkup.checkup(ledger, code="statement_mismatch")["issue_count"], 0)
            ledger["imports"][0]["source_total"] = 30
            issue = checkup.checkup(ledger, code="statement_mismatch")["groups"][0]["items"][0]
            self.assertEqual(issue["facts"]["reason"], "control_totals")
            self.assertEqual(issue["amount"], 10)
            ledger["imports"][0]["source_total"] = 20
            duplicate = copy.deepcopy(ledger["transactions"][0])
            duplicate.update(id="other", merchant="其他商家")
            ledger["transactions"].append(duplicate)
            self.assertEqual(checkup.checkup(ledger, code="source_conflict")["issue_count"], 1)
            ledger["transactions"].pop()
            ledger["transactions"][0]["sources"][0]["file_hash"] = "other-file"
            issue = checkup.checkup(ledger, code="statement_mismatch")["groups"][0]["items"][0]
            self.assertEqual(issue["facts"]["reason"], "missing_link")

    def test_overlapping_exports_preserve_existing_decisions_without_duplicate_reminders(self):
        with tempfile.TemporaryDirectory() as folder:
            path, source = Path(folder) / "synthetic.json", Path(folder) / "statement.csv"
            repository.save(path, repository.load(path))
            text = "交易时间,交易对方,收/支,金额(元),当前状态,交易单号\n2026-10-03,午饭,支出,20,支付成功,wx1\n"
            source.write_text(text)
            proposals.commit(path, imports.prepare(path, source, account="银行卡")["proposal"])
            ledger = repository.load(path)
            ledger["imports"][0]["reconciliation"][0]["decision"] = "preserved"
            repository.save(path, ledger)
            self.assertFalse(imports.prepare(path, source, account="银行卡")["proposal"]["operations"])
            source.write_text(text + "2026-10-04,晚饭,支出,30,交易取消,wx2\n")
            proposals.commit(path, imports.prepare(path, source, account="银行卡")["proposal"])
            ledger = repository.load(path)
            self.assertEqual(ledger["imports"][0]["reconciliation"][0]["decision"], "preserved")
            self.assertEqual(ledger["imports"][1]["reconciliation"][0]["state"], "existing")
            self.assertEqual(checkup.checkup(ledger, code="statement_mismatch")["issue_count"], 0)
            ledger["transactions"].clear()
            self.assertEqual(checkup.checkup(ledger, code="statement_mismatch")["issue_count"], 1)
