"""Local synthetic exports exercising the SQLite import adapter boundary."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ledger_core.match import link_patch, match, normalize, parse_statement


WECHAT = "交易时间,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号\n"
BANK = "交易日期,摘要,支出金额,收入金额,余额,流水号\n"
CREDIT = "消费日期,交易说明,入账金额,交易性质,交易号\n"
NORMAL = "occurred_at,type,amount,merchant\n"
DAY = "2032-11-01"
ZONE = "Asia/Shanghai"


class StatementTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "synthetic.csv"

    def parse(self, text, *, provider=None, encoding="utf-8", **options):
        raw = text.encode(encoding)
        self.path.write_bytes(raw)
        result = parse_statement(self.path, provider=provider, options=options)
        self.assertEqual(set(result), {"file_hash", "items", "controls"})
        self.assertEqual(result["file_hash"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(result, json.loads(json.dumps(result)))
        return result

    def reject(self, code, text, *, line=None, **options):
        with self.assertRaises(ValueError) as error:
            self.parse(text, **options)
        actual, details = error.exception.args
        self.assertEqual(actual, code)
        self.assertIsInstance(details, dict)
        if line is not None:
            self.assertEqual(details["row"], line)
        self.assertNotIn(str(self.path), str(error.exception))
        self.assertNotIn("示例文本", str(error.exception))

    def test_wechat_bom_control_totals_and_physical_rows(self):
        text = ("微信支付账单\r\n共 3 笔\r\n支出：1笔，1,203.17元\r\n收入: 1笔 3.10元\r\n" + WECHAT +
                '2032/11/01 00:01:03.125,店甲,"示例\n文本",支出,"￥1,203.17",信用卡,支付成功,0007\t,0007\n'
                "\n2032-11-01,店乙,测试,收入,3.1,零钱,收款成功,0008,无\n"
                "2032-11-01,店丙,测试,支出,1.23,零钱,交易关闭,0009,--\n")
        result = self.parse(text, encoding="utf-8-sig", expected_count=3, expected_total="1207.50")
        self.assertEqual(result["controls"], {"count": 3, "income_cents": 310, "expense_cents": 120317,
                                             "refund_cents": None, "transfer_cents": None})
        self.assertEqual([item["row"] for item in result["items"]], [6, 9, 10])
        first, second, third = result["items"]
        self.assertEqual(first["amount"], "1203.17")
        self.assertEqual(first["channel"], "wechat")
        self.assertEqual(first["note"], "示例\n文本")
        self.assertEqual(first["refs"], [{"namespace": "wechat", "ref": "0007"},
                                         {"namespace": "wechat_order", "ref": "0007"}])
        self.assertNotIn("account_id", first)
        self.assertEqual(normalize(first, tz=ZONE)["precision"], 3)
        self.assertEqual(normalize(second, tz=ZONE)["precision"], -2)
        self.assertTrue(third["source_cancelled"])
        with self.assertRaises(ValueError):
            match(normalize(third, tz=ZONE), [])

    def test_alipay_refund_number_is_not_the_original_order(self):
        text = ("支付宝交易记录\n退款：2笔，6.34元\n"
                "交易号,交易创建时间,交易对方,商品名称,金额（元）,收/支,交易状态,退款单号,商家订单号\n"
                "0001,2032-11-01 12:00:00,店甲,测试,3.17,收入,退款成功,0002,009\n"
                "0001,2032-11-01 12:00:00,店甲,测试,3.17,收入,退款成功,0003,009\n")
        result = self.parse(text, encoding="gb18030")
        first, second = result["items"]
        self.assertEqual(first["kind"], "refund")
        self.assertEqual(first["refs"], [{"namespace": "alipay", "ref": "0002"}])
        self.assertEqual(result["controls"]["refund_cents"], 634)
        self.assertEqual(match(normalize(second, tz=ZONE), [dict(normalize(first, tz=ZONE), id="A")])["status"],
                         "new")

    def test_bank_statement_controls_follow_original_cash_direction(self):
        text = ("共3笔\n支出：2笔，4.17元\n收入：1笔，2.00元\n" +
                BANK.rstrip() + ",account_id,to_account_id\n" +
                "2032-11-01,信用卡还款,3.17,,10.00,0001,H,K\n"
                "2032-11-01,同名转入,,2,12,0002,K,H\n"
                "2032-11-02,信用卡还款手续费,1,,11,0003,H,\n")
        result = self.parse(text, issuer="I", account_id="H")
        a, b, fee = result["items"]
        self.assertEqual([x["source_type"] for x in (a, b, fee)], ["expense", "income", "expense"])
        self.assertEqual([x["kind"] for x in (a, b, fee)], ["transfer", "transfer", "expense"])
        self.assertEqual(a["excluded_from_totals"], 1)
        self.assertEqual(a["refs"], [{"namespace": "bank/I", "ref": "0001"}])
        self.assertEqual(result["controls"]["expense_cents"], 417)
        self.assertIsNone(result["controls"]["transfer_cents"])
        self.reject("route_mismatch", text, issuer="I", account_id="K", line=5)

    def test_credit_repayment_card_is_destination_no_guessed_source(self):
        text = CREDIT + "2032-11-01,信用卡还款,5,还款,0001\n"
        one, = self.parse(text, issuer="C", account_id="K")["items"]
        self.assertEqual((one["kind"], one["to_account_id"]), ("transfer", "K"))
        self.assertNotIn("account_id", one)
        self.assertEqual(one["refs"], [{"namespace": "credit/C", "ref": "0001"}])
        self.reject("invalid_reference", text, line=2)

    def test_ambiguous_or_contradictory_exact_funding_names(self):
        text = WECHAT + "2032-11-01,店甲,测试,支出,3.17,示例卡,交易成功,0001,\n"
        cards = [{"name": "示例卡", "id": "K", "type": "credit"}]
        self.assertEqual(self.parse(text, accounts=cards)["items"][0]["account_id"], "K")
        self.reject("route_mismatch", text, accounts=cards, account_id="H")
        self.reject("invalid_reference", text, accounts=cards + [dict(cards[0], id="H")])

    def test_bank_posting_time_and_platform_timestamp_either_order(self):
        bank = "入账时间,交易说明,入账金额,交易性质,交易号\n2032-11-02 05:00:00,店甲,3.17,消费,0001\n"
        wx = WECHAT + "2032-10-31T16:01:03.125000Z,店甲,测试,支出,3.17,银行卡,支付成功,0002,\n"
        a = normalize(self.parse(bank, issuer="I", account_id="H")["items"][0], tz=ZONE)
        b = normalize(self.parse(wx)["items"][0], tz=ZONE)
        self.assertIsNone(a["at_us"])
        for first, second in ((a, b), (b, a)):
            target = dict(first, id="T")
            self.assertEqual(match(second, [target])["reason"], "likely_duplicate")
            self.assertEqual(match(dict(second, link_to="T"), [target])["status"], "link")
            saved = {**target, **link_patch(second, target)}
            self.assertEqual((saved["channel"], saved["day"], saved["precision"]), ("wechat", DAY, 6))
            self.assertEqual(saved["account_id"], "H")
            for again in (a, b):
                self.assertEqual(match(again, [saved])["status"], "existing")

    def test_normalized_tsv_row_fallback_not_a_distinct_order(self):
        text = ("occurred_at\ttype\tamount\tmerchant\tsource_transaction_id\n"
                "2032-10-31T16:01\texpense\t3.17\t店甲\t--\n"
                "2032-10-31T16:01\texpense\t3.17\t店甲\t/\n")
        result = self.parse(text, source_tz="UTC")
        self.assertEqual(len(result["controls"]), 5)
        self.assertTrue(all(value is None for value in result["controls"].values()))
        a, b = [normalize(i, tz=ZONE) for i in result["items"]]
        self.assertEqual((a["day"], a["precision"]), (DAY, -1))
        self.assertEqual(a["refs"], [{"namespace": "row/" + result["file_hash"], "ref": "2"}])
        self.assertEqual(match(a, [dict(a, id="A")])["status"], "existing")
        self.assertEqual(match(b, [dict(a, id="A")])["reason"], "likely_duplicate")
        other = self.parse(text + "\n", source_tz="UTC")
        self.assertNotEqual(result["file_hash"], other["file_hash"])
        self.assertEqual(match(normalize(other["items"][0], tz=ZONE), [dict(a, id="A")])["reason"],
                         "likely_duplicate")

    def test_statement_controls_mismatch_by_one_cent_or_one_row(self):
        body = NORMAL + "2032-11-01,expense,3.17,店甲\n"
        for prefix in ("共2笔\n", "支出：1笔，3.18元\n", "支出：2笔，3.17元\n", "收入：1笔，3.17元\n"):
            self.reject("control_mismatch", prefix + body, expected_count=1)
        self.reject("control_mismatch", body, expected_total="3.16")
        self.reject("control_mismatch", body, controls={"expense_cents": 316})
        self.reject("control_mismatch", body, expected_count=0)
        self.reject("invalid_request", body, expected_count=True)
        checked = self.parse(body, controls={"expense_cents": 317, "income_cents": 0})
        self.assertEqual(checked["controls"]["income_cents"], 0)

    def test_direction_subtotals_are_not_the_statement_count(self):
        text = ("共2笔记录\n收入共 1 笔，合计：3.17 元\n支出共 1 笔，合计：1.01 元\n" + NORMAL +
                "2032-11-01,income,3.17,店甲\n2032-11-01,expense,1.01,店乙\n")
        controls = self.parse(text)["controls"]
        self.assertEqual((controls["count"], controls["income_cents"], controls["expense_cents"]),
                         (2, 317, 101))
        self.reject("control_mismatch", text.replace("1.01 元", "1.02 元"))
        inline = ("共2笔 支出：1笔，1.01元 收入：1笔 3.17元\n" + NORMAL +
                  "2032-11-01,income,3.17,店甲\n2032-11-01,expense,1.01,店乙\n")
        self.assertEqual(self.parse(inline)["controls"], controls)
        self.reject("control_mismatch", inline.replace("1.01元", "1.02元"))

    def test_platform_collection_in_card_method_requires_pairing(self):
        text = CREDIT.rstrip() + ",支付方式\n2032-11-01,店甲,3.17,消费,007,微信代扣\n"
        entry = self.parse(text, issuer="I")["items"][0]
        self.assertEqual(match(normalize(entry, tz=ZONE), [])["reason"], "likely_duplicate")

    def test_normalized_flags_and_time_zones_are_not_ignored(self):
        text = ("occurred_at,type,amount,date_only,source_tz\n"
                "2032-10-31T16:01:03,expense,3.17,false,UTC\n")
        entry = self.parse(text)["items"][0]
        self.assertEqual(normalize(entry, tz=ZONE)["day"], "2032-11-01")
        self.reject("invalid_time", text.replace("false", "true"), line=2)
        self.reject("invalid_time", text, source_tz="Asia/Shanghai", line=2)

    def test_pending_status_or_unconfirmed_image_requires_review(self):
        for status in ("退款成功", "已退款", "未知", "处理中"):
            self.reject("confirmation_required", WECHAT +
                        f"2032-11-01,店甲,测试,支出,3.17,零钱,{status},0001,\n", line=2)
        text = NORMAL.strip() + ",source\n2032-11-01,expense,3.17,店甲,image\n"
        self.reject("confirmation_required", text)
        self.assertEqual(len(self.parse(text, confirmed_image=True)["items"]), 1)

    def test_bad_rows_are_rejected_with_line_without_raw_text(self):
        for values in ("3.17,3.17", ",", "0,0", "-1,", "1.234,"):
            self.reject("invalid_amount", BANK + f"2032-11-01,示例文本,{values},0,0001\n",
                        issuer="I", line=2)
        for value in ('"1,23"', '"3,1,7"', "NaN", "1.001", "0", "1e2"):
            self.reject("invalid_amount", NORMAL + f"2032-11-01,expense,{value},示例文本\n", line=2)
        for value in ("2032-02-30", "2032-11-01 12:34:56.1234567", "昨天"):
            self.reject("invalid_time", NORMAL + f"{value},expense,3.17,示例文本\n", line=2)
        for text in ("unknown\n", NORMAL, NORMAL + "2032-11-01,expense,3,示例文本,extra\n",
                     NORMAL + '2032-11-01,expense,3,"示例文本\n', "type,amount,occurred_at,amount\n"):
            self.reject("invalid_request", text)
        self.reject("invalid_request", NORMAL + "2032-11-01,expense,1,示例文本\n", provider="unknown")


if __name__ == "__main__":
    unittest.main()
