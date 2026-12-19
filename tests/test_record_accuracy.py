"""Everyday recording after the text CLI retired.

Examples pair the retained, pure text checks with independent structured
requests like those supplied by the skill. Only SQLite receipts authorize
facts, and neither notes nor a draft can supply missing user decisions.
"""
import json
import sys
from datetime import date, datetime, timedelta, timezone

from sqlite_entry_case import LedgerCase, ROOT, account, purchase
from ledger_core.domain.model import empty_ledger
from ledger_core.services import habits
from ledger_core.services.interpretation import parse_text_transactions


class RecordAccuracyTest(LedgerCase):
    def drafts(self, text, *, require_amount=True):
        # Exercise the existing pure helper on synthetic data, never as a write path.
        ledger = empty_ledger()
        ledger["accounts"] = self.query("accounts")["rows"]
        default, = self.sql("SELECT default_account_id FROM meta")
        ledger["preferences"].update(default)
        return parse_text_transactions(text, ledger=ledger, require_amount=require_amount)

    def test_quantity_and_explicit_amount_stay_one_purchase(self):
        text = "买了 2 杯咖啡花了 38 元"
        draft, = self.drafts(text)
        self.assertEqual(draft["amount"], 38)
        item = purchase("38", merchant="咖啡", note=text, source="voice")
        req = self.confirmed(self.request("record", item, op_id="coffee"))
        receipt = self.commit(req)
        self.assertEqual([(r["cents"], r["note"]) for r in receipt["rows"]], [(3800, text)])
        self.assertTrue(self.write(req)["replayed"])
        self.assertEqual(self.query()["total"], 1)
        self.assertEqual(self.query("summary")["totals"]["expense"], 3800)

    def test_override_never_broadcasts_a_total_to_separate_items(self):
        for text in ("早餐12；打车36", "早餐12，打车36"):
            self.assertEqual([d["amount"] for d in self.drafts(text)], [12, 36])
        rows = [purchase("12", note="早餐12"), purchase("36", note="打车36")]
        self.reject(self.request("record", *rows, amount="48"), "invalid_request")
        self.assertEqual(self.query()["total"], 0)
        self.assertEqual([r["cents"] for r in self.record(*rows)], [1200, 3600])
        text = "买了2杯咖啡"
        with self.assertRaisesRegex(SystemExit, "Amount is required"):
            self.drafts(text)
        self.assertEqual(self.record(purchase("38", note=text))[0]["cents"], 3800)
        self.assertEqual(self.drafts("；"), [])
        self.reject(self.request("record"), "invalid_request")
        self.assertEqual(self.query()["total"], 3)

    def test_times_and_suffixes_are_not_amounts(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        text = "昨晚 8 点打车 36 元"
        draft, = self.drafts(text)
        self.assertEqual(draft["amount"], 36)
        self.assertTrue(draft["occurred_at"].startswith(yesterday + "T20:00"))
        local = yesterday + "T20:00+08:00"
        saved, = self.record(purchase("36", occurred_at=local, date_only=False, note=text))
        self.assertEqual((saved["cents"], saved["day"], saved["precision"]), (3600, yesterday, -1))
        self.assertEqual(datetime.fromtimestamp(saved["at_us"] // 1000000, timezone.utc).isoformat(),
                         yesterday + "T12:00:00+00:00")
        for text in ("昨天晚上8点半买了2杯咖啡38", "早上9:15买咖啡38元",
                     "刷尾号1234的卡买菜38", "招行信用卡（1234）买菜38元"):
            with self.subTest(text=text):
                draft, = self.drafts(text)
                self.assertEqual(draft["amount"], 38)
        for text in ("买了 2 杯咖啡", "早上9:15买菜", "卡尾号1234"):
            with self.subTest(text=text):
                with self.assertRaisesRegex(SystemExit, "Amount is required"):
                    self.drafts(text)
                self.reject(self.request("record", purchase(None, note=text)), "invalid_amount")
        self.assertEqual(self.query()["total"], 1)

    def test_preview_preserves_the_missing_row_without_partially_writing(self):
        text = "早餐 12，打车 36，咖啡忘了多少钱。"
        drafts = self.drafts(text, require_amount=False)
        self.assertEqual([(r["category"], r["amount"]) for r in drafts],
                         [("外食", 12), ("交通", 36), ("咖啡茶饮", None)])
        with self.assertRaisesRegex(SystemExit, "Amount is required"):
            self.drafts(text)
        batch = self.request("record", purchase("12", category="外食"), purchase("36", category="交通"),
                             purchase(None, category="咖啡茶饮", note="咖啡忘了多少钱"))
        result = self.write(batch, code=2)
        self.assertEqual(result["conflicts"], [{"row": 3, "code": "invalid_amount"}])
        self.assertIsNone(result["result_hash"])
        self.assertEqual([r["cents"] for r in result["rows"]], [1200, 3600])
        self.assertEqual(self.query()["total"], 0)
        batch["items"][2]["amount"] = "9.90"
        self.assertEqual(self.commit(self.confirmed(batch))["stats_delta"]["expense"], 5790)

    def test_spoken_fractional_money_and_multiple_items(self):
        for text, amount, cents in (("微信花了十二块五买早餐", "12.50", 1250), ("早餐12块5", "12.5", 1250),
                                    ("打车三十二元五角七分", "32.57", 3257), ("午饭三十五块", "35", 3500),
                                    ("奶茶原价20实付九块九", "9.9", 990), ("电脑1,234.56元", "1234.56", 123456)):
            with self.subTest(text=text):
                draft, = self.drafts(text)
                self.assertEqual(draft["amount"], cents / 100)
                row, = self.write(self.request("record", purchase(amount, note=text)))["rows"]
                self.assertEqual((row["note"], row["cents"]), (text, cents))
        self.assertEqual(self.query()["total"], 0)
        drafts = self.drafts("早餐十二块五，咖啡9块9")
        self.assertEqual([r["amount"] for r in drafts], [12.5, 9.9])
        rows = self.record(purchase("12.50", note="早餐十二块五"), purchase("9.90", note="咖啡9块9"))
        self.assertEqual([r["cents"] for r in rows], [1250, 990])
        self.assertEqual(self.query("summary")["totals"]["expense"], 2240)

    def test_a_card_suffix_requires_a_unique_account(self):
        self.save("account", account("C", name="现金", type="cash", default=True),
                  account("A", name="甲行信用卡(1234)", type="credit"))
        before = self.snapshot()
        text = "刷尾号5678的信用卡加油300"
        unknown, = self.drafts(text)
        self.assertTrue(unknown["_unresolved_card"])
        self.assertNotIn("account_id", unknown)
        self.reject(self.request("record", purchase("300", note=text, account_id="5678")), "invalid_reference")
        self.assertEqual(before, self.snapshot())
        text = "刷尾号1234的信用卡买菜15"
        known, = self.drafts(text)
        self.assertEqual((known["account"], known["account_id"]), ("甲行信用卡(1234)", "A"))
        paid = self.save("record", purchase("15", note=text, account_id=known["account_id"]))
        self.assertEqual(paid["balance_delta"], {"A": -1500})
        self.save("account", account("B", name="乙行信用卡(1234)", type="credit"))
        before = self.snapshot()
        text = "尾号1234的卡买菜25"
        ambiguous, = self.drafts(text)
        self.assertTrue(ambiguous["_unresolved_card"])
        self.assertNotIn("account_id", ambiguous)
        self.reject(self.request("record", purchase("25", note=text, account_id="1234")), "invalid_reference")
        self.assertEqual(before, self.snapshot())

    def test_transfer_is_not_income_and_needs_both_sides(self):
        self.save("account", account("C", name="现金", type="cash", default=True),
                  account("B", name="银行卡"), account("K", name="信用卡", type="credit"))
        for text, amount, destination in (("信用卡还款到账了2000", "2000", "K"), ("本人账户间调拨到账了500", "500", None)):
            draft, = self.drafts(text)
            self.assertEqual(draft["type"], "transfer")
            item = purchase(amount, kind="transfer", note=text, to_account_id=destination)
            self.reject(self.request("record", item), "route_mismatch")
        self.assertEqual(self.query()["total"], 0)
        draft, = self.drafts("银行卡还信用卡500")
        self.assertEqual((draft["type"], draft["account_id"], draft["to_account_id"]), ("transfer", "B", "K"))
        receipt = self.save("record", purchase("500", kind="transfer", account_id="B", to_account_id="K"))
        self.assertEqual(receipt["balance_delta"], {"B": -50000, "K": 50000})
        self.assertEqual(receipt["allocation_delta"], {"neutral": 50000})
        self.assertEqual(self.query("summary")["totals"], dict(expense=0, income=0, refund=0, net=0))

    def test_repayment_fee_is_spending_from_the_paying_account(self):
        self.save("account", account("B", name="银行卡"), account("K", name="信用卡", type="credit"))
        fee, = self.drafts("银行卡信用卡还款手续费3元")
        self.assertEqual((fee["type"], fee["account_id"]), ("expense", "B"))
        self.assertIsNone(fee.get("to_account_id"))
        charge = self.save("record", purchase("3", account_id="B", note=fee["note"]))
        self.assertEqual(charge["balance_delta"], {"B": -300})
        self.assertEqual(charge["allocation_delta"], {"expense": 300})
        self.assertIsNone(charge["rows"][0]["to_account_id"])
        repay, = self.drafts("银行卡信用卡还款200元")
        self.assertEqual(repay["type"], "transfer")
        receipt = self.save("record", purchase("200", kind="transfer", account_id="B", to_account_id="K"))
        self.assertEqual(receipt["allocation_delta"], {"neutral": 20000})
        interest, = self.drafts("存款利息20元")
        self.assertEqual(interest["type"], "income")
        self.record(purchase("20", account_id="B", kind="income", note=interest["note"]))
        self.assertEqual(self.query("summary")["totals"], dict(expense=300, income=2000, refund=0, net=1700))

    def test_failed_or_reversed_repayment_cannot_be_auto_recorded(self):
        self.save("account", account("B", name="银行卡"), account("K", name="信用卡", type="credit"),
                  account("W", name="微信零钱", type="wechat"))
        for text in ("银行卡信用卡还款失败200元", "银行卡信用卡还款退回100元",
                     "早餐12；微信还信用卡500元失败", "银行卡信用卡还款 100 元被退回"):
            with self.subTest(text=text), self.assertRaisesRegex(SystemExit, "还款"):
                self.drafts(text)
        # The real statement adapter must also stop an unresolved batch before writing.
        for status in ("还款失败", "还款退回"):
            csv = ("交易日期,摘要,支出金额,收入金额,当前状态,流水号\n"
                   "2032-11-01,早餐,12,,成功,01\n"
                   f"2032-11-01,信用卡还款,200,,{status},02\n")
            error = self.cli("parse", "--stdin", "--provider", "bank", "--issuer", "I",
                             "--account-id", "B", "--format", "csv", stdin=csv.encode(), code=2)
            self.assertEqual(error["conflicts"], [{"code": "confirmation_required", "row": 3}])
        self.assertEqual(self.query()["total"], 0)
        self.assertEqual(self.query("accounts")["totals"]["owned"], 0)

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

    def test_permission_for_a_specific_phrase_does_not_extend_to_the_merchant(self):
        self.save("rule", dict(match_key="星巴克早餐", merchant="星巴克", fixed_cents=1200,
                               category="餐饮", confirm=True))
        item = dict(kind="expense", occurred_at="2032-11-01", merchant="星巴克早餐")
        saved, = self.record(item)
        self.assertEqual((saved["category"], saved["cents"]), ("餐饮", 1200))
        for other in ("星巴克", "星巴克拿铁"):
            self.reject(self.request("record", dict(item, merchant=other)), "invalid_amount")
        draft, = self.drafts("星巴克拿铁28")
        self.assertEqual(draft["category"], "咖啡茶饮")
        latte, = self.record(purchase("28", merchant="星巴克拿铁", category=draft["category"]))
        self.assertEqual((latte["category"], latte["cents"]), ("咖啡茶饮", 2800))
        self.assertEqual(self.query("summary")["totals"]["expense"], 4000)

    def test_confirming_the_same_category_records_evidence_for_that_field(self):
        original, = self.record(purchase("28", merchant="星巴克", category="咖啡茶饮", note="星巴克28",
                                         refs=[dict(namespace="wechat", ref="0001")]))
        # Stage 0 keeps the confirmed operation and request hash. A same-amount
        # edit has an identical after-image but must not replay this category edit.
        edit = dict(tx_id=original["id"], category="咖啡茶饮")
        req = self.confirmed(self.request("edit", edit))
        receipt = self.commit(req)
        self.assertEqual(receipt["rows"], [original])
        self.assertEqual(receipt["stats_delta"]["expense"], 0)
        logged, = self.sql("SELECT op_id, json_extract(receipt, '$.rows[0].category') AS category "
                           "FROM operations WHERE action='edit'")
        self.assertEqual(logged, {"op_id": req["op_id"], "category": "咖啡茶饮"})
        self.assertTrue(self.write(req)["replayed"])
        other = dict(req, items=[dict(tx_id=original["id"], amount="28")])
        self.reject(other, "op_id_conflict")
        self.assertEqual(self.sql("SELECT match_key FROM merchant_rules"), [])
        saved, = self.query()["rows"]
        self.assertEqual((saved["cents"], saved["refs"]), (2800, original["refs"]))

    def test_unlocked_legacy_amount_cannot_become_a_price_on_reload(self):
        # Only prepare a sealed, fictional source. Never run migration or open
        # an installed profile. Stage 0 requires explicit locking even for 公交.
        import test_sqlite_migration_fixture as fixture
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
            self.addCleanup(sys.path.remove, str(ROOT))
        from tools import migrate_v2

        pkg = fixture.package()
        pkg["profile"]["habits"] = [
            dict(phrase="星巴克", amount=38, amount_locked=False,
                 category="餐饮", account_id="K", method="cash"),
            dict(phrase="公交", amount=2),
        ]
        source = self.root / "synthetic.json"
        digest = fixture.seal(source, pkg)
        before = source.read_bytes()
        tables, _ = migrate_v2.prepare(source, digest, self.root)
        rules = [r for r in tables["merchant_rules"] if r["match_key"] in ("星巴克", "公交")]
        self.assertCountEqual([(r["match_key"], r["enabled"], r["fixed_cents"]) for r in rules],
                              [("星巴克", 0, None), ("公交", 0, None)])
        self.save("account", account("K", type="cash"))
        self.save("rule", *(dict(r, aliases=json.loads(r["aliases"]), confirm=True) for r in rules))
        for name in ("星巴克", "公交"):
            self.reject(self.request("record", dict(kind="expense", merchant=name, occurred_at="2032-11-01")),
                        "invalid_amount")
        row, = self.record(purchase("39", merchant="星巴克"))
        self.assertIsNone(row["account_id"])
        self.assertIsNone(row["category"])
        self.assertEqual(row["cents"], 3900)
        self.save("rule", dict(match_key="公交", enabled=True, fixed_cents=200, confirm=True))
        bus, = self.record(dict(kind="expense", merchant="公交", occurred_at="2032-11-01"))
        self.assertEqual(bus["cents"], 200)
        self.assertEqual(source.read_bytes(), before)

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

    def test_period_comparison_is_for_the_recorded_month_even_on_retry(self):
        def months():
            return [self.query("summary", "--start", start, "--end", end)["totals"]["expense"]
                    for start, end in (("2024-01-01", "2024-02-01"), ("2024-02-01", "2024-03-01"))]

        self.record(purchase("16", occurred_at="2024-01-01", note="晚饭16"))
        self.assertEqual(months(), [1600, 0])
        req = self.confirmed(self.request("record", purchase("12", occurred_at="2024-01-02", note="午饭12"),
                                          purchase("28", occurred_at="2024-02-01", note="咖啡28"), op_id="travel"))
        receipt = self.commit(req)
        self.assertEqual(months(), [2800, 2800])
        self.record(purchase("4", occurred_at="2024-01-03", note="地铁4"))
        replay = self.write(req)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["revision"], receipt["revision"])
        self.assertEqual(replay["current_revision"], self.revision)
        for result in (receipt, replay):
            self.assertEqual([r["day"] for r in result["rows"]], ["2024-01-02", "2024-02-01"])
            self.assertEqual(result["stats_delta"]["budgets"], {"2024-01": {"": 1200}, "2024-02": {"": 2800}})
        self.assertEqual(months(), [3200, 2800])

    def test_usage_profile_token_tracks_inputs_and_skips_large_evidence(self):
        original, = self.record(purchase("28", merchant="星巴克", category="咖啡茶饮"))
        ledger = empty_ledger()
        row = dict(id=original["id"], type=original["kind"], category=original["category"],
                   occurred_at=original["day"], amount=original["cents"] / 100)
        ledger["transactions"] = [row]
        self.assertTrue(habits.refresh_usage_profile(ledger))
        row["field_evidence"] = {"note": "x" * 1000}
        self.assertFalse(habits.refresh_usage_profile(ledger))
        self.save("edit", dict(tx_id=original["id"], category="交通"))
        saved, = self.query()["rows"]
        row["category"] = saved["category"]
        self.assertTrue(habits.refresh_usage_profile(ledger))
        self.assertEqual(ledger["preferences"]["usage_profile"]["top_categories"], ["交通"])
        self.assertEqual(self.sql("SELECT * FROM merchant_rules"), [])
