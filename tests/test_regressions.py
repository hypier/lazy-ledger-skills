"""Data-integrity checks across the CLI, independent writers and offline diagnostics."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor

from sqlite_entry_case import LedgerCase, ScratchCase, account, purchase
from ledger_core.domain.model import empty_ledger
from ledger_core.services.inspections import doctor_report


class DataIntegrityTest(LedgerCase):
    def test_parallel_adds_do_not_lose_transactions(self):
        items = [purchase("1", merchant=f"并行{i}", category="其他",
                          refs=[dict(namespace="wechat", ref=f"wx{i}")]) for i in range(12)]
        confirmations = [self.confirmed(self.request("record", item)) for item in items]

        def submit(req):
            # Independent wrapper processes must not share the in-process CLI's stdio.
            argv = ["write", "--db", str(self.db), "--stdin"]
            code, out, err = ScratchCase.invoke(self, argv, json.dumps(req).encode())
            return code, json.loads(out or err)

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(submit, confirmations))
        self.assertEqual([code for code, _ in results].count(0), 1)
        self.assertEqual(self.query()["total"], 1)
        self.revision = 1
        for (status, receipt), item in zip(results, items):
            if status:
                self.assertEqual(status, 2)
                self.assertEqual(receipt["conflicts"][0]["code"], "stale_revision")
                self.assertFalse(receipt["saved"])
                self.record(item)
        rows = self.query()["rows"]
        self.assertCountEqual([r["merchant"] for r in rows], [f"并行{i}" for i in range(12)])
        self.assertEqual(self.query("summary")["totals"]["expense"], 1200)
        self.assertEqual(self.revision, 12)

    def test_backups_keep_multiple_snapshots_from_one_day(self):
        first = self.snapshot()
        self.record(purchase())
        second = self.snapshot()
        backups = list((self.root / "backups").glob("*.json"))
        self.assertEqual(len(backups), 2)
        self.assertEqual(len({path.name for path in backups}), 2)
        self.assertCountEqual([p.read_bytes() for p in backups], [first, second])
        self.assertEqual([json.loads(b)["counts"]["transactions"] for b in (first, second)], [0, 1])

    def test_budget_delete_removes_only_one_unicode_category(self):
        self.save("budget", dict(month="2026-10", category="餐饮", cents=10000),
                  dict(month="2026-10", category="交通", cents=5000))
        self.assertEqual(self.query("budget")["total"], 2)
        self.save("budget", dict(month="2026-10", category="餐饮", delete=True, confirm=True))
        self.assertEqual(self.query("budget")["rows"], [
            dict(month="2026-10", category="交通", limit=5000, spent=0, remaining=5000)])

    def test_unknown_explicit_account_is_rejected(self):
        self.reject(self.request("record", purchase("9", account_id="不存在的卡")), "invalid_reference")
        self.assertEqual(self.query()["rows"], [])

    def test_doctor_survives_a_corrupt_amount(self):
        ledger = empty_ledger()
        ledger["transactions"].append(dict(id="bad_amount", type="expense", amount="abc",
                                           currency="CNY", category="其他", source="manual",
                                           occurred_at="2026-10-01T12:00:00+08:00"))
        issues = doctor_report(ledger)["issues"]
        self.assertIn(("bad_amount", "invalid_amount"), {(r.get("id"), r["code"]) for r in issues})
        self.reject(self.request("record", purchase("abc")), "invalid_amount")
        self.assertEqual(self.query()["rows"], [])

    def test_excluded_expense_is_not_counted_by_budget(self):
        self.save("account", account("acc_cash", type="cash"))
        row, = self.record(purchase("100", account_id="acc_cash", category="餐饮", excluded_from_totals=True,
                                    allocations=[dict(part="1", kind="neutral", cents=10000)]))
        self.assertEqual(row["excluded_from_totals"], 1)
        self.assertEqual(self.query("accounts")["rows"][0]["balance"], -10000)
        self.save("budget", dict(month="2032-11", category="餐饮", cents=5000))
        self.assertEqual(self.query("budget")["rows"][0]["spent"], 0)
        self.assertEqual(self.query("summary")["totals"]["expense"], 0)
        self.assertEqual(self.sql("SELECT count(*) AS n FROM transactions WHERE excluded_from_totals=1"), [{"n": 1}])


if __name__ == "__main__":
    unittest.main()
