"""Contract tests for B's read service. Every ledger here is synthetic."""
import copy
from datetime import datetime
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ledger_insight
from ledger_core.domain.model import empty_ledger
from ledger_core.domain.semantics import settle
from ledger_core.services import analysis, checkup, findings, inspections, round3_reads, workbench
from ledger_core.storage.repository import Ledger


def tx(key, amount, day="2025-11-10", kind="expense", **fields):
    return {"id": key, "occurred_at": day, "type": kind, "category": "交通",
            "currency": "CNY", "amount": amount, "account_id": "acc_bank", **fields}


class Round3ReadsTest(unittest.TestCase):
    def setUp(self):
        self.book = Ledger(empty_ledger())
        self.book.profile = {}
        self.rows = self.book["transactions"]
        for service in (checkup, round3_reads, analysis):
            clock = patch.object(service, "local_today", return_value=datetime(2025, 12, 19))
            clock.start()
            self.addCleanup(clock.stop)

    def read(self, action, **params):
        before = copy.deepcopy((dict(self.book), self.book.profile, params))
        result = round3_reads.execute_read(action, params, ledger=self.book, profile=self.book.profile)
        self.assertEqual(before, (dict(self.book), self.book.profile, params))
        self.assertTrue(result["read_only"])
        self.assertEqual(result["revision"], self.book["revision"])
        json.dumps(result, ensure_ascii=False, allow_nan=False)
        return result

    def test_dates_are_local_inclusive_and_relative(self):
        self.rows.extend([tx("oct", 10, "2025-10-31"), tx("first", 1, "2025-11-01T00:00:00+08:00"),
                          tx("last", 2, "2025-11-30T23:59:59+08:00"), tx("future", 90, "2025-12-20")])
        for period in ("2025-11", "last_month", "last-month"):
            self.assertEqual(self.read("summary", period=period)["amount"], 3)
        self.assertEqual(self.read("summary", start="2025-11-30", end="2025-11-30")["count"], 1)
        self.assertEqual(self.read("summary", end="2025-11-01")["count"], 2)
        for period, start in (("this_month", "2025-12-01"), ("today", "2025-12-19"),
                              ("this_week", "2025-12-15"), ("last_7_days", "2025-12-13"),
                              ("last30", "2025-11-20"), ("this_quarter", "2025-10-01"),
                              ("this_year", "2025-01-01")):
            scope = self.read("transactions", period=period)["period"]
            self.assertEqual((scope["start"], scope["end"]), (start, "2025-12-19"))
        with patch.object(round3_reads, "local_today", return_value=datetime(2024, 1, 1)):
            self.assertEqual(self.read("summary", period="last_month")["period"]["start"], "2023-12-01")
            self.assertEqual(self.read("summary", period="yesterday")["period"]["end"], "2023-12-31")

    def test_query_sort_pagination_sources_and_detail(self):
        fields = {"category": "加油", "note": "打车", "merchant": "店", "method": "bank",
                  "tags": ["出差"], "x_member": "甲", "attachment": "PRIVATE", "sources": [
                      {"provider": "wechat", "transaction_id": "wx", "raw": {"note": "PRIVATE"}},
                      {"provider": "bank", "transaction_id": "bank1"}]}
        self.rows.extend([tx("a", "10.01", **fields), tx("b", "9.99", **fields),
                          tx("c", "10.01", **fields), tx("other", 40), tx("wrong", 7, "2025-10-30", **fields)])
        filters = dict(period="last_month", category="交通", keyword="打车", account="银行卡", member="甲",
                       method="bank", source="wechat", tag="出差", min_amount="9.99", max_amount=10.01)
        page = self.read("transactions", **filters, sort="amount_desc", page_size="2")
        self.assertEqual((page["total"], page["pages"]), (3, 2))
        self.assertEqual([row["id"] for row in page["rows"]], ["c", "a"])
        tail = self.read("transactions", **filters, sort_by="amount", order="desc", page=99, limit=2)
        self.assertEqual([row["id"] for row in tail["rows"]], ["b"])
        self.assertEqual(tail["page"], 2)
        self.book["identity_aliases"] = {"former": "a"}
        detail, = self.read("transactions", id="former")["rows"]
        self.assertEqual(detail["tags"], ["出差"])
        self.assertEqual([s["id"] for s in detail["sources"]], ["wechat", "bank"])
        self.assertNotIn("PRIVATE", json.dumps(detail))
        self.assertEqual(self.read("transactions", id="gone")["rows"], [])
        self.assertEqual(self.read("transactions", query="bank1", day="2025-11-10")["total"], 3)

    def test_summary_matches_cli_and_details_follow_spending_not_cash(self):
        self.rows.extend([tx("trip", "10.01", note="打车", x_member="甲"),
                          tx("trip2", 10, category="加油", note="打车", x_member="乙"),
                          tx("refund", 3, kind="refund", relation="refund", related_transaction_id="trip", note="打车"),
                          tx("card", 901, kind="transfer", to_account_id="acc_credit", note="打车"),
                          tx("advance", 700, advance="open", note="打车"),
                          tx("excluded", 100, excluded_from_totals=True, note="打车"),
                          tx("income", 1000, kind="income", note="打车"), tx("bus", 4, note="公交")])
        self.book["budgets"] = [{"id": "cap", "category": "交通", "amount": 30}]
        legacy = analysis.build_summary(self.book, SimpleNamespace(month="2025-11", category="交通", query="打车"))
        data = self.read("summary", period="last_month", category="交通", keyword="打车", limit=1)
        for key in ("totals", "by_category", "budgets", "excluded_count"):
            self.assertEqual(data[key], legacy[key])
        self.assertEqual(data["budgets"][0]["remaining"], 9.99)
        self.assertEqual((data["amount"], data["count"], data["average"]), (20.01, 2, 10.01))
        self.assertEqual(data["net_spending"], 17.01)
        self.assertEqual(data["by_member"], {"甲": 10.01, "乙": 10})
        self.assertEqual(data["transactions"]["total"], 2)
        self.assertEqual(len(data["transactions"]["rows"]), 1)
        self.assertEqual(self.read("summary", basis="net_expense", keyword="打车")["amount"], 17.01)
        self.assertEqual(self.read("summary", type="transfer")["amount"], 901)
        self.assertEqual(self.read("summary", member="甲")["amount"], 10.01)

    def test_income_basis_is_explicit_and_only_adjusts_the_confirmed_member(self):
        self.book.profile = {"reporting": {"version": 1, "income_label": "家庭收入", "income_adjustments": [
            {"id": "out", "sign": -1, "member": "甲", "label": "代付",
             "match": {"type": "expense", "category": "工作走账", "excluded_from_totals": True}},
            {"id": "in", "sign": 1, "member": "甲", "label": "代管",
             "match": {"type": "transfer", "category": "工作资金代管"}}]}}
        self.rows.extend([tx("receipt", 100, kind="transfer", category="工作资金代管", to_account_id="acc_cash"),
                          tx("pass", 80, category="工作走账", excluded_from_totals=True),
                          tx("salary", 300, kind="income", category="工资", x_member="乙"),
                          tx("returned", 90, kind="income", relation="repayment"),
                          tx("other", 65, kind="income", excluded_from_totals=True)])
        data = self.read("summary", month="2025-11", basis="income")
        self.assertEqual(data["by_income_member"], {"甲": 20, "乙": 300})
        self.assertEqual(data["raw_totals"]["income"], 300)
        self.assertEqual((data["amount"], data["count"], data["average"]), (320, 3, 106.67))
        self.assertEqual(sum(r["income_effect"] for r in data["transactions"]["rows"]), 320)
        self.assertEqual(self.read("summary", member="甲", basis="work")["amount"], 20)
        self.assertEqual(self.read("transactions", basis="income", member="甲")["total"], 2)
        plain = round3_reads.execute_read("summary", {}, ledger=self.book, profile={})
        self.assertEqual(plain["totals"]["income"], 300)
        self.assertNotIn("x_member", self.rows[0])

    def test_accounts_use_signed_book_balances_and_no_transfer_income(self):
        for account in self.book["accounts"]:
            account["opening_confirmed"] = True
        self.book["accounts"][3]["opening_balance"] = 1000
        self.rows.extend([tx("buy", 120, account_id="acc_credit"), tx("salary", 330, kind="income"),
                          tx("old", 100, "2024-11-12"), tx("oldsalary", 300, "2024-11-12", "income"),
                          tx("repay", 20, kind="transfer", to_account_id="acc_credit", category="信用卡还款")])
        data = self.read("accounts")
        self.assertEqual(data["accounts"], workbench.payload(self.book, {})["accounts"])
        self.assertEqual(data["totals"], {"assets": 1510, "liabilities": 100, "net_assets": 1410})
        self.assertEqual(self.read("accounts", account="信用卡")["accounts"][0]["balance"], -100)
        report = self.read("summary", month="2025-11", compare="1", yoy="1")
        self.assertEqual(report["totals"], dict(income=330, expense=120, transfer=20, refund=0, net=210))
        self.assertEqual(report["comparison"]["previous_period"]["month"], "2025-10")
        last = report["yoy"]
        self.assertEqual(last["period"]["month"], "2024-11")
        self.assertEqual((last["income"], last["expense"]), (300, 100))
        self.assertEqual((last["income_change_pct"], last["expense_change_pct"]), (10, 20))

    def test_account_observations_do_not_replace_book_balances(self):
        self.rows.extend([tx("adjust", 150, kind="income", account_id="acc_alipay", excluded_from_totals=True),
                          tx("loss", 40, balance_effect=False)])
        self.book["imports"] = [{"provider": "user-confirmed-cash-balance", "observed_on": "2025-11-20",
                                 "observations": [{"account_id": "acc_alipay", "scope_confirmed": True,
                                                   "confirmed_cash_balance": 50}]}]
        data = self.read("accounts")
        self.assertEqual(data["totals"]["assets"], 150)
        self.assertEqual(data["account_balance_groups"][0]["display_total"], 50)
        self.assertIn("acc_alipay", data["unknown_openings"])
        self.assertEqual(self.read("summary")["totals"]["expense"], 40)

    def test_period_comparisons_use_same_filters_and_elapsed_days(self):
        self.rows.extend([tx("a", 10, "2024-12-19"), tx("b", 20, "2025-11-19"), tx("c", 30, "2025-12-19"),
                          tx("d", 900, "2024-12-20"), tx("e", 900, "2025-11-20"), tx("f", 900, "2025-12-20"),
                          tx("other", 100, "2024-12-08", category="外食")])
        data = self.read("summary", month="2025-12", category="交通", compare=True, yoy=True)
        self.assertEqual(data["period"]["end"], "2025-12-19")
        self.assertEqual(data["comparison"]["previous_totals"]["expense"], 20)
        self.assertEqual(data["comparison"]["expense_change_pct"], 50)
        self.assertEqual(data["yoy"]["period"]["end"], "2024-12-19")
        self.assertEqual(data["yoy"]["expense_change_pct"], 200)
        self.assertIsNone(data["yoy"]["income_change_pct"])
        self.assertNotIn("yoy", self.read("summary", month="2025-11", compare=True))
        empty = self.read("summary", month="2024-12", compare=True, yoy=True)
        self.assertIsNone(empty["comparison"]["expense_change_pct"])
        self.assertIsNone(empty["yoy"]["expense_change_pct"])
        self.assertIsNone(empty["yoy"]["expense"])

    def test_short_previous_month_and_leap_day(self):
        self.rows.extend([tx("a", 100, "2024-02-29"), tx("b", 130, "2024-03-29"), tx("c", 600, "2024-03-30"),
                          tx("last", 50, "2023-02-28")])
        with patch.object(round3_reads, "local_today", return_value=datetime(2024, 3, 30)):
            data = self.read("summary", month="2024-03", compare=1)
            self.assertEqual(data["totals"]["expense"], 730)
            self.assertEqual(data["comparison"]["period"]["end"], "2024-03-29")
            self.assertEqual(data["comparison"]["expense_change_pct"], 30)
        feb = self.read("summary", month="2024-02", yoy=True)
        self.assertEqual(feb["yoy"]["period"]["end"], "2023-02-28")
        self.assertEqual(feb["yoy"]["expense_change_pct"], 100)

    def test_completed_february_uses_whole_january_and_daily_comparison_shifts_the_day(self):
        self.rows.extend([tx("old", 15, "2025-01-31"), tx("yesterday", 20, "2025-02-27"),
                          tx("today", 30, "2025-02-28")])
        with patch.object(round3_reads, "local_today", return_value=datetime(2025, 2, 28)):
            full = self.read("summary", month="2025-02", compare=True)
            self.assertEqual(full["comparison"]["previous_totals"]["expense"], 15)
            day = self.read("summary", day="2025-02-28", compare="yes")
            self.assertEqual(day["comparison"]["expense_change_pct"], 50)
        with self.assertRaises(ValueError):
            self.read("summary", start="0001-01-01", end="0001-01-01", compare=True)

    def test_health_checks_keep_both_sides_and_respect_decisions(self):
        self.rows.extend([tx("a", 18, "2025-10-31", merchant="店", account_id="acc_cash"),
                          tx("b", 18, "2025-11-01", merchant="店", wechat_transaction_id="wx1"),
                          tx("card", 801, kind="income", note="信用卡还款"),
                          tx("pending", 4, category="微信转账支出（待分类）"),
                          tx("low", 5, confidence=0.2), tx("advance", 120, advance="open")])
        filters = dict(month="2025-11", source="wechat", account="银行卡", details=True)
        data = self.read("checkup", **filters)
        legacy = checkup.checkup(self.book, **filters)
        self.assertEqual(data["groups"], legacy["groups"])
        item = data["groups"][0]["items"][0]
        self.assertEqual(set(item["ids"]), {"a", "b"})
        self.assertEqual(item["if_confirmed"], {"metric": "expense", "delta": -18})
        reports = self.read("checkup", limit=10)
        self.assertTrue({"credit_repayment", "pending_category", "low_confidence", "stale_advance"}
                        <= {g["code"] for g in reports["groups"]})
        self.assertEqual(self.read("summary")["totals"]["income"], 801)
        decision = next(i for i in inspections.build_review_queue(self.book) if i["key"] == item["key"])
        self.book["review_queue"] = [findings.transition(decision, "dismissed")]
        self.assertEqual(self.read("checkup", **filters)["issue_count"], 0)
        self.assertIn("无法确认", data["coverage"]["scope"])

    def test_source_id_conflict_is_not_a_confirmed_event(self):
        self.rows.extend([tx("a", 28, tags=["午饭"], merchant="店", wechat_transaction_id="wx1"),
                          tx("b", 28, tags=["午饭"], merchant="店", wechat_transaction_id="wx2")])
        self.assertEqual(self.read("checkup", code="duplicate_suspected")["issue_count"], 0)
        self.assertEqual(self.read("group", tag="午饭")["cash_paid"], 56)
        self.rows[1]["wechat_transaction_id"] = "wx1"
        self.assertEqual(self.read("checkup", code="source_conflict")["issue_count"], 1)
        group = self.read("group", tag="午饭")
        self.assertEqual(group["cash_paid"], 0)
        self.assertEqual(len(group["candidates"]), 2)

    def test_confirmed_movement_and_repayment_fee_are_not_repayment_mistakes(self):
        self.rows.extend([tx("card", 700, kind="transfer", to_account_id="acc_credit", note="信用卡还款"),
                          tx("fee", 1, note="信用卡还款手续费"),
                          tx("not-mine", 200, excluded_from_totals=True, balance_effect=False),
                          tx("multi", 12, sources=[{"provider": "wechat", "transaction_id": "w"},
                                                  {"provider": "bank", "transaction_id": "b"}])])
        self.assertEqual(self.read("checkup", code="credit_repayment")["issue_count"], 0)
        self.assertEqual(self.read("summary")["amount"], 13)
        self.assertEqual(self.read("accounts")["totals"]["net_assets"], -13)
        self.assertIn("期初", self.read("checkup")["coverage"]["scope"])

    def test_missing_statement_link_and_historical_balance_evidence_only(self):
        self.book["imports"] = [
            {"provider": "bank", "file_hash": "ab", "id": "bill", "count": 1, "source_total": 55,
             "coverage": {"start": "2025-11-01", "end": "2025-11-30"},
             "reconciliation": [{"line": 1, "state": "new", "source_id": "missing", "amount": 55,
                                 "account_id": "acc_bank", "type": "expense", "day": "2025-11-20"}]},
            {"provider": "user-confirmed-balance-observation", "observed_on": "2025-11-19",
             "observations": [{"account_id": "acc_bank", "reported_balance": 70,
                               "scope_confirmed": True, "book_balance": 90}]}]
        data = self.read("checkup", period="last_month", account="acc_bank")
        self.assertEqual(data["issue_count"], 2)
        first, second = (g["items"][0] for g in data["groups"])
        self.assertEqual(first["facts"]["reason"], "missing_link")
        self.assertEqual(second["facts"]["book_minus_reported"], 20)
        self.assertEqual(self.read("summary")["amount"], 0)
        self.assertEqual(self.read("checkup", month="2025-10")["issue_count"], 0)
        self.assertEqual(self.read("checkup", source="bank")["issue_count"], 1)

    def test_anomaly_is_scoped_before_display_limit_and_deep_work_is_opt_in(self):
        self.rows.extend(tx(f"small{i}", i + 1) for i in range(9))
        self.rows.extend(tx(f"old{i}", 500 + i, "2025-09-02") for i in range(3))
        self.rows.append(tx("large", 1800))
        with patch.object(ledger_insight, "find_missing_recurring", return_value=[]) as recurring, \
                patch.object(analysis, "detect_recurring", return_value=[]) as trend:
            result = self.read("checkup", month="2025-11", code="outlier")
            self.assertEqual(result["groups"][0]["items"][0]["ids"], ["large"])
            self.read("month_check", month="2025-11")
            self.read("overview")
            self.read("summary", deep="false")
            recurring.assert_not_called()
            trend.assert_not_called()
            deep = self.read("checkup", month="2025-11", code="outlier", deep=True)
            self.assertEqual(deep["groups"], result["groups"])
            self.read("summary", deep="1")
            recurring.assert_called_once()
            trend.assert_called_once()

    def test_temporary_group_excludes_weak_matches_until_explicitly_included(self):
        advance = tx("advance", 200, tags=["行程"], advance="open")
        returned = tx("return", 75, "2025-12-01", "income")
        settle(advance, returned)
        self.rows.extend([advance, returned, tx("hotel", 91, x_project="行程"), tx("maybe", 30, note="行程？")])
        group = self.read("group", month="2025-11", keyword="行程")
        legacy = checkup.group(self.book, query="行程", month="2025-11")
        self.assertEqual(group, legacy)
        self.assertEqual((group["personal_spending"], group["outstanding"]), (91, 125))
        self.assertEqual(group["totals"]["income"], 0)
        self.assertEqual([r["id"] for r in group["candidates"]], ["maybe"])
        revised = self.read("group", query="行程", include="maybe", exclude=["hotel"])
        self.assertEqual(revised["personal_spending"], 30)

    def test_month_driver_count_average_one_off_and_truncated_evidence(self):
        self.rows.extend([tx("old", 20, "2025-10-06"), tx("a", 21), tx("b", 25, tags=["一次性"]),
                          tx("c", 35, kind="transfer", to_account_id="acc_cash")])
        full = self.read("month-check", month="2025-11", details="true")
        self.assertEqual(full, checkup.month_check(self.book, month="2025-11", details=True))
        data = self.read("month_check", period="last_month", limit=1)
        self.assertNotIn("rows", data)
        comparison = data["comparison"]
        self.assertEqual(comparison["delta"]["expense"], 26)
        self.assertEqual(comparison["explanation"]["one_off_delta"], 25)
        driver = comparison["explanation"]["drivers"][0]
        self.assertEqual((driver["count_effect"], driver["average_effect"]), (20, 6))
        self.assertEqual(driver["current"]["count"], 2)
        self.assertEqual(len(driver["current"]["ids"]), 1)
        self.assertEqual(self.read("month_check", month="2025-11", exclude="b")["totals"]["expense"], 21)

    def test_overview_todos_keep_pending_lines_out_of_spending(self):
        self.rows.extend([tx("paid", 10, category="支出（待分类）"), tx("open", 11, advance="open")])
        self.book["operations"] = {"op": {"result": {"added": [{"id": "paid"}],
                                                      "pending": [{"line": 2, "note": "待补", "occurred_at": "2025-11-11"}]}}}
        data = self.read("overview", period="last_month")
        self.assertEqual(data["amount"], 10)
        self.assertEqual(data["account_totals"]["liabilities"], 21)
        self.assertEqual(data["todos"]["total"], 3)
        self.assertEqual({r["kind"] for r in data["todos"]["rows"]}, {"advance_open", "review", "pending_entry"})
        self.assertEqual(self.read("todos", limit=1)["rows"][0]["operation_id"], "op")
        self.assertEqual(self.read("todos", period="this_month")["total"], 0)

    def test_compact_responses_and_no_loading_or_mutating_the_bundle(self):
        self.rows.extend(tx(str(i), 1, tags=["周末"], note="PRIVATE" * 100, x_secret="PRIVATE") for i in range(200))
        self.book["changes"] = {"storage": "sha256-json-v1", "files": ["private-history"]}
        with patch("ledger_core.storage.repository.load", side_effect=AssertionError), \
                patch("ledger_core.storage.repository.save", side_effect=AssertionError):
            data = self.read("summary")
            self.assertEqual(data["count"], 200)
            self.assertEqual(len(data["transactions"]["rows"]), 5)
            self.assertNotIn("PRIVATE", json.dumps(data))
            self.assertLess(len(json.dumps(data, ensure_ascii=False).encode()), 1800)
            group = self.read("group", tag="周末", limit=2)
            self.assertEqual(len(group["confirmed"]), 2)
            self.assertEqual((group["confirmed_count"], group["personal_spending"]), (200, 200))
            self.assertNotIn("PRIVATE", json.dumps(group))

    def test_empty_and_invalid_inputs(self):
        empty = self.read("summary", period="last_month")
        self.assertEqual((empty["amount"], empty["count"], empty["average"]), (0, 0, None))
        self.assertEqual(self.read("transactions")["rows"], [])
        self.assertIsNone(self.read("month_check")["comparison"]["delta"])
        self.assertEqual(self.read("checkup")["issue_count"], 0)
        self.assertEqual(self.read("group")["suggestions"], [])
        for params in ({"period": "nonsense"}, {"month": "2025-13"}, {"start": "2025-11-31"},
                       {"end": "2025-11-01x"}, {"start": "2025-11-30", "end": "2025-11-10"},
                       {"month": "2025-11", "period": "today"}, {"period": "last_month", "start": "2025-11-01"},
                       {"limit": True}, {"page": -1}, {"page_size": 101}, {"sort": "drop"},
                       {"order": "nonsense"}, {"min_amount": 22, "max_amount": 18}, {"details": "maybe"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.read("summary", **params)
        for action, params in (("delete", {}), ("group", {"include": "gone"}),
                               ("month_check", {"period": "this_year"}), ("checkup", {"limit": 0})):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.read(action, **params)

    def test_mixed_currency_fails_even_for_the_only_foreign_row(self):
        self.rows.append(tx("usd", 1, currency="USD"))
        for action in ("accounts", "transactions", "summary", "month_check", "checkup", "group", "overview"):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "Mixed currencies"):
                self.read(action)
        self.rows.clear()
        self.book["accounts"][0]["currency"] = "USD"
        with self.assertRaisesRegex(ValueError, "Mixed currencies"):
            self.read("accounts")


if __name__ == "__main__":
    unittest.main()
