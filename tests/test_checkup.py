"""Public read-only views, exercised only with synthetic ledgers."""
import copy
import datetime
import json
from pathlib import Path
import sys
from unittest.mock import patch

from sqlite_entry_case import ScratchCase, account, purchase

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from ledger_core.domain.model import empty_ledger
from ledger_core.domain.semantics import settle
from ledger_core.services import checkup, findings
from ledger_core.services.inspections import build_review_queue
from ledger_core.storage.repository import Ledger


def tx(key, amount, day="2026-10-10", kind="expense", **extra):
    return {"id": key, "amount": amount, "occurred_at": day, "type": kind, "account_id": "acc_bank",
            "currency": "CNY", "category": "其他", **extra}


class CheckupTest(ScratchCase):
    def setUp(self):
        super().setUp()
        self.ledger = Ledger(empty_ledger())
        self.ledger.profile = {}
        self.rows = self.ledger["transactions"]
        clock = patch.object(checkup, "local_today", return_value=datetime.datetime(2026, 10, 18))
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def test_unified_duplicate_rules_keep_independent_orders_and_habits_quiet(self):
        def duplicate(*rows):
            self.rows[:] = rows
            report = checkup.checkup(self.ledger, limit=100)
            return {g["code"]: g for g in report["groups"]
                    if g["code"] in {"duplicate_suspected", "source_conflict"}}

        for attrs in ({"note": "订单晚餐"}, {"attachment": "same.png"}):
            with self.subTest(attrs=attrs):
                a, b = tx("a", 20, merchant="A", **attrs), tx("b", 20, merchant="B", **attrs)
                result = duplicate(a, b)
                self.assertEqual(result["duplicate_suspected"]["count"], 1)
                self.assertEqual(set(result["duplicate_suspected"]["items"][0]["ids"]), {"a", "b"})
                self.assertFalse(duplicate(dict(a, alipay_transaction_id="1"), dict(b, alipay_transaction_id="2")))
        a = tx("a", 20, merchant="A")
        self.assertEqual(duplicate(a, dict(a, id="b"))["duplicate_suspected"]["count"], 1)
        self.assertTrue(duplicate(a, tx("b", 20.01, "2026-10-12", merchant="A")))
        self.assertFalse(duplicate(a, tx("b", 20.02, "2026-10-12", merchant="A")))
        self.assertFalse(duplicate(a, tx("b", 20.01, "2026-10-13", merchant="A")))
        self.assertFalse(duplicate(*(tx(str(i), 20, f"2026-10-0{i}", merchant="A") for i in range(1, 6))))
        self.assertTrue(duplicate(dict(a, type="income"), dict(a, type="income", id="b")))
        self.assertFalse(duplicate(a, dict(a, type="income", id="b")))
        source = duplicate(dict(a, alipay_transaction_id="1"), tx("b", 60, "2026-11-01",
                           sources=[{"provider": "alipay", "transaction_id": "1"}]))
        self.assertEqual(list(source), ["source_conflict"])

    def test_checkup_integrity_is_opt_in_and_precedes_unsafe_arithmetic(self):
        self.rows.append(tx("a", 20, method="invalid"))
        with patch.object(checkup, "structural_issues", side_effect=AssertionError("deep pass")):
            self.assertNotIn("integrity", checkup.checkup(self.ledger, scan="basic"))
        report = checkup.checkup(self.ledger, scan="deep", limit=100)
        self.assertIn("invalid_method", {g["code"] for g in report["groups"]})
        self.rows.append(tx("a", "broken"))
        report = checkup.checkup(self.ledger, scan="deep")
        self.assertTrue(report["analysis_skipped"])
        self.assertTrue({"invalid_amount", "duplicate_id"} <= {i["code"] for i in report["integrity"]["issues"]})

    def test_filter_after_matching_keeps_cross_period_evidence_and_decisions(self):
        self.rows.extend([
            tx("a", 10, "2026-09-30", merchant="店", account_id="acc_cash", source="manual"),
            tx("b", 10, "2026-10-01", merchant="店", sources=[
                {"provider": "wechat", "transaction_id": "wx001", "raw": {"name": "PRIVATE"}}]),
            tx("unrelated", 3, confidence=0.2),
        ])
        args = {"month": "2026-10", "account": "银行卡", "source": "wechat", "details": True}
        result = checkup.checkup(self.ledger, **args)
        self.assertEqual(result["coverage"]["count"], 1)
        issue = result["groups"][0]["items"][0]
        self.assertEqual(set(issue["ids"]), {"a", "b"})
        self.assertNotIn("PRIVATE", json.dumps(issue))
        self.assertEqual(len(issue["rows"]), 2)
        self.assertEqual(issue["if_confirmed"]["delta"], -10)
        decision = next(i for i in build_review_queue(self.ledger) if i["key"] == issue["key"])
        self.ledger["review_queue"] = [findings.transition(decision, "dismissed")]
        self.assertEqual(checkup.checkup(self.ledger, **args)["issue_count"], 0)
        self.assertTrue(checkup.checkup(self.ledger, code="low_confidence")["issue_count"])

    def test_credit_payment_is_high_priority_and_reopens_on_changed_evidence(self):
        self.rows.extend([tx("card", 800, note="信用卡还款"), tx("candidate", 1500, confidence=0.3)])
        result = checkup.checkup(self.ledger, limit=1)
        self.assertGreaterEqual(result["group_count"], 2)
        self.assertEqual(result["groups"][0]["code"], "credit_repayment")
        item = next(i for i in build_review_queue(self.ledger) if i["code"] == "credit_repayment")
        self.ledger["review_queue"] = [findings.transition(item, "resolved")]
        self.assertEqual(checkup.checkup(self.ledger, code="credit_repayment")["issue_count"], 0)
        self.rows[0]["amount"] = 850
        changed = checkup.checkup(self.ledger, code="credit_repayment")["groups"][0]["items"][0]
        self.assertEqual(changed["if_confirmed"], {"metric": "expense", "delta": -850})
        self.assertIn("reopened", changed)

    def test_pending_category_decision_is_shared_with_workbench(self):
        from ledger_core.services.workbench import review_issues
        self.rows.append(tx("missing", 12, category="微信转账支出（待分类）", confidence=0.4))
        pending = checkup.checkup(self.ledger, code="pending_category")
        self.assertEqual(pending["issue_count"], 1)
        self.assertEqual(checkup.checkup(self.ledger, code="low_confidence")["issue_count"], 0)
        item = next(i for i in build_review_queue(self.ledger) if i["code"] == "pending_category")
        self.ledger["review_queue"] = [findings.transition(item, "dismissed")]
        self.assertEqual(checkup.checkup(self.ledger, code="pending_category")["issue_count"], 0)
        self.assertEqual(review_issues(self.ledger, self.rows, "all"), [])

    def test_unconfirmed_opening_and_previous_observation_stay_distinct(self):
        self.rows.extend([tx("a", 10), tx("b", 20, day="2026-10-14")])
        self.ledger["imports"] = [{"provider": "user-confirmed-cash-balance",
                                   "observed_on": "2026-10-12", "user_confirmed_scopes": True,
                                   "observations": [{"account_id": "acc_bank", "confirmed_cash_balance": 50}]}]
        result = checkup.checkup(self.ledger, account="acc_bank")
        account, = result["current_accounts"]
        self.assertEqual(account["balance"], -30)
        self.assertFalse(account["opening_confirmed"])
        self.assertEqual(account["observation"]["amount"], 50)
        self.assertEqual(account["later_ids"], ["b"])
        self.assertFalse(any(group["code"] == "negative_balance" for group in result["groups"]))

    def test_group_follows_partial_settlement_without_promoting_nearby_rows(self):
        advance = tx("advance", 900, tags=["出差"], advance="open")
        paid = tx("settled", 600, day="2026-11-01", kind="income")
        settle(advance, paid)
        self.rows.extend([advance, paid, tx("own", 300, x_project="出差"),
                          tx("weak", 60, note="出差？"), tx("other", 100)])
        snapshot = copy.deepcopy(self.ledger)
        result = checkup.group(self.ledger, query="出差", month="2026-10")
        self.assertEqual([item["id"] for item in result["candidates"]], ["weak"])
        self.assertEqual([row["id"] for row in result["confirmed"] if row["outside_period"]], ["settled"])
        self.assertEqual(result["cash_paid"], 1200)
        self.assertEqual(result["personal_spending"], 300)
        self.assertEqual(result["advanced"], 900)
        self.assertEqual(result["reimbursed"], 600)
        self.assertEqual(result["outstanding"], 300)
        self.assertEqual(result["net_outflow"], 600)
        self.assertEqual(result["totals"]["income"], 0)
        modified = checkup.group(self.ledger, query="出差", include=["weak"], exclude=["own"])
        self.assertEqual(modified["personal_spending"], 60)
        self.assertEqual(snapshot, self.ledger)

    def test_group_alias_member_and_partial_refund_from_a_later_month(self):
        self.ledger["preferences"]["merchant_aliases"] = {"简写": "测试商店"}
        self.rows.extend([
            tx("purchase", 100, merchant="简写", x_member="甲", tags=["家庭"]),
            tx("refund", 25, "2026-11-03", kind="refund", related_transaction_id="purchase", relation="refund"),
            tx("other", 150, merchant="测试商店", x_member="乙"),
        ])
        suggestions = checkup.group(self.ledger)["suggestions"]
        self.assertIn({"by": "merchant", "value": "测试商店", "count": 2}, suggestions)
        result = checkup.group(self.ledger, merchant="测试商店", member="甲", start="2026-10-01", end="2026-10-31")
        self.assertEqual(result["personal_spending"], 75)
        self.assertEqual(result["net_outflow"], 75)
        self.assertEqual(checkup.group(self.ledger, include=["refund"])["net_outflow"], 75)
        self.assertEqual(checkup.month_check(self.ledger)["totals"]["refund"], 0)

    def test_conflicting_identity_not_double_counted_and_distinct_orders_retained(self):
        self.rows.extend([tx("a", 28, tags=["午饭"], wechat_transaction_id="wx1", merchant="餐厅"),
                          tx("b", 28, tags=["午饭"], merchant="餐厅", sources=[{"provider": "wechat", "transaction_id": "wx2"}])])
        self.assertEqual(checkup.checkup(self.ledger, code="duplicate_suspected")["issue_count"], 0)
        self.assertEqual(checkup.group(self.ledger, tag="午饭")["cash_paid"], 56)
        self.rows[1]["sources"][0]["transaction_id"] = "wx1"
        result = checkup.group(self.ledger, tag="午饭")
        self.assertEqual(result["cash_paid"], 0)
        self.assertEqual(len(result["candidates"]), 2)
        self.assertEqual(checkup.checkup(self.ledger, code="source_conflict")["issue_count"], 1)

    def test_month_to_date_category_and_label_changes_reconcile_to_the_cent(self):
        self.rows.extend([
            tx("old", 3800.01, "2026-09-04", category="外食"),
            tx("previous_late", 2000, "2026-09-25"),
            tx("meal", 3600.01, category="外食"), tx("fix", 800, category="其他", tags=["一次性"]),
            tx("late", 500, "2026-10-19"),
            tx("refund", 10, kind="refund", related_transaction_id="old", relation="refund"),
            tx("transfer", 900, kind="transfer", to_account_id="acc_cash"),
            tx("advance", 750, advance="open"), tx("passthrough", 360, excluded_from_totals=True),
        ])
        self.ledger["budgets"] = [{"id": "cap", "amount": 3700, "month": "2026-10", "category": "餐饮"}]
        snapshot = copy.deepcopy(self.ledger)
        result = checkup.month_check(self.ledger, month="2026-10", details=True)
        comparison = result["comparison"]
        self.assertEqual(comparison["previous_period"]["end"], "2026-09-18")
        self.assertEqual(comparison["delta"]["expense"], 600)
        self.assertEqual(sum(item["delta"] for item in comparison["by_category"]), 600)
        self.assertEqual({c["label"]: c["delta"] for c in comparison["by_kind"]}, {"one_off": 800, "other": -200})
        self.assertEqual(result["net_spending"], 4390.01)
        self.assertEqual(result["refunds"][0]["related_transaction_id"], "old")
        self.assertEqual(result["budgets"][0]["remaining"], 99.99)
        self.assertEqual(result["remaining_days"], 13)
        self.assertEqual(checkup.month_check(self.ledger, exclude=["fix"])["comparison"]["delta"]["expense"], -200)
        self.assertEqual(snapshot, self.ledger)

    def test_short_previous_month_omits_unmatched_days_only_from_comparison(self):
        self.now.return_value = datetime.datetime(2024, 3, 30)
        self.rows.extend([tx("a", 100, "2024-02-29"), tx("b", 130, "2024-03-29"), tx("c", 600, "2024-03-30")])
        result = checkup.month_check(self.ledger)
        self.assertEqual(result["totals"]["expense"], 730)
        self.assertEqual(result["comparison"]["delta"]["expense"], 30)
        self.assertEqual(result["comparison"]["period"]["end"], "2024-03-29")
        past = checkup.month_check(self.ledger, month="2024-02")
        self.assertEqual(past["comparison"]["previous_period"]["end"], "2024-01-31")
        self.assertIsNone(past["comparison"]["delta"])
        self.assertTrue(past["comparison"]["limitations"])

    def test_profile_income_coverage_and_subscription_flags(self):
        self.ledger.profile = {"reporting": {"version": 1, "income_label": "家庭收入", "income_adjustments": [
            {"id": "work", "member": "甲", "label": "工作走账", "sign": -1,
             "match": {"type": "expense", "category": "工作走账", "excluded_from_totals": True}}]}}
        self.rows.extend([
            tx("before", 15, "2026-09-07", merchant="商店", tags=["订阅"]),
            tx("current", 20, merchant="商店", tags=["订阅"]),
            tx("income", 3000, kind="income"), tx("work", 2500, excluded_from_totals=True, category="工作走账"),
        ])
        result = checkup.month_check(self.ledger)
        self.assertEqual(result["totals"]["income"], 500)
        self.assertEqual(result["subscription_checks"][0]["delta"], 5)
        self.assertIn("manual", result["coverage"]["unverified_providers"])
        self.rows.append(tx("extra", 20, merchant="商店", tags=["订阅"]))
        self.assertIn("多笔", checkup.month_check(self.ledger)["subscription_checks"][0]["reason"])

    def test_cli_explicit_synthetic_path_is_read_only(self):
        # Use the real executable in an empty directory. No profile discovery
        # or JSON runtime writes are needed for grouping or reconciliation.
        self.initialize()
        self.save("account", account())
        item, = self.record(purchase("12", occurred_at="2025-01-01", account_id="H", category="早餐"))
        self.save("reconcile", dict(scope_key=["account", ["H"]], observed_on="2025-01-01", cents=-1199))
        before = self.db.read_bytes()
        for view, args in (("reconcile", ["--account-id", "H"]), ("transactions", ["--category", "早餐"]),
                           ("summary", ["--start", "2025-01-01", "--end", "2025-02-01"])):
            response = self.cli("query", "--view", view, *args)
            self.assertEqual(response["revision"], self.revision)
            data = response["data"]
            if view == "reconcile":
                self.assertEqual(data["rows"][0]["latest"]["difference"], 1)
            elif view == "transactions":
                self.assertEqual([r["id"] for r in data["rows"]], [item["id"]])
            else:
                self.assertEqual((data["count"], data["totals"]["expense"]), (1, 1200))
        for args in (["--start", "2025-01-15", "--end", "2025-01-01"], ["--include", "unknown"],
                     ["--exclude", "unknown"]):
            self.cli("query", "--view", "summary", *args, code=2)
        self.assertEqual(self.sql("DELETE FROM transactions", code=2)["conflicts"], [{"code": "read_only"}])
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(self.sql("SELECT count(*) AS n FROM operations"), [{"n": self.revision}])
        self.assertFalse((self.root / "book-runtime").exists())
        self.assertFalse((self.root / "data").exists())
