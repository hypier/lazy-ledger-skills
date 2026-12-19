"""Local workbench projections use the same financial basis as core reports."""
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ledger_core.domain.metrics import budget_progress
from ledger_core.domain.model import empty_ledger
from ledger_core.domain.validation import validate
from ledger_core.services import round3_reads, workbench
from ledger_core.services.common import parse_when
from ledger_core.storage.repository import Ledger


def transaction(id_, kind, amount, day=10, month=11, **fields):
    return {
        "id": id_, "type": kind, "category": "其他", "amount": amount, "currency": "CNY",
        "occurred_at": f"2026-{month:02}-{day:02}T12:00:00+08:00",
        **fields,
    }


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger(empty_ledger())
        self.ledger.profile = {}
        self.ledger["accounts"] = [
            {"id": "bank", "name": "储蓄卡", "type": "bank", "opening_balance": 100},
            {"id": "wallet", "name": "钱包", "type": "wechat", "opening_balance": 0},
        ]
        self.ledger["transactions"] = [
            transaction("purchase", "expense", 1481, category="外食", merchant="餐厅",
                        account_id="bank", method="bank", sources=[
                            {"provider": "bank", "transaction_id": "statement-purchase",
                             "attachment": "/private/statement.csv", "raw": {"银行账号": "sensitive"}},
                            {"provider": "wechat", "transaction_id": "platform-purchase"},
                        ]),
            transaction("transfer", "transfer", 200, account_id="wallet", to_account_id="bank",
                        category="账户调拨", method="wechat"),
            transaction("income", "income", 60, category="其他收入", account_id="wallet"),
            transaction("adjustment", "income", 10, category="余额调整",
                        account_id="wallet", excluded_from_totals=True),
            transaction("previous", "expense", 20, month=10, account_id="bank"),
        ]

    def test_period_metrics_stay_stable_while_transactions_are_filtered(self):
        data = workbench.payload(self.ledger, {"month": "2026-11", "account": "bank",
                                               "basis": "expense", "category": "餐饮",
                                               "method": "bank", "day": "2026-11-10",
                                               "source": "wechat", "query": "¥1,481.00"})
        self.assertEqual(data["totals"], {
            "income": 60, "expense": 1481, "refund": 0, "transfer": 200, "net": -1421,
        })
        self.assertEqual(data["by_category"], {"餐饮": 1481})
        self.assertEqual(data["by_income_category"], {"其他收入": 60})
        self.assertEqual(data["transfers"]["inflow"], 200)
        self.assertEqual(data["monthly"][0], {
            "month": "2026-11", "count": 4, "totals": data["totals"],
        })
        self.assertEqual(data["transactions"]["total"], 1)
        row, = data["transactions"]["rows"]
        self.assertEqual(row["account"], "储蓄卡")
        self.assertEqual([source["id"] for source in row["sources"]], ["bank", "wechat"])
        self.assertNotIn("/private/", json.dumps(data))
        self.assertNotIn("sensitive", json.dumps(data))

    def test_account_observations_retain_latest_date_and_scope(self):
        self.ledger["imports"] = [
            {"provider": "user-confirmed-balance-observation", "observed_on": "2026-11-20",
             "observations": [
                 {"account_id": "bank", "reported_balance": "1000.00", "scope_confirmed": False,
                  "scope": "平台显示余额", "book_minus_reported": "834.00",
                  "reconciliation": {"state": "conditional_cash_comparison",
                                     "estimated_cash_combined": "999.03", "reported_minus_estimated": "0.97",
                                     "statement_rows": 7, "attachment": "/private/statement"}},
             ]},
            {"provider": "user-confirmed-cash-balance", "observed_on": "2026-10-10",
             "user_confirmed_scopes": True, "observations": [
                 {"account_id": "bank", "confirmed_cash_balance": "150.00"},
                 {"account_id": "wallet", "confirmed_cash_balance": "50.00", "scope": "零钱加零钱通"},
             ]},
        ]
        data = workbench.payload(self.ledger, {"month": "all"})
        accounts = {account["id"]: account for account in data["accounts"]}
        self.assertEqual(accounts["bank"]["balance"], -1201)
        observed = accounts["bank"]["observed"]
        self.assertEqual(observed["amount"], 1000)
        self.assertEqual(observed["book_difference"], 834)
        self.assertEqual(observed["date"], "2026-11-20")
        self.assertFalse(observed["scope_confirmed"])
        self.assertEqual(observed["estimated_cash"], 999.03)
        self.assertEqual(observed["evidence"], {"statement_rows": 7})
        self.assertTrue(accounts["wallet"]["observed"]["scope_confirmed"])

    def test_alipay_display_uses_confirmed_cash_and_its_group_total(self):
        self.ledger["accounts"].append(
            {"id": "alipay", "name": "支付宝", "type": "alipay", "opening_balance": 150}
        )
        self.ledger["imports"] = [{
            "provider": "user-confirmed-balance-observation", "observed_on": "2026-11-20",
            "observations": [{
                "account_id": "alipay", "reported_balance": "50.00", "scope_confirmed": False,
                "reconciliation": {"estimated_cash_combined": "49.50"},
            }],
        }]
        data = workbench.payload(self.ledger, {"month": "all"})
        account = next(row for row in data["accounts"] if row["id"] == "alipay")
        self.assertIsNone(account["cash_balance"])

        self.ledger["imports"].append({
            "provider": "user-confirmed-cash-balance", "observed_on": "2026-11-25",
            "user_confirmed_scopes": True,
            "observations": [{
                "account_id": "alipay", "confirmed_cash_balance": "50.00",
                "scope": "余额＋余额宝", "book_minus_reported": "100.00",
            }],
        })
        data = workbench.payload(self.ledger, {"month": "all"})
        account = next(row for row in data["accounts"] if row["id"] == "alipay")
        self.assertEqual((account["balance"], account["cash_balance"]), (150, 50))
        self.assertEqual(account["observed"]["date"], "2026-11-25")
        group = data["account_balance_groups"][0]
        self.assertEqual(group["book_total"] - group["display_total"], 100)

    def test_work_summary_and_signed_income_drilldowns(self):
        self.ledger.profile = {"reporting": {"version": 1, "income_label": "已核工作所得",
            "income_adjustments": [
                {"id": "work-in", "member": "本人", "label": "调拨收款", "sign": 1,
                 "match": {"type": "transfer", "category": "工作资金调拨"}},
                {"id": "work-out", "member": "本人", "label": "走账扣减", "sign": -1,
                 "match": {"type": "expense", "category": "工作走账", "excluded_from_totals": True}},
                {"id": "work-refund", "member": "本人", "label": "走账退回", "sign": 1,
                 "match": {"type": "refund", "category": "工作走账退款", "excluded_from_totals": True}},
            ]}}
        self.ledger["transactions"] += [
            transaction("work-direct", "income", 200, category="工作收入"),
            transaction("work-in", "transfer", 100, category="工作资金调拨", account_id="wallet", to_account_id="bank"),
            transaction("work-out", "expense", 70, category="工作走账", excluded_from_totals=True),
            transaction("work-refund", "refund", 10, category="工作走账退款", excluded_from_totals=True),
        ]
        result = workbench.payload(self.ledger, {"month": "all", "basis": "work"})
        self.assertEqual(result["work"], {"inflow": 300, "outflow": 60, "net": 240, "count": 4})
        self.assertEqual(result["transactions"]["total"], 4)
        income = workbench.payload(self.ledger, {"month": "all", "basis": "income",
                                                "income_group": "走账扣减", "member": "本人"})
        row, = income["transactions"]["rows"]
        self.assertEqual((row["id"], row["income_effect"], row["type"]), ("work-out", -70, "expense"))
        self.assertEqual(income["totals"]["income"], 300)

    def test_reviews_use_referenced_dates_and_keep_pending_classification(self):
        self.ledger["transactions"].append(
            transaction("pending", "expense", 5, category="微信转账支出（待分类）"))
        self.ledger["review_queue"] = [
            {"id": "out-of-period", "code": "outlier", "status": "open", "transaction_id": "previous"},
            {"id": "in-period", "code": "outlier", "status": "open", "transaction_id": "purchase"},
            {"id": "handled", "code": "outlier", "status": "resolved", "transaction_id": "purchase"},
        ]
        result = workbench.payload(self.ledger, {"month": "2026-11"})
        self.assertEqual([item["id"] for item in result["issues"]], ["in-period", "pending-category:pending"])
        self.assertTrue(all(item["occurred_at"].startswith("2026-11") for item in result["issues"]))

    def test_review_account_links_only_use_unique_known_ids_and_do_not_expose_facts(self):
        self.ledger["review_queue"] = [
            {"id": str(index), "code": code, "facts": {"account_ids": ids, "raw": "private"}}
            for index, (code, ids) in enumerate((
                ("balance_difference", ["bank"]), ("negative_balance", ["wallet"]),
                ("balance_difference", ["bank", "wallet"]), ("balance_difference", ["missing"]),
                ("balance_difference", "bank"), ("other", ["wallet"]),
            ))
        ]
        issues = workbench.payload(self.ledger, {"month": "all"})["issues"]
        self.assertEqual([issue.get("account_id") for issue in issues], ["bank", "wallet", None, None, None, None])
        self.assertFalse(any("facts" in issue for issue in issues))

    def test_all_period_recent_uses_the_same_unfiltered_order_independent_of_page_and_search(self):
        self.ledger["transactions"] += [
            transaction(f"r{i:02}", "expense", 10, day=i % 28 + 1, merchant="午餐", note="private")
            for i in range(30)
        ]
        full = workbench.payload(self.ledger, {"month": "all"})
        expected = [row["id"] for row in full["transactions"]["rows"][:5]]
        for query in ({"query": "出租车"}, {"page": 2}, {"account": "wallet"}):
            result = workbench.payload(self.ledger, {"month": "all", **query})
            self.assertEqual(result["totals"], full["totals"])
            self.assertEqual([row["id"] for row in result["recent"]], expected)
            self.assertEqual(set(result["recent"][0]), {"id", "occurred_at", "type", "label", "amount"})
            self.assertNotIn("private", json.dumps(result["recent"]))
        self.assertNotIn("recent", workbench.payload(self.ledger, {"month": "2026-11"}))
        partial = workbench.payload(self.ledger, {"month": "all", "rows_month": "all"}, rows_only=True)
        self.assertNotIn("recent", partial)

    def test_pagination_and_balance_adjustments(self):
        self.ledger["transactions"] += [
            transaction(f"r{i}", "expense", 10, day=i % 28 + 1, account_id="bank")
            for i in range(26)
        ]
        result = workbench.payload(self.ledger, {"month": "2026-11", "page": "2"})
        self.assertEqual(result["transactions"]["page"], 2)
        self.assertEqual(result["transactions"]["total"], 30)
        self.assertEqual(len(result["transactions"]["rows"]), 5)
        result = workbench.payload(self.ledger, {"month": "all", "type": "balance_adjustment"})
        row, = result["transactions"]["rows"]
        self.assertEqual(row["id"], "adjustment")
        self.assertIsNone(row["income_effect"])
        self.assertEqual(result["totals"]["income"], 60)
        for query in ({"month": "2026-00"}, {"page": "-1"}, {"basis": "unknown"}, {"day": "2026-W01-1"}):
            with self.assertRaises(ValueError):
                workbench.payload(self.ledger, query)

    def test_monthly_chart_dimensions_use_one_period_and_canonical_totals(self):
        self.ledger["transactions"] += [
            transaction("refund", "refund", 15.25, day=11, account="储蓄卡"),
            transaction("unassigned", "expense", 1.75, day=14),
            transaction("excluded", "expense", 40, day=15, account_id="bank", excluded_from_totals=True),
        ]
        dashboard = workbench.payload(self.ledger, {"month": "all", "transfer_account": "bank"})
        report = dashboard["monthly_report"]
        self.assertEqual(report["month"], "2026-11")
        self.assertEqual(report["count"], 7)
        self.assertEqual(report["last_recorded"], "2026-11-15")
        self.assertEqual(list(entry["date"] for entry in report["by_day"]),
                         ["2026-11-10", "2026-11-11", "2026-11-14", "2026-11-15"])
        self.assertEqual(report["by_day"][-1]["expense"], 0)
        self.assertEqual(report["by_day"][-1]["count"], 1)
        self.assertEqual(report["by_day"][-1]["counts"], {"income": 0, "expense": 0, "refund": 0})
        self.assertEqual(report["by_category"], {"餐饮": 1481, "其他": 1.75})
        self.assertEqual(report["by_category_counts"], {"餐饮": 1, "其他": 1})
        self.assertEqual(report["by_income_category"], {"其他收入": 60})
        self.assertEqual(report["by_income_category_counts"], {"其他收入": 1})
        self.assertEqual(report["totals"]["expense"], 1482.75)
        self.assertEqual(dashboard["totals"]["expense"], 1502.75)
        for dimension in ("by_day", "by_account"):
            for kind in ("income", "expense", "refund", "net"):
                self.assertEqual(sum(Decimal(str(group[kind])) for group in report[dimension]),
                                 Decimal(str(report["totals"][kind])))
        rows = {row["id"]: row for row in report["by_type"]}
        self.assertEqual((rows["transfer"]["count"], rows["transfer"]["amount"]), (1, 200))
        self.assertEqual((rows["balance_adjustment"]["count"], rows["balance_adjustment"]["amount"]), (1, 10))
        for dimension in ("by_day", "by_account"):
            for kind in ("income", "expense", "refund"):
                self.assertEqual(sum(entry["counts"][kind] for entry in report[dimension]), rows[kind]["count"])
        restaurant = workbench.payload(self.ledger, {"month": "2026-11", "basis": "expense", "category": "餐饮"})
        self.assertEqual(restaurant["transactions"]["total"], report["by_category_counts"]["餐饮"])
        self.assertEqual(report["transfers"]["inflow"], 200)
        accounts = {row["id"]: row for row in report["by_account"]}
        self.assertEqual(accounts["bank"]["refund"], 15.25)
        self.assertEqual(accounts["unassigned"]["expense"], 1.75)
        for basis, account, expected in (("expense", "unassigned", "unassigned"), ("refund", "bank", "refund")):
            narrowed = workbench.payload(self.ledger, {"month": "2026-11", "basis": basis, "account_scope": account})
            row, = narrowed["transactions"]["rows"]
            self.assertEqual(row["id"], expected)
        october = workbench.payload(self.ledger, {"month": "2026-10"})["monthly_report"]
        self.assertEqual((october["month"], october["count"], october["totals"]["expense"]), ("2026-10", 1, 20))

    def test_monthly_income_chart_attributes_signed_work_flows_to_account_of_record(self):
        self.ledger.profile = {"reporting": {"version": 1, "income_label": "已核家庭收入",
            "income_adjustments": [
                {"id": "work-in", "member": "本人", "label": "调拨收款", "sign": 1,
                 "match": {"type": "transfer", "category": "工作资金调拨"}},
                {"id": "work-out", "member": "本人", "label": "走账扣减", "sign": -1,
                 "match": {"type": "expense", "category": "工作走账", "excluded_from_totals": True}},
            ]}}
        self.ledger["transactions"] += [
            transaction("work-in", "transfer", 100, day=6, category="工作资金调拨",
                        account_id="wallet", to_account_id="bank"),
            transaction("work-out", "expense", 70, day=4, category="工作走账",
                        account_id="bank", excluded_from_totals=True),
        ]
        bank_income = workbench.payload(self.ledger, {"month": "2026-11", "basis": "income", "account_scope": "bank"})
        report = bank_income["monthly_report"]
        self.assertEqual(report["totals"]["income"], 90)
        self.assertEqual(report["work"]["net"], 30)
        self.assertEqual([row["income"] for row in report["by_day"]], [-70, 100, 60])
        self.assertEqual([row["counts"]["income"] for row in report["by_day"]], [1, 1, 1])
        accounts = {row["id"]: row for row in report["by_account"]}
        self.assertEqual((accounts["bank"]["income"], accounts["wallet"]["income"]), (30, 60))
        self.assertEqual(accounts["bank"]["counts"]["income"], bank_income["transactions"]["total"])
        self.assertEqual(report["by_income_category_counts"], {"调拨收款": 1, "走账扣减": 1, "其他收入": 1})
        deduction = workbench.payload(self.ledger, {"month": "2026-11", "basis": "income", "income_group": "走账扣减"})
        self.assertEqual(deduction["transactions"]["total"], report["by_income_category_counts"]["走账扣减"])
        self.assertEqual([row["id"] for row in bank_income["transactions"]["rows"]], ["work-in", "work-out"])
        types = {row["id"]: row for row in report["by_type"]}
        self.assertEqual((types["transfer"]["count"], types["transfer"]["amount"]), (2, 300))

    def test_monthly_account_net_expense_matches_its_spending_and_refund_rows(self):
        self.ledger["transactions"] += [
            transaction("small-purchase", "expense", 0.02, account_id="bank"),
            transaction("bank-refund", "refund", 6.29, account="储蓄卡"),
            transaction("wallet-refund", "refund", 2.21, account_id="wallet"),
            transaction("unassigned-purchase", "expense", 16.37),
            transaction("unassigned-refund", "refund", 5.43),
            transaction("excluded-expense", "expense", 40, account_id="bank", excluded_from_totals=True),
            transaction("excluded-refund", "refund", 40, account_id="bank", excluded_from_totals=True),
        ]
        report = workbench.payload(self.ledger, {"month": "2026-11"})["monthly_report"]
        accounts = {row["id"]: row for row in report["by_account"]}
        expected = {
            "bank": (1474.73, {"purchase", "small-purchase", "bank-refund"}),
            "wallet": (-2.21, {"wallet-refund"}),
            "unassigned": (10.94, {"unassigned-purchase", "unassigned-refund"}),
        }
        for account, (amount, expected_ids) in expected.items():
            narrowed = workbench.payload(self.ledger, {
                "month": "2026-11", "basis": "net_expense", "account_scope": account,
            })
            self.assertEqual(accounts[account]["net_expense"], amount)
            self.assertEqual(accounts[account]["counts"]["net_expense"], narrowed["transactions"]["total"])
            self.assertEqual({row["id"] for row in narrowed["transactions"]["rows"]}, expected_ids)

    def test_old_and_dated_writeoffs_keep_their_period_and_cash_effect(self):
        self.ledger["transactions"] = [
            transaction("legacy", "expense", 15, month=9, advance="written_off", account_id="bank"),
            transaction("advance", "expense", 50, month=10, account_id="bank", advance="written_off",
                        advance_settlements=[{"transaction_id": "return", "amount": 20}],
                        writeoff_transaction_id="loss", written_off_amount=30),
            transaction("return", "income", 20, month=10, day=11, account_id="bank",
                        relation="reimbursement", related_transaction_id="advance"),
            transaction("loss", "expense", 30, category="坏账损失", account_id="bank",
                        balance_effect=False, relation="writeoff", related_transaction_id="advance"),
        ]
        self.ledger["budgets"] = [{"id": "monthly", "amount": 100}]
        validate(self.ledger)
        for month, spent, expenses, neutral in [
            ("2026-09", 15, ["legacy"], 0),
            ("2026-10", 0, [], 2),
            ("2026-11", 30, ["loss"], 0),
        ]:
            data = workbench.payload(self.ledger, {"month": month, "basis": "expense"})
            report = data["monthly_report"]
            self.assertEqual(report["totals"]["expense"], spent)
            self.assertEqual(report["totals"]["income"], 0)
            self.assertEqual(report["non_budget"]["count"], neutral)
            self.assertEqual([row["id"] for row in data["transactions"]["rows"]], expenses)
            rows = [r for r in self.ledger["transactions"] if r["occurred_at"].startswith(month)]
            self.assertEqual(budget_progress(self.ledger, rows, {"month": month})[0]["spent"], spent)
            bank = next(a for a in data["accounts"] if a["id"] == "bank")
            self.assertEqual(bank["balance"], 55)  # 100 - 15 - 50 + 20, no second loss debit

    def test_bare_dates_default_to_local_noon_but_explicit_times_are_preserved(self):
        for day in ("2026-01-02", "2026-1-2", "2026/01/02", "2026/1/2", "20260102"):
            self.assertEqual(parse_when(day), datetime(2026, 1, 2, 12).astimezone().isoformat())
        for value in ("2026-01-02T00:00:00", "2026-01-02 08:35", "2026-01-02T23:30:00-05:00"):
            self.assertEqual(parse_when(value), datetime.fromisoformat(value).astimezone().isoformat())
        for value in ("2026-02-29", "2026-01/02"):
            with self.assertRaises(SystemExit):
                parse_when(value)

    def test_excluded_transfers_use_transfer_drilldown_and_respect_income_evidence(self):
        self.ledger.profile = {"reporting": {"version": 1, "income_label": "家庭收入",
            "income_adjustments": [{"id": "rule", "member": "甲", "label": "调拨收款", "sign": 1,
                                    "match": {"type": "transfer", "category": "调拨收款"}}]}}
        for key, category, amount in [("held", "代管转账", 10), ("adjusted", "调拨收款", 12)]:
            self.ledger["transactions"].append(transaction(
                key, "transfer", amount, category=category, excluded_from_totals=True,
                account_id="bank", to_account_id="wallet"))
        validate(self.ledger)
        month = "2026-11"
        report = workbench.payload(self.ledger, {"month": month})["monthly_report"]
        self.assertEqual(report["totals"]["income"], 72)
        self.assertEqual(report["totals"]["transfer"], 200)
        neutral = report["non_budget"]
        self.assertEqual(neutral["count"], 3)
        self.assertEqual(neutral["transfer"]["total"], 210)
        self.assertEqual(neutral["transfer"]["income_adjusted_total"], 12)
        self.assertEqual(neutral["passthrough"]["count"], 0)
        for basis, ids in [("non_budget", {"held", "adjustment", "transfer"}),
                           ("non_budget_transfer", {"held", "transfer"}), ("passthrough", set())]:
            for rows_only in (False, True):
                view = workbench.payload(self.ledger, {"month": month, "rows_month": month, "basis": basis},
                                         rows_only=rows_only)
                self.assertEqual({r["id"] for r in view["transactions"]["rows"]}, ids)
            with self.assertRaisesRegex(ValueError, "统计口径"):
                round3_reads.execute_read("transactions", {"basis": basis}, ledger=self.ledger,
                                          profile=self.ledger.profile)

    def test_monthly_report_non_budget_summary_and_drilldowns(self):
        self.ledger.profile = {"reporting": {"version": 1, "income_label": "已核家庭收入",
            "income_adjustments": [
                {"id": "work-in", "member": "本人", "label": "调拨收款", "sign": 1,
                 "match": {"type": "transfer", "category": "工作资金调拨"}},
            ]}}
        self.ledger["transactions"] += [
            transaction("work-in", "transfer", 100, category="工作资金调拨",
                        account_id="wallet", to_account_id="bank"),
            transaction("repay", "transfer", 300, category="信用卡还款",
                        account_id="bank", to_account_id="wallet"),
            transaction("pt-in", "income", 500, category="其他", excluded_from_totals=True),
            transaction("pt-out", "expense", 450, category="其他", excluded_from_totals=True),
            transaction("pt-child", "expense", 50, category="外食", excluded_from_totals=True),
            transaction("pt-ref", "refund", 20, category="工作走账退款", excluded_from_totals=True),
            transaction("adv-out", "expense", 80, category="朋友代付", advance="open"),
            transaction("adv-in", "income", 80, category="代付收回", relation="reimbursement"),
            transaction("adj-neg", "expense", 3, category="余额调整", excluded_from_totals=True),
        ]
        report = workbench.payload(self.ledger, {"month": "2026-11"})["monthly_report"]
        nb = report["non_budget"]
        self.assertEqual(nb["count"], 10)
        self.assertEqual(nb["transfer"], {
            "count": 2,
            "total": 500,
            "income_adjusted_count": 1,
            "income_adjusted_total": 100,
            "by_category": [
                {"category": "信用卡还款", "count": 1, "total": 300},
                {"category": "账户调拨", "count": 1, "total": 200},
            ],
        })
        self.assertEqual(nb["passthrough"], {
            "count": 6,
            "inflow": 600,
            "inflow_count": 3,
            "outflow": 580,
            "outflow_count": 3,
            "net": 20,
            "by_group": [
                {"type": "income", "direction": "inflow", "direction_label": "流入", "category": "其他", "count": 1, "amount": 500},
                {"type": "expense", "direction": "outflow", "direction_label": "流出", "category": "其他", "count": 1, "amount": 450},
                {"type": "expense", "direction": "outflow", "direction_label": "流出", "category": "朋友代付", "count": 1, "amount": 80},
                {"type": "income", "direction": "inflow", "direction_label": "流入", "category": "代付收回", "count": 1, "amount": 80},
                {"type": "expense", "direction": "outflow", "direction_label": "流出", "category": "外食", "count": 1, "amount": 50},
                {"type": "refund", "direction": "inflow", "direction_label": "退回", "category": "工作走账退款", "count": 1, "amount": 20},
            ],
        })
        self.assertEqual(nb["balance_adjustment"], {"count": 2, "amount": 7})
        by_type = {row["id"]: row for row in report["by_type"]}
        self.assertEqual(sum(by_type[kind]["count"] for kind in ("income", "expense", "refund")) + nb["count"], report["count"])

        checks = [
            ({"basis": "non_budget"}, {"transfer", "repay", "pt-in", "pt-out", "pt-child", "pt-ref", "adv-out", "adv-in", "adjustment", "adj-neg"}),
            ({"basis": "non_budget_transfer"}, {"transfer", "repay"}),
            ({"basis": "non_budget_transfer", "category": "信用卡还款"}, {"repay"}),
            ({"basis": "passthrough"}, {"pt-in", "pt-out", "pt-child", "pt-ref", "adv-out", "adv-in"}),
            ({"basis": "passthrough", "type": "expense", "category": "其他"}, {"pt-out"}),
            ({"basis": "passthrough", "type": "expense", "category": "餐饮"}, set()),
            ({"basis": "passthrough", "type": "expense", "category": "外食"}, {"pt-child"}),
            ({"basis": "non_budget", "type": "balance_adjustment"}, {"adjustment", "adj-neg"}),
        ]
        for query, expected_ids in checks:
            narrowed = workbench.payload(self.ledger, {"month": "2026-11", **query})
            self.assertEqual({row["id"] for row in narrowed["transactions"]["rows"]}, expected_ids)


if __name__ == "__main__":
    unittest.main()
