"""Synthetic V5 rows. The read service must never post a split as more cash."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from ledger_core.domain.metrics import account_balances, budget_progress, summarize
from ledger_core.domain.model import empty_ledger
from ledger_core.services import analysis, checkup, reports, round3_reads, workbench
from ledger_core.services.profile import empty_profile
from ledger_core.storage import repository
from ledger_core.storage.repository import Ledger


def payment(key, date, amount, allocated=None, **fields):
    return {"id": key, "type": "expense", "category": "工作走账", "currency": "CNY",
            "account_id": "home", "occurred_at": date, "amount": amount,
            "custody_settlements": [{"incoming_id": "in", "split_id": "held",
                                     "amount": amount if allocated is None else allocated}], **fields}


def example():
    book = Ledger(empty_ledger())
    book.profile = empty_profile()
    book.profile_text = ""
    book.profile_token = book.runtime_token = book.read_token = None
    book.runtime = {}
    book["git_preference"] = "off"
    book["accounts"] = [
        {"id": "company", "name": "工行", "type": "bank", "opening_balance": 0, "role": "work"},
        {"id": "home", "name": "家庭卡", "type": "bank", "opening_balance": 0, "opening_confirmed": True},
    ]
    book["budgets"] = [{"id": "limit", "amount": 500}]
    book["transactions"] = [
        {"id": "in", "amount": 50000, "currency": "CNY", "type": "transfer",
         "occurred_at": "2025-01-02T12:00:00+08:00", "category": "工作资金调拨",
         "account_id": "company", "to_account_id": "home", "bank_statement_ref": "source-1",
         "splits": [{"id": "a", "kind": "income", "member_id": "本人", "amount": 20000},
                    {"id": "b", "kind": "income", "member_id": "宝宝", "amount": 10000},
                    {"id": "held", "kind": "custody", "amount": 20000}]},
        payment("first", "2025-01-31T23:59:00+08:00", 8000),
        payment("last", "2025-02-01T00:00:00+08:00", 12000),
    ]
    return book


class SplitStatsTest(unittest.TestCase):
    def setUp(self):
        self.book = example()
        self.rows = self.book["transactions"]
        self.incoming = self.rows[0]

    def read(self, action, **params):
        before = copy.deepcopy((dict(self.book), self.book.profile))
        result = round3_reads.execute_read(action, params, ledger=self.book, profile=self.book.profile)
        self.assertEqual((dict(self.book), self.book.profile), before)
        self.assertTrue(result["read_only"])
        json.dumps(result, allow_nan=False)
        return result

    def legacy_rules(self):
        self.book.profile["reporting"] = {"version": 1, "income_label": "家庭收入", "income_adjustments": [
            {"id": "old-in", "member": "本人", "sign": 1, "label": "工作收款",
             "match": {"type": "transfer", "category": "工作资金调拨"}},
            {"id": "old-out", "member": "本人", "sign": -1, "label": "走账扣减",
             "match": {"type": "expense", "category": "工作走账", "excluded_from_totals": True}},
        ]}

    def test_cutoffs_are_cumulative_and_do_not_reduce_owned_funds_twice(self):
        for when, balance, pending, ids in [
            ("2025-01-02", 50000, 20000, []),
            ("2025-01-31", 42000, 12000, ["first"]),
            ("2025-02-01", 30000, 0, ["first", "last"]),
        ]:
            with self.subTest(when=when):
                funds = self.read("work_funds", as_of=when)
                self.assertEqual(funds["as_of"], when)
                self.assertEqual(funds["household_balance"], balance)
                self.assertEqual((funds["pending"], funds["available"]), (pending, 30000))
                self.assertEqual(funds["income"], 30000)
                account, = funds["work_accounts"]
                self.assertEqual((account["id"], account["balance"], account["outflow"]), ("company", -50000, 50000))
                held, = funds["custody"]
                self.assertEqual((held["incoming_id"], held["split_id"], held["amount"]), ("in", "held", 20000))
                self.assertEqual((held["settled"], held["pending"]), (20000 - pending, pending))
                self.assertEqual([s["outgoing_id"] for s in held["settlements"]], ids)
                self.assertEqual([s["occurred_at"] for s in held["settlements"]],
                                 [r["occurred_at"] for r in self.rows if r["id"] in ids])
                accounts = self.read("accounts", as_of=when)
                self.assertEqual(accounts["totals"], {"assets": balance, "liabilities": 0, "net_assets": balance})
                self.assertEqual(accounts["work_funds"]["available"], 30000)
        before = self.read("work_funds", as_of="2025-01-01")
        self.assertEqual((before["custody"], before["income"], before["available"]), ([], 0, 0))
        self.assertEqual(before["work_accounts"][0]["balance"], 0)
        with self.assertRaises(ValueError):
            self.read("work_funds", as_of="2025-02-29")

    def test_one_source_and_one_transfer_reconcile_to_every_breakdown(self):
        self.legacy_rules()
        self.incoming["x_member"] = "原归属"
        for row in self.rows[1:]:
            row["excluded_from_totals"] = True
        before = copy.deepcopy(self.book)
        data = workbench.payload(self.book, {"month": "2025-01"})
        self.assertEqual(data["totals"], dict(transfer=50000, income=30000, net=30000, expense=0, refund=0))
        self.assertEqual(data["raw_income"], 0)
        self.assertEqual(data["by_income_member"], {"本人": 20000, "宝宝": 10000})
        self.assertEqual(data["by_income_category"], {"工作所得": 30000})
        self.assertEqual(data["by_income_day"], {"2025-01-02": 30000})
        self.assertEqual(data["work"]["net"], 30000)
        self.assertEqual(data["work_funds"]["pending"], 12000)
        self.assertEqual(data["monthly"][0]["totals"]["net"], 0)
        report = data["monthly_report"]
        self.assertEqual(report["by_income_category_counts"], {"工作所得": 1})
        self.assertEqual(report["by_day"][0]["income"], 30000)
        self.assertEqual(report["by_account"][0]["id"], "home")
        self.assertEqual(report["by_account"][0]["income"], 30000)
        self.assertEqual(report["non_budget"]["transfer"]["income_adjusted_total"], 30000)
        self.assertEqual(report["non_budget"]["passthrough"]["net"], 12000)
        for query, amount in [({"basis": "income"}, 30000), ({"basis": "work"}, 30000),
                              ({"basis": "income", "account_scope": "home"}, 30000),
                              ({"income_group": "工作所得", "member": "宝宝"}, 10000)]:
            row, = workbench.payload(self.book, dict(query, month="2025-01", rows_month="2025-01"),
                                     rows_only=True)["transactions"]["rows"]
            self.assertEqual((row["id"], row["amount"], row["income_effect"]), ("in", 50000, amount))
            self.assertEqual([s["ref"] for s in row["sources"]], ["source-1"])
            self.assertEqual(row["splits"], self.incoming["splits"])
        self.assertEqual(self.read("summary", basis="income", member="原归属")["count"], 0)
        self.assertEqual(before, self.book)

    def test_member_filter_preserves_original_and_counts_once(self):
        self.incoming["splits"][:2] = [
            {"id": "a", "kind": "income", "amount": "0.01", "member_id": "宝宝"},
            {"id": "b", "kind": "income", "amount": "9999.99", "member_id": "宝宝"},
            {"id": "c", "kind": "income", "amount": 20000},
        ]
        self.incoming["x_member"] = "本人"
        for member, expected in [("宝宝", 10000), ("未分配", 20000)]:
            summary = self.read("summary", member=member, basis="income", month="2025-01")
            self.assertEqual((summary["amount"], summary["count"]), (expected, 1))
            self.assertEqual(summary["by_income_member"], {member: expected})
            self.assertEqual(summary["transactions"]["rows"][0]["income_effect"], expected)
            row, = self.read("transactions", member=member, basis="work")["rows"]
            self.assertEqual((row["amount"], row["member"], row["income_effect"]), (50000, member, expected))
            self.assertEqual(len(row["splits"]), 4)
            args = SimpleNamespace(month="2025-01", member=member)
            self.assertEqual(analysis.build_summary(self.book, args)["totals"]["income"], expected)
            self.assertEqual(checkup.group(self.book, member=member)["totals"]["income"], expected)
        funds = self.read("work_funds", month="2025-01")
        self.assertEqual({r["member_id"]: r["amount"] for r in funds["by_income_member"]},
                         {"宝宝": 10000, None: 20000})
        self.assertEqual(self.read("work_funds", month="2025-02")["income"], 0)
        self.assertEqual(self.read("transactions", basis="income", member="本人")["total"], 0)

    def test_partial_expense_and_comparisons_use_only_the_remainder(self):
        self.rows[1]["amount"] = "8000.03"
        self.rows[1]["x_member"] = "本人"
        summary = self.read("summary", month="2025-01")
        self.assertEqual(summary["by_category"], {"工作走账": 0.03})
        self.assertEqual(summary["by_member"], {"本人": 0.03})
        self.assertEqual(summary["budgets"][0]["spent"], 0.03)
        self.assertEqual(summary["totals"]["net"], 29999.97)
        row, = self.read("transactions", basis="expense")["rows"]
        self.assertEqual((row["id"], row["amount"], row["expense_effect"]), ("first", 8000.03, 0.03))
        self.assertEqual(row["custody_settlements"], self.rows[1]["custody_settlements"])
        feb = self.read("summary", month="2025-02", compare=True)
        self.assertEqual(feb["comparison"]["previous_totals"], summary["totals"])
        self.assertEqual(feb["totals"]["expense"], 0)
        self.assertEqual(self.read("work_funds", as_of="2025-02-28")["available"], 29999.97)
        self.assertEqual(checkup.month_check(self.book, month="2025-02")["comparison"]["delta"]["expense"], -0.03)
        self.assertEqual(self.read("group", include="first")["cash_paid"], 8000.03)

    def test_direct_metrics_snapshot_and_report_evidence(self):
        self.assertEqual(summarize(self.rows)["totals"]["income"], 30000)
        self.assertEqual(budget_progress(self.book, self.rows, {"month": "2025-01"})[0]["spent"], 0)
        report = reports.from_ledger(self.book, start="2025-01-01", end="2025-01-31")
        reports.check(report)
        self.assertEqual(report["evidence"], {"expense": [], "income": ["in"], "refund": []})
        self.assertEqual(len(report["transactions"]), 2)
        self.assertEqual(report["metrics"]["work_funds"]["pending"], 12000)
        self.assertEqual([e["split_id"] for e in report["metrics"]["income_evidence"]], ["a", "b"])
        self.assertEqual(analysis.month_snapshot(self.book, "2025-01")["totals"], report["metrics"]["totals"])
        overview = self.read("overview", month="2025-01")
        self.assertEqual(overview["account_totals"]["net_assets"], 30000)
        self.assertEqual(overview["work_funds"]["pending"], 12000)
        self.assertEqual([a["balance"] for a in account_balances(self.book)], [-50000, 30000])
        self.assertIn("家庭自有净额 30000.00", reports.render(report))

    def test_multiple_receipts_and_one_combined_payment(self):
        self.legacy_rules()
        self.rows.insert(1, dict(self.incoming, id="other", amount="7.23", bank_statement_ref="source-2",
                                 splits=[{"id": "held", "kind": "custody", "amount": "7.23"}]))
        self.rows[2]["amount"] = "8007.23"
        self.rows[2]["custody_settlements"].append({"incoming_id": "other", "split_id": "held", "amount": "7.23"})
        # Insertion order does not define either attribution or the date of settlement.
        self.rows.reverse()
        funds = self.read("work_funds", start="2025-01-03", end="2025-01-31")
        self.assertEqual((funds["income"], funds["by_income_member"]), (0, []))
        self.assertEqual((funds["pending"], funds["available"]), (12000, 30000))
        self.assertEqual({r["incoming_id"]: r["settled"] for r in funds["custody"]}, {"in": 8000, "other": 7.23})
        self.assertEqual(self.read("summary", month="2025-01")["totals"]["expense"], 0)
        self.assertEqual(self.read("transactions", basis="income")["total"], 1)
        self.assertEqual(self.read("transactions", basis="work")["total"], 1)
        self.assertEqual(self.read("transactions", id="first")["rows"][0]["amount"], 8007.23)
        self.assertEqual(self.read("accounts")["accounts"][1]["outflow"], 20007.23)
        self.assertEqual(self.read("work_funds")["available"], 30000)

    def test_remaining_legacy_deduction_and_unrelated_transfers(self):
        self.legacy_rules()
        self.rows[1].update(amount=8010, excluded_from_totals=True)
        self.rows.append(dict(self.incoming, id="old", amount=110, bank_statement_ref="source-2"))
        del self.rows[-1]["splits"]
        self.book["accounts"].append({"id": "wallet", "name": "零钱", "type": "cash", "opening_balance": 0})
        self.rows.append(dict(self.rows[-1], id="move", account_id="home", to_account_id="wallet",
                              amount=800, category="家庭调拨", bank_statement_ref="source-3"))
        data = self.read("summary", month="2025-01", basis="income")
        self.assertEqual(data["amount"], 30100)
        self.assertEqual(data["by_income_member"], {"本人": 20100, "宝宝": 10000})
        self.assertEqual(self.read("transactions", id="first")["rows"][0]["income_effect"], -10)
        funds = self.read("work_funds", month="2025-01")
        self.assertEqual((funds["income"], funds["available"]), (30100, 30100))
        self.assertEqual(self.read("summary", month="2025-02", basis="income")["count"], 0)
        self.assertEqual(analysis.build_summary(self.book, SimpleNamespace(
            month="2025-02", compare=True, member="宝宝"))["comparison"]["previous_totals"]["income"], 10000)

    def test_transfer_back_to_work_is_outgoing_even_under_same_legacy_category(self):
        self.legacy_rules()
        for payment_row in self.rows[1:]:
            payment_row.update(type="transfer", to_account_id="company", category="工作资金调拨")
        jan = workbench.payload(self.book, {"month": "2025-01"})
        self.assertEqual(jan["totals"], dict(transfer=58000, income=30000, net=30000, expense=0, refund=0))
        self.assertEqual(jan["work_funds"]["work_accounts"][0]["balance"], -42000)
        self.assertEqual((jan["work_funds"]["pending"], jan["work_funds"]["available"]), (12000, 30000))
        neutral = jan["monthly_report"]["non_budget"]
        self.assertEqual(neutral["passthrough"]["net"], 12000)
        for group in neutral["passthrough"]["by_group"]:
            narrowed = workbench.payload(self.book, {"month": "2025-01", "basis": "passthrough",
                                                       "type": group["type"], "category": group["category"]})
            row, = narrowed["transactions"]["rows"]
            self.assertEqual(row["id"], "in" if group["direction"] == "inflow" else "first")
        feb = self.read("work_funds", month="2025-02")
        self.assertEqual((feb["income"], feb["pending"], feb["available"]), (0, 0, 30000))
        self.assertEqual(feb["work_accounts"][0]["balance"], -30000)
        self.assertEqual(self.read("transactions", basis="income")["total"], 1)
        self.assertEqual(self.read("transactions", basis="expense")["total"], 0)
        self.rows[1]["amount"] = 8007
        view = workbench.payload(self.book, {"month": "2025-01", "basis": "non_budget_transfer"})
        self.assertEqual(view["work_funds"]["income"], 30000)
        self.assertEqual(view["work_funds"]["available"], 29993)
        self.assertEqual(view["monthly_report"]["non_budget"]["transfer"]["total"], 7)
        self.assertEqual([r["id"] for r in view["transactions"]["rows"]], ["first"])

    def test_positive_work_balance_and_future_observation_stay_out_of_household_totals(self):
        self.book["accounts"][0].update(opening_balance=70000, opening_confirmed=True)
        self.book["accounts"].append({"id": "card", "name": "信用卡", "type": "credit", "opening_balance": -1})
        self.book["imports"] = [
            {"provider": "user-confirmed-balance-observation", "observed_on": day,
             "observations": [{"account_id": "company", "reported_balance": observed}]}
            for day, observed in [("2025-01-20", 20100), ("2025-02-01", 19999)]
        ]
        data = self.read("accounts", as_of="2025-01-31")
        self.assertEqual(data["totals"], {"assets": 42000, "liabilities": 1, "net_assets": 41999})
        self.assertEqual(data["work_funds"]["available"], 29999)
        account, = data["work_funds"]["work_accounts"]
        self.assertEqual((account["balance"], account["observed"]["amount"]), (20000, 20100))
        self.assertEqual(data["account_balance_groups"][1]["account_ids"], ["company"])
        self.assertEqual(self.read("accounts", account="company")["totals"]["assets"], 0)
        view = workbench.payload(self.book, {"month": "2025-01"})
        self.assertEqual(view["work_funds"], self.read("accounts", month="2025-01")["work_funds"])
        self.assertEqual(view["options"]["accounts"][0]["role"], "work")

    def test_partial_outflow_in_day_account_and_neutral_drilldowns(self):
        self.rows[1].update(amount="8000.01")
        query = {"month": "2025-01", "basis": "expense", "account_scope": "home"}
        view = workbench.payload(self.book, query)
        report = view["monthly_report"]
        self.assertEqual(report["by_day"][-1]["expense"], 0.01)
        self.assertEqual(report["by_account"][0]["expense"], 0.01)
        self.assertEqual(report["non_budget"]["passthrough"]["outflow"], 8000)
        self.assertEqual(view["transactions"]["rows"][0]["expense_effect"], 0.01)
        for kind, expected in [("transfer", "in"), ("expense", "first")]:
            filtered = workbench.payload(self.book, {"month": "2025-01", "basis": "passthrough", "type": kind})
            row, = filtered["transactions"]["rows"]
            self.assertEqual(row["id"], expected)
        self.assertEqual(self.read("transactions", basis="expense", month="2025-02")["total"], 0)

    def test_outgoing_capacity_is_independent_of_search_month_and_pagination(self):
        self.rows.append(dict(self.incoming, id="other", bank_statement_ref="source-2",
                              amount=1, splits=[{"id": "held", "kind": "custody", "amount": 1}]))
        last = self.rows[2]
        last["amount"] = "12000.33"
        last["custody_settlements"].append({"incoming_id": "other", "split_id": "held", "amount": "0.10"})
        self.rows.extend({"id": f"extra-{i}", "type": "expense", "occurred_at": "2025-02-02",
                          "amount": 7, "category": "餐饮", "account_id": "home"} for i in range(workbench.PAGE_SIZE))
        before = copy.deepcopy(self.book)
        for query in ({"month": "2025-02", "page": "2"}, {"month": "all", "query": "last"},
                      {"month": "2025-02", "id": "last"}):
            full = workbench.payload(self.book, query)["transactions"]
            page = workbench.payload(self.book, dict(query, rows_month=query["month"]), rows_only=True)
            self.assertEqual(page["transactions"], full)
            row, = full["rows"]
            self.assertEqual((row["id"], row["custody_settled"], row["custody_remaining"]), ("last", 12000.1, 0.23))
            self.assertEqual([link["incoming_id"] for link in row["custody_settlements"]], ["in", "other"])
        for key, settled, remaining in [("extra-0", 0, 7), ("first", 8000, 0), ("last", 12000.1, 0.23)]:
            tx, = self.read("transactions", id=key)["rows"]
            self.assertEqual((tx["custody_settled"], tx["custody_remaining"]), (settled, remaining))
            if not settled:
                self.assertEqual(tx["custody_settlements"], [])
        self.assertEqual(self.read("work_funds", as_of="2025-01-31")["pending"], 12001)
        self.assertEqual(before, self.book)

    def test_eligibility_checks_roles_links_and_source_owners_across_months(self):
        self.book["accounts"].extend([{"id": "away", "name": "家庭副卡", "type": "bank"},
                                      {"id": "closed", "name": "旧卡", "type": "bank", "archived": True}])
        base = {"type": "expense", "account_id": "home", "occurred_at": "2025-02-10",
                "amount": 12, "category": "餐饮"}
        allowed = {"cash": {}, "other": {"account_id": "away"},
                   "back": {"type": "transfer", "to_account_id": "company"},
                   "excluded": {"excluded_from_totals": True, "category": "余额调整"}}
        blocked = {"work": {"account_id": "company"}, "no-account": {"account_id": None},
                   "family": {"type": "transfer", "to_account_id": "away"}, "closed": {"account_id": "closed"},
                   "advance": {"advance": "open"}, "adjust": {"balance_effect": False},
                   "target": {"to_account_id": "company"}, "linked": {"related_transaction_id": "cash2"},
                   "cash2": {}, "credit": {"type": "income"}, "refund": {"type": "refund"},
                   "same": {"bank_statement_ref": "common"}, "refunded": {}, "fraction": {"amount": "1.001"}}
        self.rows.extend(dict(base, id=key, **values) for key, values in {**allowed, **blocked}.items())
        self.rows.extend([dict(base, id="dup", occurred_at="2025-01-03",
                               sources=[{"provider": "bank", "transaction_id": "common"}]),
                          dict(base, id="later", occurred_at="2025-03-01", type="refund", relation="refund",
                               related_transaction_id="refunded")])
        query = {"month": "2025-02", "rows_month": "2025-02", "day": "2025-02-10"}
        fields = {"custody_settlements", "custody_settled", "custody_remaining"}
        for quick in (False, True):
            page = workbench.payload(self.book, query, rows_only=quick)["transactions"]
            self.assertEqual(page["total"], len(allowed) + len(blocked))
            for row in page["rows"]:
                with self.subTest(row=row["id"], quick=quick):
                    if row["id"] in allowed:
                        self.assertEqual([row["custody_settlements"], row["custody_settled"],
                                          row["custody_remaining"]], [[], 0, 12])
                    else:
                        self.assertFalse(fields.intersection(row))

    def test_no_role_no_splits_preserves_legacy_rules_and_balance(self):
        self.legacy_rules()
        del self.incoming["splits"]
        del self.book["accounts"][0]["role"]
        self.book["accounts"][0]["name"] = "工作卡"
        self.rows[1:] = [dict(self.incoming, id="ordinary", category="家庭调拨", amount=1,
                              bank_statement_ref="source-2")]
        result = self.read("summary", basis="income")
        self.assertEqual(result["by_income_member"], {"本人": 50000})
        self.assertEqual(result["amount"], 50000)
        self.assertEqual(self.read("accounts")["totals"], {"assets": 50001, "liabilities": 50001, "net_assets": 0})
        self.assertEqual(self.read("accounts")["work_funds"]["work_accounts"], [])

    def test_local_request_reads_one_isolated_revision_without_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.json"
            env = {**os.environ, "HOME": folder, "LAZY_LEDGER_FILE": str(path), "LAZY_LEDGER_HOME": folder,
                   "PYTHONDONTWRITEBYTECODE": "1", "LAZY_PYTHON": sys.executable}

            def call(command, *args):
                return subprocess.check_output([str(SCRIPTS / "ledger"), command, "--ledger", str(path), *args],
                                               cwd=folder, env=env)

            def read(action, **params):
                return json.loads(call("request", "--input", json.dumps(dict(action=action, **params))))

            def snapshot():
                return {p: p.read_bytes() for p in path.parent.rglob("*") if p.is_file()}

            call("init", "--git-mode", "off")
            fixture = repository.load(path, create=False)
            self.assertEqual(fixture["git_preference"], "off")
            for key in ("accounts", "transactions", "budgets"):
                fixture[key] = self.book[key]
            repository.save(path, fixture)
            before = snapshot()
            view = read("workbench", month="2025-01")
            accounts = read("accounts", as_of="2025-01-31")
            member = read("summary", month="2025-01", basis="income", member="宝宝")
            row, = read("transactions", member="本人", basis="work")["rows"]
            self.assertEqual(view["revision"], accounts["revision"])
            self.assertEqual(view["work_funds"], accounts["work_funds"])
            self.assertEqual((view["totals"]["income"], member["amount"], row["income_effect"]), (30000, 10000, 20000))
            self.assertEqual(snapshot(), before)


if __name__ == "__main__":
    unittest.main()
