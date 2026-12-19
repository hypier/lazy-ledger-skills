"""Everyday SQLite recording, corrections and confirmed payment rules."""
from sqlite_entry_case import LedgerCase, account, purchase


class DailyRecordTest(LedgerCase):
    def test_incomplete_batch_needs_a_new_preview(self):
        batch = self.request("record", purchase("12", category="外食"), purchase("36", category="交通"),
                             purchase(None, category="咖啡茶饮", note="咖啡忘了多少钱"))
        result = self.write(batch, code=2)
        self.assertEqual(result["conflicts"], [{"row": 3, "code": "invalid_amount"}])
        self.assertIsNone(result["result_hash"])
        self.assertEqual([r["cents"] for r in result["rows"]], [1200, 3600])
        self.assertEqual(self.query()["total"], 0)
        batch["items"][2]["amount"] = "9.90"
        self.assertEqual(self.commit(self.confirmed(batch))["stats_delta"]["expense"], 5790)

    def test_structured_batch_preserves_original_evidence_and_does_not_reparse_notes(self):
        rows = self.record(purchase("14", note="refund 200", source="voice"),
                           purchase("36", note="transfer 5", source="manual"))
        self.assertEqual([(r["note"], r["source"], r["kind"], r["cents"]) for r in rows],
                         [("refund 200", "voice", "expense", 1400), ("transfer 5", "manual", "expense", 3600)])

    def test_duplicate_confirmation_is_scoped_to_one_row(self):
        original, = self.record(purchase())
        distinct = purchase(distinct_from=[original["id"]])
        self.reject(self.request("record", purchase(), allow_duplicate=True))
        self.reject(self.request("record", distinct, purchase()), "likely_duplicate")
        self.record(distinct)
        self.assertEqual(self.query()["total"], 2)

    def test_conflicting_changes_in_one_followup_save_nothing(self):
        one, two = self.record(purchase("12"), purchase("36"))
        self.reject(self.request("edit", dict(tx_id=one["id"], amount="10"), dict(tx_id=one["id"], amount="9")))
        self.assertEqual(self.query("summary")["totals"]["expense"], 4800)
        self.save("edit", dict(tx_id=one["id"], amount="10"), dict(tx_id=two["id"], amount="32"))
        self.assertEqual(self.query("summary")["totals"]["expense"], 4200)

    def test_undo_of_import_allows_explicit_new_decision_on_skipped_rows(self):
        parsed = self.parse()
        parsed["items"].append(dict(purchase("7"), row=8, skip=True))
        parsed["controls"] = {"count": 2, "expense_cents": 1200}
        saved = self.save("import", **parsed)
        self.assertEqual([r["status"] for r in saved["dispositions"]], ["new", "skipped"])
        self.save("undo", target_op_id=saved["op_id"])
        parsed["items"][1]["skip"] = False
        self.save("import", **parsed)
        self.assertEqual(self.query()["total"], 2)

    def test_force_init_cannot_erase_identity_or_configuration(self):
        self.save("account", account(default=True))
        before = self.snapshot()
        self.cli("init", "--book-id", "other", "--force", code=2)
        self.cli("init", "--book-id", "other", code=2)
        self.assertEqual(self.snapshot(), before)

    def test_disabled_and_expired_rules_never_supply_amount(self):
        self.save("rule", dict(match_key="A", fixed_cents=1, enabled=False, confirm=True),
                  dict(match_key="B", fixed_cents=1, expires_on="2001-01-01", confirm=True))
        for merchant in ("A", "B"):
            item = purchase(merchant=merchant)
            del item["amount"]
            self.reject(self.request("record", item), "invalid_amount")
        self.assertEqual(self.query()["total"], 0)

    def test_only_confirmed_fields_survive_observation_promotion(self):
        self.save("account", account("W", type="wechat", name="微信零钱"))
        self.record(*(purchase("38", merchant="星巴克", account_id="W", channel="wechat",
                               occurred_at=day) for day in ("2032-10-30", "2032-10-31")))
        self.assertEqual(self.sql("SELECT * FROM merchant_rules"), [])
        rule = dict(match_key="星巴克", category="餐饮")
        self.reject(self.request("rule", rule), "confirmation_required")
        self.save("rule", dict(rule, confirm=True))
        stored, = self.sql("SELECT * FROM merchant_rules")
        self.assertEqual((stored["match_key"], stored["category"]), ("星巴克", "餐饮"))
        for key in ("fixed_cents", "account_id", "method", "kind", "merchant"):
            self.assertIsNone(stored[key])
        self.reject(self.request("record", dict(merchant="星巴克", kind="expense", occurred_at="2032-11-01")),
                    "invalid_amount")
        row, = self.record(purchase("28", merchant="星巴克", note="星巴克28"))
        self.assertEqual((row["category"], row["cents"]), ("餐饮", 2800))
        self.assertIsNone(row["account_id"])
        self.assertIsNone(row["channel"])
        self.assertEqual(self.query("accounts")["unknown_count"], 1)
        self.assertEqual(self.query("summary", "--category", "餐饮")["count"], 1)

    def test_confirmed_direction_and_explicit_exceptions(self):
        self.save("account", account("C", type="cash"), account("A", type="alipay"), account("W", type="wechat"))
        rule = dict(match_key="小周结算", fixed_cents=50000, kind="income", account_id="C", method="cash",
                    confirm=True)
        self.save("rule", rule)
        item = dict(occurred_at="2032-11-01", merchant="小周结算")
        result = self.save("record", dict(item, category="收入"))
        row, = result["rows"]
        self.assertEqual((row["kind"], row["cents"], row["category"], row["account_id"]),
                         ("income", 50000, "收入", "C"))
        self.assertEqual(result["stats_delta"]["income"], 50000)
        self.assertEqual(result["allocation_delta"], {"income": 50000})
        other, wx = self.record(dict(item, amount="30", kind="expense", account_id="A", channel="alipay"),
                                dict(item, amount="25", kind="expense", account_id="W", channel="wechat",
                                     note="微信 小周结算 支出25"))
        self.assertEqual((other["kind"], other["account_id"], other["channel"]), ("expense", "A", "alipay"))
        self.assertNotEqual(other["category"], "收入")
        self.assertEqual((wx["kind"], wx["account_id"], wx["cents"]), ("expense", "W", 2500))
        once, = self.record(dict(item, amount="402"))
        self.assertEqual((once["cents"], once["kind"], once["account_id"]), (40200, "income", "C"))
        again, = self.record(dict(item, occurred_at="2032-11-02"))
        self.assertEqual((again["kind"], again["cents"], again["channel"]), ("income", 50000, "cash"))
        self.assertEqual(self.query("summary")["totals"], dict(income=140200, expense=5500, refund=0, net=134700))

    def test_budget_delete_removes_only_one_unicode_category(self):
        self.save("budget", dict(month="2026-10", category="餐饮", cents=10000),
                  dict(month="2026-10", category="交通", cents=5000))
        self.assertEqual(self.query("budget")["total"], 2)
        self.save("budget", dict(month="2026-10", category="餐饮", delete=True, confirm=True))
        self.assertEqual(self.query("budget")["rows"], [
            dict(month="2026-10", category="交通", limit=5000, spent=0, remaining=5000)])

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

    def test_large_payment_keeps_explicit_account_even_with_a_negative_balance(self):
        self.save("account", account("W", type="wechat", opening_cents=200000),
                  account("B", opening_cents=2000000, default=True))
        self.save("rule", dict(match_key="京东", account_id="B", method="bank", confirm=True))
        row, = self.record(purchase("8000", merchant="京东", account_id="W", channel="wechat"))
        self.assertEqual((row["account_id"], row["channel"]), ("W", "wechat"))
        accounts = self.query("accounts")
        self.assertEqual({a["id"]: a["balance"] for a in accounts["rows"]}, {"W": -600000, "B": 2000000})
        self.assertEqual(accounts["totals"]["liabilities"], 600000)

    def test_ambiguous_method_does_not_charge_first_account_or_default(self):
        self.save("account", account(default=True), account("other"))
        row, = self.record(purchase(channel="bank", account_id=None))
        self.assertIsNone(row["account_id"])
        self.assertEqual(self.query("accounts")["unknown_count"], 1)

    def test_conflicting_confirmed_rules_and_implicit_transfer_are_reviewed(self):
        self.reject(self.request("rule", dict(match_key="A", aliases=["Tea"], confirm=True),
                                 dict(match_key="Tea", confirm=True)), "invalid_reference")
        self.reject(self.request("record", purchase(kind="transfer")))
        self.assertEqual(self.query()["total"], 0)

    def test_targeted_undo_preserves_unrelated_later_records(self):
        first = self.save("record", purchase("10"))
        self.record(purchase("20"))
        self.save("undo", target_op_id=first["op_id"])
        self.assertEqual([r["cents"] for r in self.query()["rows"]], [2000])
        self.reject(self.request("undo", target_op_id=first["op_id"]), "undo_conflict")

    def test_undo_refuses_a_later_change_to_the_same_row(self):
        receipt = self.save("record", purchase("10"))
        edit = self.save("edit", dict(tx_id=receipt["rows"][0]["id"], amount="15"))
        conflict = self.reject(self.request("undo", target_op_id=receipt["op_id"]), "undo_conflict")
        self.assertIn(edit["op_id"], conflict["blocking_op_ids"])
        self.assertEqual(self.query()["rows"][0]["cents"], 1500)
