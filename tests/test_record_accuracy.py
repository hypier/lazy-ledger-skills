"""Regression cases for everyday recording against isolated ledgers."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ledger_tool
from ledger_core.services import habits, profile
from ledger_core.services.interpretation import parse_text_transactions
from ledger_core.storage import repository


class RecordAccuracyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "synthetic.json"
        self.parser = ledger_tool.build_parser()
        self.command("init", "--git-mode", "off")

    def command(self, *args):
        parsed = self.parser.parse_args([*args, "--ledger", str(self.path)])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            parsed.func(parsed)
        if args[0] != "init":
            return json.loads(output.getvalue())

    def record(self, text, *args):
        return self.command("record", "--json", "--text", text, *args)

    def test_quantity_and_explicit_amount_stay_one_purchase(self):
        args = ("买了 2 杯咖啡花了 38 元", "--amount", "38", "--operation-id", "coffee")
        receipt = self.record(*args)
        self.assertEqual([r["amount"] for r in receipt["added"]], [38])
        self.assertEqual(receipt["added"][0]["note"], args[0])
        self.assertTrue(self.record(*args)["replayed"])
        self.assertEqual(len(repository.load(self.path)["transactions"]), 1)

    def test_override_never_broadcasts_a_total_to_separate_items(self):
        with self.assertRaisesRegex(SystemExit, "amount"):
            self.record("早餐12；打车36", "--amount", "48")
        self.assertEqual(repository.load(self.path)["transactions"], [])
        actual = self.record("早餐12，打车36")
        self.assertEqual([r["amount"] for r in actual["added"]], [12, 36])
        self.assertEqual(self.record("买了2杯咖啡", "--amount", "38")["added"][0]["amount"], 38)
        with self.assertRaises(SystemExit):
            self.record("；")

    def test_times_and_suffixes_are_not_amounts(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        result = self.record("昨晚 8 点打车 36 元")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["added"][0]["amount"], 36)
        self.assertTrue(result["added"][0]["occurred_at"].startswith(yesterday + "T20:00"))
        for text in ("昨天晚上8点半买了2杯咖啡38", "早上9:15买咖啡38元",
                     "刷尾号1234的卡买菜38", "招行信用卡（1234）买菜38元"):
            with self.subTest(text=text):
                self.assertEqual(self.command("parse", "--text", text)["amount"], 38)
        for text in ("买了 2 杯咖啡", "早上9:15买菜", "卡尾号1234"):
            with self.subTest(text=text), self.assertRaisesRegex(SystemExit, "Amount is required"):
                self.record(text)

    def test_preview_preserves_the_missing_row_without_partially_writing(self):
        text = "早餐 12，打车 36，咖啡忘了多少钱。"
        rows = parse_text_transactions(text, ledger=repository.load(self.path), require_amount=False)
        self.assertEqual([(r["category"], r["amount"]) for r in rows],
                         [("外食", 12), ("交通", 36), ("咖啡茶饮", None)])
        with self.assertRaisesRegex(SystemExit, "Amount is required"):
            self.record(text)
        self.assertFalse(repository.load(self.path)["transactions"])

    def test_spoken_fractional_money_and_multiple_items(self):
        for text, amount in (("微信花了十二块五买早餐", 12.5), ("早餐12块5", 12.5),
                             ("打车三十二元五角七分", 32.57), ("午饭三十五块", 35),
                             ("奶茶原价20实付九块九", 9.9), ("电脑1,234.56元", 1234.56)):
            with self.subTest(text=text):
                self.assertEqual(self.command("parse", "--text", text)["amount"], amount)
        rows = self.record("早餐十二块五，咖啡9块9")["added"]
        self.assertEqual([r["amount"] for r in rows], [12.5, 9.9])

    def test_a_card_suffix_requires_a_unique_account(self):
        self.command("account", "update", "--id", "acc_cash", "--default")
        self.command("account", "add", "--name", "甲行信用卡(1234)", "--type", "credit")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(SystemExit, "account_confirmation_required"):
            self.record("刷尾号5678的信用卡加油300")
        self.assertEqual(self.path.read_bytes(), before)
        known = self.record("刷尾号1234的信用卡买菜15")["added"][0]
        self.assertEqual(known["account"], "甲行信用卡(1234)")
        self.command("account", "add", "--name", "乙行信用卡(1234)", "--type", "credit")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(SystemExit, "account_confirmation_required"):
            self.record("尾号1234的卡买菜25")
        self.assertEqual(self.path.read_bytes(), before)

    def test_transfer_is_not_income_and_needs_both_sides(self):
        self.command("account", "update", "--id", "acc_cash", "--default")
        for text in ("信用卡还款到账了2000", "本人账户间调拨到账了500"):
            self.assertEqual(self.command("parse", "--text", text)["type"], "transfer")
            with self.assertRaisesRegex(SystemExit, "transfer"):
                self.record(text)
        receipt = self.record("银行卡还信用卡500")
        self.assertEqual(receipt["after"]["transfer"], 500)
        self.assertEqual(receipt["after"]["expense"], 0)
        self.assertEqual(receipt["after"]["income"], 0)

    def test_repayment_fee_is_spending_from_the_paying_account(self):
        receipt = self.record("银行卡信用卡还款手续费3元")
        row = receipt["added"][0]
        self.assertEqual((row["type"], row["account"]), ("expense", "银行卡"))
        self.assertNotIn("to_account_id", row)
        self.assertEqual(receipt["after"]["expense"], 3)
        self.assertEqual(receipt["after"]["transfer"], 0)
        self.assertEqual(self.record("银行卡信用卡还款200元")["after"]["transfer"], 200)
        self.assertEqual(self.command("parse", "--text", "存款利息20元")["type"], "income")

    def test_failed_or_reversed_repayment_cannot_be_auto_recorded(self):
        for text in ("银行卡信用卡还款失败200元", "银行卡信用卡还款退回100元",
                     "早餐12；微信还信用卡500元失败", "银行卡信用卡还款 100 元被退回"):
            with self.subTest(text=text), self.assertRaisesRegex(SystemExit, "还款"):
                self.record(text)
        self.assertFalse(repository.load(self.path)["transactions"])

    def test_only_confirmed_fields_survive_observation_promotion(self):
        self.record("昨天微信星巴克38")
        self.record("前天微信星巴克38")
        self.command("habit", "set", "--phrase", "星巴克", "--category", "餐饮")
        rules = profile.read(self.path)[0]["habits"]
        for key in ("amount", "account", "account_id", "method", "type", "merchant"):
            self.assertNotIn(key, rules[0])
        with self.assertRaisesRegex(SystemExit, "Amount is required"):
            self.record("星巴克")
        row = self.record("星巴克28")["added"][0]
        self.assertEqual(row["category"], "餐饮")
        self.assertNotIn("account_id", row)
        self.assertEqual(row["field_evidence"]["category"]["kind"], "confirmed_rule")
        self.assertEqual(row["field_evidence"]["amount"]["kind"], "parsed_text")

    def test_permission_for_a_specific_phrase_does_not_extend_to_the_merchant(self):
        self.command("habit", "set", "--phrase", "星巴克早餐", "--merchant", "星巴克",
                     "--amount", "12", "--category", "餐饮")
        self.assertEqual(self.record("星巴克早餐")["added"][0]["category"], "餐饮")
        with self.assertRaisesRegex(SystemExit, "Amount is required"):
            self.record("星巴克拿铁")
        self.assertEqual(self.record("星巴克拿铁28")["added"][0]["category"], "咖啡茶饮")

    def test_confirming_the_same_category_records_evidence_for_that_field(self):
        row = self.record("星巴克28", "--confidence", "0.3")["added"][0]
        self.command("update", "--id", row["id"], "--category", row["category"])
        saved = repository.load(self.path)["transactions"][0]
        self.assertEqual(saved["field_evidence"]["category"], {"kind": "user", "value": row["category"]})
        self.assertEqual(saved["field_evidence"]["amount"], row["field_evidence"]["amount"])

    def test_unlocked_legacy_amount_cannot_become_a_price_on_reload(self):
        rules = profile.empty_profile()
        rules["habits"] = [
            {"phrase": "星巴克", "amount": 38, "amount_locked": False,
             "category": "餐饮", "account_id": "acc_cash", "method": "cash"},
            {"phrase": "公交", "amount": 2},
        ]
        profile.profile_path(self.path).write_text(profile.render(rules))
        with self.assertRaisesRegex(SystemExit, "Amount is required"):
            self.record("星巴克")
        self.assertNotIn("account_id", self.record("星巴克39")["added"][0])
        self.assertEqual(self.record("公交")["added"][0]["amount"], 2)
        self.assertEqual(profile.read(self.path)[0], rules)

    def test_confirmed_direction_and_explicit_exceptions(self):
        self.command("habit", "set", "--phrase", "小周结算", "--amount", "500",
                     "--type", "income", "--account", "现金", "--pin")
        result = self.record("小周结算")
        row = result["added"][0]
        self.assertEqual((row["type"], row["amount"], row["category"]), ("income", 500, "收入"))
        self.assertEqual(result["after"]["income"], 500)
        self.assertEqual(result["event"]["type"], "income")
        self.assertEqual(self.command("parse", "--text", "小周结算")["event"]["name"], "income")
        row = self.record("小周结算 30", "--type", "expense", "--account", "支付宝")["added"][0]
        self.assertEqual((row["type"], row["account"], row["method"]), ("expense", "支付宝", "alipay"))
        self.assertNotEqual(row["category"], "收入")
        row = self.record("微信 小周结算 支出25")["added"][0]
        self.assertEqual((row["type"], row["account"]), ("expense", "微信零钱"))
        once = self.record("小周结算", "--amount", "402")
        self.assertFalse(once["used_habits"][0]["amount_from_habit"])
        self.assertEqual(once["added"][0]["amount"], 402)
        self.assertEqual(self.command("parse", "--text", "小周结算")["type"], "income")

    def test_period_comparison_is_for_the_recorded_month_even_on_retry(self):
        self.record("2024-01-01 晚饭16")
        args = ("2024-01-02 午饭12；2024-02-01 咖啡28", "--operation-id", "travel")
        receipt = self.record(*args)
        self.record("2024-01-03 地铁4")
        for item in (receipt, self.record(*args)):
            self.assertEqual(item["before"]["expense"], 16)
            self.assertEqual(item["after"]["label"], "2024-01")
            self.assertEqual(item["after"]["expense"], 28)
            self.assertEqual([(m["key"], m["before"]["expense"], m["totals"]["expense"])
                              for m in item["months"]], [("2024-01", 16, 28), ("2024-02", 0, 28)])

    def test_usage_profile_token_tracks_inputs_and_skips_large_evidence(self):
        self.record("星巴克28")
        ledger = repository.load(self.path)
        habits.refresh_usage_profile(ledger)
        row = ledger["transactions"][0]
        row["field_evidence"] = {"note": "x" * 1000}
        self.assertFalse(habits.refresh_usage_profile(ledger))
        row["category"] = "交通"
        self.assertTrue(habits.refresh_usage_profile(ledger))
        self.assertEqual(ledger["preferences"]["usage_profile"]["top_categories"], ["交通"])
