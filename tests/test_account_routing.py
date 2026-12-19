"""Confirmed payment facts never change because another account is richer."""
import unittest

from sqlite_entry_case import LedgerCase, account, purchase
from ledger_core.domain.model import empty_ledger
from ledger_core.services.habits import affordable_account
from ledger_core.services.interpretation import parse_text_transaction
from ledger_voice import describe_row


class LargeExpenseAccountTest(LedgerCase):
    def setUp(self):
        super().setUp()
        self.save("account", account("W", name="微信零钱", type="wechat", opening_cents=200000, default=True),
                  account("B", name="银行卡", opening_cents=2000000))
        self.record(purchase("38", merchant="星巴克", account_id="W", channel="wechat"))

    def draft(self, text):
        # Retain the old explanation check separately from the SQLite decision.
        ledger = empty_ledger()
        ledger["accounts"] = [dict(a, opening_balance=a["opening_cents"] / 100)
                              for a in self.query("accounts")["rows"]]
        default, = self.sql("SELECT default_account_id FROM meta")
        ledger["preferences"].update(default)
        return parse_text_transaction(text, ledger=ledger)

    def default_purchase(self, merchant, amount, note):
        draft = self.draft(note)
        self.assertEqual((draft["account"], draft["account_id"], draft["method"]), ("微信零钱", "W", "wechat"))
        self.assertIn("已确认", draft["account_reason"])
        return purchase(amount, merchant=merchant, note=note, account_id=draft["account_id"], channel=draft["method"])

    def test_small_purchase_keeps_the_confirmed_account(self):
        req = self.request("record", self.default_purchase("美团外卖", "45", "美团外卖45"))
        preview = self.write(req)
        self.assertEqual(preview["balance_delta"], {"W": -4500})
        self.assertEqual(self.commit(self.confirmed(req))["rows"][0]["account_id"], "W")
        # Without confirmed routing evidence a missing account remains a gap.
        unknown, = self.record(purchase("46", merchant="小店"))
        self.assertIsNone(unknown["account_id"])
        self.assertEqual(self.query("accounts")["unknown_count"], 1)

    def test_large_purchase_keeps_confirmed_account(self):
        draft = self.draft("京东买了台电脑8000")
        self.assertEqual((draft["account"], draft["method"]), ("微信零钱", "wechat"))
        self.assertIn("已确认", draft["account_reason"])
        self.save("rule", dict(match_key="京东", account_id="W", method="wechat", confirm=True))
        result = self.save("record", purchase("8000", merchant="京东", note="京东买了台电脑8000"))
        row, = result["rows"]
        self.assertEqual((row["account_id"], row["channel"]), ("W", "wechat"))
        self.assertEqual(result["balance_delta"], {"W": -800000})

    def test_amount_never_changes_account(self):
        small = self.default_purchase("超市", "1500", "超市囤货1500")
        large = self.default_purchase("京东", "3000", "京东买了台显示器3000")
        rows = self.record(small, large)
        self.assertEqual([(r["cents"], r["account_id"]) for r in rows], [(150000, "W"), (300000, "W")])
        self.assertEqual(self.query("transactions", "--account-id", "B")["total"], 0)

    def test_reply_does_not_invent_a_different_payment_account(self):
        row, = self.record(self.default_purchase("京东", "8000", "京东买了台电脑8000"))
        payer, = self.query("accounts", "--account-id", row["account_id"])["rows"]
        out = describe_row(dict(row, account=payer["name"], amount=row["cents"] / 100), "CNY")
        self.assertIn("¥8,000.00", out)
        self.assertNotIn("银行卡", out)
        self.assertIn("微信零钱", out)
        self.assertNotIn("余额不够", out)

    def test_negative_book_balance_is_not_hidden_by_reassignment(self):
        self.record(self.default_purchase("京东", "8000", "京东买了台电脑8000"))
        accounts = self.query("accounts")
        self.assertEqual({a["name"]: a["balance"] for a in accounts["rows"]},
                         {"微信零钱": -603800, "银行卡": 2000000})
        self.assertEqual(accounts["totals"]["liabilities"], 603800)

    def test_explicit_account_is_never_overridden(self):
        self.save("settings", dict(default_account_id="B"))
        self.save("rule", dict(match_key="京东", account_id="B", method="bank", confirm=True))
        draft = self.draft("微信买了台电脑8000")
        self.assertEqual(draft["account"], "微信零钱")
        self.assertIsNone(draft.get("account_reason"))
        row, = self.record(purchase("8000", merchant="京东", note="微信买了台电脑8000",
                                    account_id="W", channel="wechat"))
        self.assertEqual((row["account_id"], row["channel"]), ("W", "wechat"))
        self.assertEqual(self.sql("SELECT default_account_id FROM meta"), [{"default_account_id": "B"}])
        self.assertEqual(self.query("transactions", "--account-id", "B")["total"], 0)

    def test_advance_is_not_rerouted(self):
        # Open advances are pending review in Stage 0. Never turn one into
        # spending on a better-funded account or a payment without custody.
        text = "给公司垫付差旅3000"
        self.assertEqual(self.draft(text)["advance"], "open")
        pending = self.default_purchase("公司", "3000", text)
        before = self.snapshot()
        self.reject(self.request("record", dict(pending, advance="open")), "invalid_request")
        self.reject(self.request("record", dict(pending, work_source="company", excluded_from_totals=1,
                    allocations=[dict(kind="pay", part="p", cents=300000,
                                      parent_tx="missing", parent_part="c")])), "invalid_reference")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.query("summary")["totals"]["expense"], 3800)


class AffordabilityHelperTest(unittest.TestCase):
    def test_picks_the_richest_account(self):
        ledger = empty_ledger()
        for account in ledger["accounts"]:
            if account["id"] == "acc_wechat":
                account["opening_balance"] = 500
            if account["id"] == "acc_bank":
                account["opening_balance"] = 9000
            if account["id"] == "acc_alipay":
                account["opening_balance"] = 3000
        best = affordable_account(ledger, 4000)
        self.assertEqual(best["name"], "银行卡")

    def test_returns_none_when_nothing_can_cover_it(self):
        ledger = empty_ledger()
        for account in ledger["accounts"]:
            account["opening_balance"] = 10
        self.assertIsNone(affordable_account(ledger, 4000))


if __name__ == "__main__":
    unittest.main()
