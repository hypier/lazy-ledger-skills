"""CLI and loopback regression cases, including retained offline v2 projections.

Historical names identify the behavior being protected. Only the SQLite interface
persists records. JSON fixtures are synthetic inputs for read-only diagnostics.
"""
from contextlib import closing
import datetime
import json
import sqlite3
from http.client import HTTPConnection
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sqlite_entry_case import LedgerCase, ScratchCase, account, purchase
from test_round3_api import Fixture
import ledger_server
from ledger_core import db, query, write
from ledger_core.domain.model import empty_ledger
from ledger_core.services import analysis, business, habits, inspections, presentation, reports
from ledger_core.storage import repository


class QueryReportTest(LedgerCase):
    def test_query_json_cannot_publish_active_content(self):
        merchant = "<script>synthetic()</script>"
        self.record(purchase(merchant=merchant))
        args = ("query", "--view", "transactions", "--report")
        directory = self.root / "reports"
        for name in ("demo.html", "demo.JSON.html", "demo.svg", "demo.csv", "demo.md",
                     "demo", "demo.json ", ".json", "../demo.json", "other:demo.json"):
            with self.subTest(name=name):
                failed = self.cli(*args, name, code=2)
                self.assertEqual(failed["conflicts"][0]["code"], "unsafe_path")
                self.assertFalse(directory.exists())
        result = self.cli(*args, "明细.json")
        self.assertEqual(json.loads((directory / "明细.json").read_bytes()), result)
        self.assertEqual(result["data"]["rows"][0]["merchant"], merchant)
        self.assertEqual(self.query()["rows"][0]["merchant"], merchant)


class CustodyGuardTest(LedgerCase):
    """Account configuration and undo must leave the original settlement route usable."""
    def setUp(self):
        super().setUp()
        self.save("account", account("W", role="work"), account(), account("K"))
        self.save("settings", dict(members={"M": "甲"}))
        self.earned = dict(part="E", kind="earned", cents=3000000)
        self.held = dict(part="C", kind="custody", cents=2000000)

    def receive(self, direct=False):
        route = dict(kind="income", account_id="H") if direct else dict(
            kind="transfer", account_id="W", to_account_id="H")
        row, = self.record(purchase("50000", work_source="org", excluded_from_totals=True,
                                    allocations=[self.earned, self.held], **route))
        return row["id"]

    def move(self, parent, kind="pay"):
        payment = kind == "pay"
        part = dict(part="P", kind=kind, cents=800000 if payment else 1200000,
                    parent_tx=parent, parent_part="C")
        return self.save("record", purchase("8000" if payment else "12000", account_id="H",
                                            occurred_at="2032-11-02" if payment else "2032-11-03",
                                            work_source="org", excluded_from_totals=True, allocations=[part]))

    def blocked(self, req, code="dependency_exists", blocker=None):
        before = self.snapshot()
        for mode in (req, dict(req, mode="confirm", dry_run=False, confirm=True, result_hash="0" * 64)):
            failure = self.reject(mode, code)
            if blocker:
                self.assertIn(blocker, failure["blocking_op_ids"])
            self.assertEqual(self.snapshot(), before)

    def test_pending_custody_keeps_receiver_and_original_work_route_active(self):
        root = self.receive()
        self.move(root)
        self.assertEqual(self.query("work_funds")["totals"]["custody_open"], 1200000)
        for key, role in (("H", "work"), ("W", "household")):
            self.blocked(self.request("account", dict(id=key, archived=True)))
            self.blocked(self.request("account", dict(id=key, role=role)))
        self.save("account", dict(id="K", archived=True))
        close = self.save("record", purchase("12000", kind="transfer", account_id="H", to_account_id="W",
                          occurred_at="2032-11-03", work_source="org", excluded_from_totals=True,
                          allocations=[dict(part="R", kind="return", cents=1200000, parent_tx=root, parent_part="C")]))
        archive = self.save("account", dict(id="W", archived=True), dict(id="H", archived=True))
        self.blocked(self.request("undo", target_op_id=close["op_id"]))
        self.save("undo", target_op_id=archive["op_id"])
        self.save("undo", target_op_id=close["op_id"])
        self.assertEqual(self.query("work_funds")["totals"]["custody_open"], 1200000)

    def test_direct_return_refund_and_undo_of_reactivation(self):
        self.save("account", dict(id="H", archived=True))
        activation = self.save("account", dict(id="H", archived=False))
        root = self.receive(direct=True)
        self.blocked(self.request("undo", target_op_id=activation["op_id"]))
        self.save("account", dict(id="W", archived=True))
        pay = self.move(root)["rows"][0]["id"]
        self.move(root, "return")
        self.assertEqual(self.query("work_funds")["totals"]["custody_open"], 0)
        refund, = self.record(purchase("100", kind="refund", account_id="H", original_id=pay,
                              occurred_at="2032-11-04", work_source="org", excluded_from_totals=True,
                              allocations=[dict(part="RF", kind="pay_refund", cents=10000,
                                                parent_tx=pay, parent_part="P")]))
        self.assertEqual(refund["original_id"], pay)
        self.assertEqual(self.query("work_funds")["totals"]["custody_open"], 10000)
        self.blocked(self.request("account", dict(id="H", archived=True)))

    def test_settled_receipt_blocks_even_earned_only_split_undo_but_not_link_undo(self):
        root = self.receive()
        split = self.save("split", dict(tx_id=root, allocations=[dict(self.earned, member_id="M"), self.held]))
        link = self.save("link", dict(tx_id=root, refs=[dict(namespace="bank/I", ref="proof")]))
        pay = self.move(root)
        self.blocked(self.request("split", dict(tx_id=root, allocations=[self.earned, self.held])),
                     "settlement_exists", pay["op_id"])
        self.blocked(self.request("undo", target_op_id=split["op_id"]), "settlement_exists", pay["op_id"])
        self.save("undo", target_op_id=link["op_id"])
        self.assertEqual(self.query("summary")["members"]["M"]["income"], 3000000)
        self.save("undo", target_op_id=pay["op_id"])
        self.save("undo", target_op_id=split["op_id"])
        self.assertEqual(self.query("summary")["members"]["unassigned"]["income"], 3000000)


class LedgerToolTest(LedgerCase):
    def offline(self, *texts):
        path = self.root / "offline.json"
        path.write_text(json.dumps(empty_ledger()))
        ledger = repository.load(path)
        for i, text in enumerate(texts):
            ledger["transactions"].append(dict(business.parse_proposals(ledger, text), id=f"old-{i}"))
        return ledger

    def test_parse_text_outputs_proposal_without_writing_ledger(self):
        before = self.snapshot()
        book = empty_ledger()
        proposal = business.parse_proposals(book, "2026-07-07 星巴克 38")
        self.assertEqual(proposal["amount"], 38.0)
        self.assertEqual(proposal["type"], "expense")
        self.assertEqual(proposal["category"], "咖啡茶饮")
        self.assertEqual(proposal["merchant"], "星巴克")
        self.assertEqual(proposal["occurred_at"][:10], "2026-07-07")
        self.assertEqual(book["transactions"], [])
        self.assertEqual(self.snapshot(), before)

    def test_parse_keeps_known_coffee_merchant_when_keyword_also_sets_category(self):
        proposal = business.parse_proposals(empty_ledger(), '2026-07-07 瑞幸咖啡 19.9')
        self.assertEqual(proposal["category"], "咖啡茶饮")
        self.assertEqual(proposal["merchant"], "瑞幸")

    def test_parse_paid_amount_beats_original_price(self):
        proposal = business.parse_proposals(empty_ledger(), '2026-07-07 星巴克 原价45 实付38')
        self.assertEqual(proposal["amount"], 38.0)

    def test_parse_prefers_labeled_total_over_quantity(self):
        proposal = business.parse_proposals(empty_ledger(), '合计花了38元，买了2杯咖啡')
        self.assertEqual(proposal["amount"], 38.0)

    def test_parse_supports_common_chinese_number_amount(self):
        proposal = business.parse_proposals(empty_ledger(), '午饭花了三十五块')
        self.assertEqual(proposal["amount"], 35.0)

    def test_parse_infers_wechat_method(self):
        proposal = business.parse_proposals(empty_ledger(), '2026-07-07 微信 星巴克 38')
        self.assertEqual(proposal["method"], "wechat")
        self.assertEqual(proposal["merchant"], "星巴克")

    def test_parse_splits_multiple_items(self):
        payload = business.parse_proposals(empty_ledger(), '2026-07-07 午饭 26\n2026-07-07 晚饭 38')
        self.assertEqual(payload["count"], 2)
        amounts = [item["amount"] for item in payload["proposals"]]
        self.assertEqual(amounts, [26.0, 38.0])

    def test_parse_splits_two_amounts_on_one_line(self):
        payload = business.parse_proposals(empty_ledger(), '午饭26 晚饭38')
        self.assertEqual(payload["count"], 2)
        self.assertEqual([item["amount"] for item in payload["proposals"]], [26.0, 38.0])
        self.assertEqual(payload["proposals"][0]["category"], "外食")

    def test_parse_stacked_payment_paste(self):
        paste = "\n".join(
            [
                "星巴克",
                "支出",
                "¥38.00",
                "2026-07-07 12:03",
                "瑞幸咖啡",
                "支出",
                "¥19.90",
                "2026-07-08 09:10",
            ]
        )
        payload = business.parse_proposals(empty_ledger(), paste)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["proposals"][0]["merchant"], "星巴克")
        self.assertEqual(payload["proposals"][0]["amount"], 38.0)
        self.assertEqual(payload["proposals"][1]["merchant"], "瑞幸")

    def test_parse_month_day_token(self):
        proposal = business.parse_proposals(empty_ledger(), '7月7日 星巴克 38')
        self.assertEqual(proposal["occurred_at"][5:10], "07-07")
        self.assertEqual(proposal["amount"], 38.0)

    def test_parse_transfer_sets_source_and_destination(self):
        proposal = business.parse_proposals(empty_ledger(), '从微信转到支付宝 500')
        self.assertEqual(proposal["type"], "transfer")
        self.assertEqual(proposal["account"], "微信零钱")
        self.assertEqual(proposal["to_account"], "支付宝")
        self.assertEqual(proposal["amount"], 500.0)

    def test_parse_person_transfer_remains_an_expense(self):
        proposal = business.parse_proposals(empty_ledger(), '转账给示例甲 500')
        self.assertEqual(proposal["type"], "expense")
        self.assertEqual(proposal["category"], "人情往来")
        self.assertNotIn("to_account", proposal)

    def test_parse_credit_card_repayment_is_an_account_transfer(self):
        proposal = business.parse_proposals(empty_ledger(), '银行卡还信用卡 500')
        self.assertEqual(proposal["type"], "transfer")
        self.assertEqual(proposal["account"], "银行卡")
        self.assertEqual(proposal["to_account"], "信用卡")

    def test_add_text_refuses_likely_duplicate_unless_allowed(self):
        item = purchase("38", merchant="星巴克")
        first, = self.record(item)
        conflict = self.reject(self.request("record", item), "likely_duplicate")
        self.assertEqual(conflict["candidates"], [first["id"]])
        self.assertEqual(self.query()["total"], 1)
        second, = self.record(dict(item, distinct_from=[first["id"]]))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.query()["total"], 2)

    def test_add_text_to_new_ledger_defaults_currency_to_cny(self):
        proposal = business.parse_proposals(empty_ledger(), "昨天星巴克 38")
        self.assertEqual(proposal["currency"], "CNY")
        self.record(purchase("38", merchant=proposal["merchant"], currency=proposal["currency"]))
        self.assertEqual(self.sql("SELECT currency FROM meta"), [{"currency": "CNY"}])
        self.reject(self.request("record", purchase("38", currency="USD")), "invalid_amount")
        self.assertEqual(self.query()["total"], 1)

    def test_recent_lists_latest_transactions(self):
        self.record(purchase("34", merchant="新商户", occurred_at="2026-07-08"),
                    purchase("12", merchant="旧商户", occurred_at="2026-07-01"))
        page = self.query("transactions", "--limit", "1")
        self.assertEqual(page["total"], 2)
        self.assertEqual([r["merchant"] for r in page["rows"]], ["新商户"])

    def test_import_tsv_adds_multiple_transactions(self):
        source = ("occurred_at\ttype\tamount\tcategory\tmerchant\tnote\tsource\tconfidence\n"
                  "2026-07-01T10:00:00+08:00\texpense\t12.5\t餐饮\t早餐店\t豆浆油条\timport\t0.9\n"
                  "2026-07-01T12:00:00+08:00\tincome\t88\t红包\t朋友\t午饭红包\timport\t1.0\n")
        result = self.save("import", **self.parse(source.encode()))
        self.assertEqual([r["status"] for r in result["dispositions"]], ["new", "new"])
        rows = self.query()["rows"]
        self.assertEqual([(r["kind"], r["cents"]) for r in rows], [("income", 8800), ("expense", 1250)])
        self.assertEqual({tx["source"] for tx in rows}, {"import"})
        self.assertEqual(self.sql("SELECT currency FROM meta"), [{"currency": "CNY"}])

    def test_doctor_reports_likely_duplicates(self):
        book = self.offline("2026-07-07 星巴克 38", "2026-07-07 星巴克 38")
        book["transactions"][1]["occurred_at"] = "2026-07-07T18:00:00+08:00"
        report = inspections.doctor_report(book)
        self.assertFalse(report["ok"])
        self.assertIn("likely_duplicate", {issue["code"] for issue in report["issues"]})

    def test_doctor_uses_wechat_transaction_id_and_type_for_duplicates(self):
        ledger = empty_ledger()
        base = dict(amount=38, currency="CNY", category="其他", merchant="同一商户",
                    occurred_at="2026-07-07T12:00:00+08:00", source="import",
                    created_at="2026-07-08T12:00:00+08:00", updated_at="2026-07-08T12:00:00+08:00")
        ledger["transactions"] = [
            dict(base, id="tx_expense", type="expense", wechat_transaction_id="wx_1"),
            dict(base, id="tx_refund", type="refund", wechat_transaction_id="wx_2")]
        self.assertTrue(inspections.doctor_report(ledger)["ok"])
        ledger["transactions"][1]["wechat_transaction_id"] = "wx_1"
        report = inspections.doctor_report(ledger)
        self.assertIn("likely_duplicate", {issue["code"] for issue in report["issues"]})

    def test_prefer_overrides_builtin_category(self):
        book = empty_ledger()
        book["preferences"]["merchant_categories"]["星巴克"] = "餐饮"
        self.assertEqual(business.parse_proposals(book, "2026-07-07 星巴克 38")["category"], "餐饮")
        self.save("rule", dict(match_key="星巴克", confirm=True, category="餐饮"))
        row, = self.record(purchase("38", merchant="星巴克"))
        self.assertEqual(row["category"], "餐饮")

    def test_add_text_returns_month_snapshot(self):
        row, = self.record(purchase("38", merchant="星巴克", occurred_at="2026-07-07"))
        month = self.query("summary", "--start", "2026-07-01", "--end", "2026-08-01")
        self.assertEqual(month["count"], 1)
        self.assertEqual(row["merchant"], "星巴克")
        self.assertEqual(month["totals"]["expense"], 3800)

    def test_update_category_is_remembered_for_later_parse(self):
        row, = self.record(purchase("38", merchant="星巴克", category="咖啡茶饮"))
        self.save("edit", dict(tx_id=row["id"], category="餐饮"))
        later = purchase("19", merchant="星巴克", occurred_at="2032-11-02")
        # A correction alone is not permission to classify future purchases.
        self.assertIsNone(self.write(self.request("record", later))["rows"][0]["category"])
        self.reject(self.request("rule", dict(match_key="星巴克", category="餐饮")), "confirmation_required")
        self.save("rule", dict(match_key="星巴克", category="餐饮", confirm=True))
        self.assertEqual(self.record(later)[0]["category"], "餐饮")

    def test_show_markdown_includes_category_and_comparison(self):
        book = self.offline("2026-06-07 午饭 20", "2026-07-07 星巴克 38")
        summary = analysis.build_summary(book, SimpleNamespace(month="2026-07", compare=True))
        markdown = analysis.render_show(summary)
        self.assertIn("## 2026-07", markdown)
        self.assertIn("餐饮", markdown)
        self.assertIn("较2026-06", markdown)

    def test_export_csv_writes_header_and_row(self):
        # The fixed CLI exports structured JSON with named fields and Unicode data.
        self.record(purchase("38", merchant="星巴克"))
        response = self.cli("query", "--view", "transactions", "--report", "export.json")
        saved = json.loads((self.root / "reports/export.json").read_bytes())
        self.assertEqual(saved, response)
        row, = saved["data"]["rows"]
        self.assertEqual((row["merchant"], row["cents"]), ("星巴克", 3800))

    def test_render_contains_core_report_and_evidence(self):
        book = self.offline("2026-07-07 星巴克 38")
        report = reports.from_ledger(book, start="2026-07-01", end="2026-07-31")
        html = reports.render(report, "html")
        self.assertIn("账务报告", html)
        self.assertIn("支出 38.00", html)
        self.assertNotIn("<script", html)
        self.assertIn("星巴克", html)
        self.assertNotIn("__LEDGER_DATA__", html)

    def test_add_keeps_unknown_account_and_preserves_named_account(self):
        self.save("account", account("acc_cash", name="现金", type="cash"))
        unknown, cash = self.record(purchase("38", merchant="星巴克"), purchase("20", account_id="acc_cash"))
        self.assertIsNone(unknown["account_id"])
        self.assertEqual(cash["account_id"], "acc_cash")
        self.assertEqual(self.query("accounts")["rows"][0]["name"], "现金")
        self.assertEqual(self.query("accounts")["unknown_count"], 1)

    def test_account_balance_decreases_after_expense(self):
        self.save("account", account("acc_wechat", name="微信零钱"))
        self.record(purchase("38", account_id="acc_wechat", channel="wechat"))
        wechat, = self.query("accounts")["rows"]
        self.assertEqual((wechat["id"], wechat["balance"]), ("acc_wechat", -3800))

    def test_budget_progress_shows_remaining_in_show(self):
        self.save("budget", dict(month="2026-07", category="咖啡茶饮", cents=10000))
        self.record(purchase("38", category="咖啡茶饮", occurred_at="2026-07-07"))
        budget, = self.query("budget")["rows"]
        self.assertEqual((budget["category"], budget["spent"], budget["remaining"]), ("咖啡茶饮", 3800, 6200))
        book = self.offline("2026-07-07 星巴克 38")
        book["budgets"] = [dict(month="2026-07", category="咖啡茶饮", amount=100)]
        markdown = analysis.render_show(analysis.build_summary(book, SimpleNamespace(month="2026-07")))
        for label in ("### 预算", "咖啡茶饮", "剩余"):
            self.assertIn(label, markdown)

    def test_show_this_year_and_insights_include_recurring(self):
        book = self.offline(*(f"2026-{month}-10 腾讯视频 18" for month in ("05", "06", "07")))
        with patch.object(analysis, "local_today", return_value=datetime.datetime(2026, 8, 20)):
            payload = analysis.build_summary(book, SimpleNamespace(range="this-year"))
        self.assertIn("年至今", payload["period"]["label"])
        missing = next(item for item in payload["recurring"] if item["label"] == "腾讯视频")
        self.assertTrue(missing["missing_this_month"])
        markdown = analysis.render_show(payload)
        self.assertIn("### 观察", markdown)
        self.assertIn("### 周期账", markdown)

    def test_show_lists_pending_reimbursement(self):
        book = self.offline("2026-08-03 高铁 553")
        book["transactions"][0]["tags"] = ["报销"]
        payload = analysis.build_summary(book, SimpleNamespace(month="2026-08"))
        self.assertEqual(len(payload["pending_reimbursement"]), 1)
        self.assertIn("待报销", analysis.render_show(payload))

    def test_backup_copies_ledger(self):
        self.record(purchase("38", merchant="星巴克"))
        payload = self.cli("backup")
        dest = self.root / "backups" / payload["backup"]
        self.assertTrue(dest.is_file())
        self.assertEqual(json.loads(dest.read_bytes())["tables"]["transactions"][0]["merchant"], "星巴克")

    def test_bill_saves_letter_and_show_prints_body(self):
        book = self.offline("2026-08-03 午饭 16")
        pack = presentation.build_bill_pack(book, "2026-08")
        self.assertEqual(pack["month"], "2026-08")
        self.assertIsNone(pack["bill"])
        self.assertEqual(pack["facts"]["category_counts"], {"餐饮": 1})
        self.assertEqual(pack["facts"]["daily_expense"][2], {"day": 3, "amount": 16.0})
        self.assertEqual(pack["facts"]["weekly_expense"][0], {"label": "01-07", "amount": 16.0, "count": 1})
        book["bills"] = [dict(month="2026-08", title="八月午饭还是那些", body="这月午饭比较固定，没有乱花。")]
        shown = presentation.render_bill_pack(presentation.build_bill_pack(book, "2026-08"))
        self.assertIn("这月午饭比较固定", shown)
        self.assertIn("八月午饭还是那些", shown)
        self.assertNotIn("file", book["bills"][0])
        self.assertFalse(list(self.root.glob("*.html")))

    def test_bill_render_writes_static_report(self):
        book = self.offline("2026-08-03 午饭 16")
        html = reports.render(reports.from_ledger(book, start="2026-08-01", end="2026-08-31"), "html")
        self.assertIn("<main>", html)
        self.assertIn("2026-08", html)
        self.record(purchase("16", occurred_at="2026-08-03"))
        self.cli("query", "--view", "summary", "--start", "2026-08-01", "--end", "2026-09-01",
                 "--report", "lazy-ledger-bill-2026-08.json")
        target = self.root / "reports/lazy-ledger-bill-2026-08.json"
        self.assertEqual(json.loads(target.read_bytes())["data"]["totals"]["expense"], 1600)

    def test_render_includes_accounts_and_budgets(self):
        book = self.offline("2026-07-07 星巴克 38")
        book["budgets"] = [dict(amount=8000)]
        html = reports.render(reports.from_ledger(book, start="2026-07-01", end="2026-07-31"), "html")
        for label in ("账户余额", "预算", "8000.00", "38.00"):
            self.assertIn(label, html)

    def test_summary_json_includes_income_indicators(self):
        self.record(purchase("100", kind="income", merchant="公司"), purchase("50", kind="income", merchant="朋友"))
        summary = self.query("summary")
        self.assertEqual(summary["totals"]["income"], 15000)
        self.assertEqual(summary["counts"]["income"], 2)
        result = self.sql("SELECT merchant, sum(cents) AS total FROM transactions WHERE kind='income' GROUP BY merchant")
        self.assertEqual({r["merchant"]: r["total"] for r in result}, {"公司": 10000, "朋友": 5000})

    def test_report_escapes_source_markup_and_preserves_income(self):
        book = self.offline()
        book["transactions"] = [dict(id="income", amount=150, type="income", merchant="<script>alert(1)</script>",
                                     occurred_at="2026-07-01")]
        html = reports.render(reports.from_ledger(book, start="2026-07-01", end="2026-07-31"), "html")
        self.assertIn("收入 150.00", html)
        self.assertNotIn("<script", html)
        self.assertIn("width=device-width", html)
        self.assertIn("金额依据", html)

    def test_init_marks_json_as_document_store(self):
        book = self.offline()
        self.assertEqual((book["store"], book["store_version"]), ("lazy-ledger-docs", 1))
        self.assertTrue({"transactions", "accounts", "habits"} <= book.keys())
        snap = json.loads(self.snapshot())
        self.assertEqual(snap["format"], "lazy-ledger-sqlite-v1")
        self.assertEqual(snap["tables"]["meta"][0]["schema_version"], 1)
        self.assertEqual(set(snap["tables"]), {"meta", "accounts", "transactions", "allocations", "source_refs",
                                               "balance_observations", "budgets", "merchant_rules", "operations"})

    def test_repeated_price_is_observation_not_permission_to_fill_amount(self):
        book = self.offline("2026-07-07 午饭 16", "2026-07-08 午饭 16")
        habits.rebuild_learned_habits(book)
        profile = habits.build_usage_profile(book)
        self.assertIn("午饭", profile["summary"])
        self.assertFalse(any(item["phrase"] == "午饭" for item in profile["stable_amounts"]))
        with self.assertRaisesRegex(SystemExit, "Amount is required"):
            business.parse_proposals(book, "午饭")
        self.record(*(purchase("16", merchant="午饭", occurred_at="2026-07-" + day,
                               refs=[dict(namespace="wechat", ref=day)]) for day in ("07", "08")))
        request = self.request("record", dict(merchant="午饭", kind="expense", occurred_at="2026-07-09"))
        self.reject(request, "invalid_amount")
        self.assertEqual(self.query()["total"], 2)
        self.assertEqual(self.sql("SELECT match_key FROM merchant_rules"), [])

    def test_habit_memory_markdown_is_written_beside_ledger(self):
        book = self.offline("2026-07-07 午饭 16", "2026-07-08 午饭 16")
        habits.rebuild_learned_habits(book)
        memory = habits.habit_memory_path(self.root / "ledger.json")
        self.assertEqual(memory.name, "ledger-memory.md")
        text = habits.render_habit_memory(book)
        for label in ("kind: lazy-ledger-memory", "## 画像", "午饭", "稳定金额"):
            self.assertIn(label, text)
        # Historical text remains readable. A new purchase may not rewrite it.
        memory.write_text(text)
        self.record(purchase("16", merchant="午饭"))
        self.assertEqual(memory.read_text(), text)
        self.assertEqual(self.sql("SELECT match_key FROM merchant_rules"), [])

    def test_usage_profile_respects_configured_default_account(self):
        book = self.offline("2026-07-07 银行卡 午饭 10", "2026-07-08 银行卡 晚饭 20")
        book["preferences"]["default_account_id"] = "acc_wechat"
        defaults = habits.build_usage_profile(book)["defaults"]
        self.assertEqual(defaults["account_id"], "acc_wechat")
        self.assertEqual(defaults["account"], "微信零钱")
        self.assertEqual(defaults["method"], "wechat")
        self.save("account", account("acc_wechat", name="微信零钱", default=True), account())
        self.record(purchase("10", account_id="H"), purchase("20", account_id="H"))
        self.assertEqual(self.sql("SELECT default_account_id FROM meta"), [{"default_account_id": "acc_wechat"}])

    def test_long_company_merchant_is_not_an_amount_default(self):
        merchant = "示例市合成测试信息科技有限公司"
        book = self.offline(f"2026-07-07 {merchant} 3", f"2026-07-08 {merchant} 3")
        habits.rebuild_learned_habits(book)
        with self.assertRaisesRegex(SystemExit, "Amount is required"):
            business.parse_proposals(book, merchant)
        self.assertNotIn(merchant, [item["phrase"] for item in habits.habits_payload(book)["habits"]])
        self.reject(self.request("record", dict(merchant=merchant, occurred_at="2026-07-09", kind="expense")),
                    "invalid_amount")

    def test_habit_set_allows_recording_without_amount(self):
        item = dict(merchant="地铁", kind="expense", occurred_at="2026-07-09", date_only=True)
        self.reject(self.request("record", item), "invalid_amount")
        rule, = self.save("rule", dict(match_key="地铁", fixed_cents=400, category="交通", confirm=True))["rows"]
        self.assertEqual((rule["match_key"], rule["fixed_cents"]), ("地铁", 400))
        row, = self.record(item)
        self.assertEqual((row["cents"], row["category"]), (400, "交通"))

    def test_habit_does_not_fill_amount_when_prices_differ(self):
        book = self.offline("2026-07-07 午饭 16", "2026-07-08 午饭 20")
        habits.rebuild_learned_habits(book)
        lunch = next(item for item in habits.habits_payload(book)["habits"] if item["phrase"] == "午饭")
        self.assertIsNone(lunch.get("amount"))
        with self.assertRaisesRegex(SystemExit, "Amount is required"):
            business.parse_proposals(book, "午饭")
        self.record(purchase("16", merchant="午饭"), purchase("20", merchant="午饭"))
        self.reject(self.request("record", dict(merchant="午饭", kind="expense", occurred_at="2032-11-02")),
                    "invalid_amount")


class ReadOnlyConnectionTest(LedgerCase):
    def test_first_read_and_live_wal_use_a_read_only_database(self):
        original = self.db.read_bytes()
        with closing(db.connect(self.db, readonly=True)) as reader:
            self.assertEqual(original[18:20], b"\x02\x02")  # WAL read and write versions on disk
            self.assertEqual(reader.execute("PRAGMA query_only").fetchone()[0], 1)
            self.assertEqual(db.revision(reader), 0)
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                reader.execute("UPDATE meta SET book_id='denied'")
            with closing(db.connect(self.db)) as writer:
                self.assertEqual(writer.execute("PRAGMA synchronous").fetchone()[0], 2)
                self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                with db.transaction(reader, readonly=True):
                    self.assertEqual(db.revision(reader), 0)
                    self.record(purchase("17"))
                    self.assertEqual(db.revision(reader), 0)
                self.assertEqual(db.revision(reader), 1)
                self.assertEqual(self.db.read_bytes(), original)
                with closing(db.connect(self.db, readonly=True)) as fresh:
                    self.assertEqual(fresh.execute("SELECT cents FROM transactions").fetchone()[0], 1700)
                    # Even if a caller changes the per-connection flag, mode=ro still protects the file.
                    fresh.execute("PRAGMA query_only=OFF")
                    with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                        fresh.execute("DELETE FROM transactions")
        self.assertEqual(self.query()["total"], 1)

    def test_writer_contention_keeps_the_authorized_read_session_usable(self):
        confirmed = self.confirmed(self.request("record", purchase()))
        with closing(db.connect(self.db, readonly=True)) as reader, closing(db.connect(self.db)) as owner:
            with db.transaction(owner), closing(db.connect(self.db)) as waiting:
                waiting.execute("PRAGMA busy_timeout=1")
                result = write.write(confirmed, False, conn=waiting)
                self.assertFalse(result["saved"])
                self.assertEqual(result["conflicts"], [{"code": "busy"}])
                self.assertEqual(query.read_sql(reader, "SELECT count(*) AS n FROM transactions"), [{"n": 0}])
                for sql in ("SELECT random()", "SELECT * FROM sqlite_schema", "SELECT 1; SELECT 2"):
                    with self.assertRaisesRegex(ValueError, "read_only"):
                        query.read_sql(reader, sql)
            self.commit(confirmed)
            self.assertEqual(query.read_sql(reader, "SELECT cents FROM transactions"), [{"cents": 317}])
            self.assertEqual(reader.execute("PRAGMA query_only").fetchone()[0], 1)
            self.assertEqual(reader.total_changes, 0)


class DocumentStoreTest(ScratchCase):
    def test_insert_update_remove_persist(self):
        # An old JSON book is a read-only input. Every CRUD check reopens the new
        # SQLite file in another process to detect non-persisted in-memory updates.
        path = self.root / "legacy.json"
        source = empty_ledger()
        path.write_text(json.dumps(source))
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "read_only"):
            repository.save(path, repository.load(path))
        self.initialize()
        row, = self.record(purchase("12"))
        self.assertEqual(self.query()["rows"][0]["cents"], 1200)
        self.save("edit", dict(tx_id=row["id"], amount="15"))
        changed, = self.query()["rows"]
        self.assertEqual((changed["id"], changed["cents"]), (row["id"], 1500))
        deletion = self.save("delete", tx_id=row["id"])
        self.assertEqual(self.query()["rows"], [])
        self.reject(self.request("edit", dict(tx_id=row["id"], amount="20")), "tx_not_found")
        self.save("undo", target_op_id=deletion["op_id"])
        self.assertEqual(self.query()["rows"], [changed])
        self.assertEqual(path.read_bytes(), original)


class ServerArgsTest(LedgerCase):
    def test_add_and_update_args_include_cli_flags(self):
        for action in ("record", "edit"):
            item = purchase("38") if action == "record" else dict(tx_id=identity, category="餐饮")
            req = self.request(action, item)
            for flag in ("--remember", "--related-transaction-id", "--relation", "--exclude-from-totals"):
                with self.subTest(action=action, flag=flag):
                    invalid = self.cli("write", "--stdin", flag, stdin=req, code=2)
                    self.assertEqual(invalid["conflicts"][0]["code"], "invalid_request")
            row, = self.commit(self.confirmed(req))["rows"]
            if action == "record":
                identity = row["id"]
            self.assertEqual(row["id"], identity)
            self.assertIsNone(row["original_id"])
            self.assertEqual(row["excluded_from_totals"], 0)
            self.assertIsNone(row["allocations"][0]["parent_tx"])
            self.assertEqual(self.sql("SELECT match_key FROM merchant_rules"), [])
        self.assertEqual(self.query()["rows"][0]["category"], "餐饮")


class LiveServerTest(Fixture):
    def test_serve_rejects_non_localhost(self):
        for host in ("0.0.0.0", "::", "192.0.2.1"):
            with self.subTest(host=host), self.assertRaises(ValueError) as failure:
                ledger_server.run_server(self.db, host=host, port=0, block=False)
            self.assertEqual(failure.exception.args, ("unsafe_path", {}))

    def test_live_server_can_add_patch_and_delete(self):
        session = self.http("GET", "session")
        self.assertEqual((session["book_id"], session["revision"]), ("demo", 0))
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            page = response.read()
            self.assertEqual(response.status, 200)
            self.assertIn("script-src 'self';", response.headers["Content-Security-Policy"])
            self.assertIn(b"ledger-workbench", page)
            self.assertNotIn(b"<script>", page)
        finally:
            conn.close()
        categories = {"下午茶": {"icon": "coffee"}, "旅行": {"icon": "car"}}
        self.http_save(self.request("settings", dict(categories=categories)))
        self.assertEqual(json.loads(self.http("GET", "session")["settings"])["categories"], categories)
        _, receipt = self.http_save(self.request("record", purchase("38", category="下午茶")))
        row, = receipt["rows"]
        self.assertEqual(self.http("GET", "query?view=transactions")["data"]["total"], 1)
        self.http_save(self.request("edit", dict(tx_id=row["id"], amount="40")))
        updated, = self.http("GET", "query?view=transactions")["data"]["rows"]
        self.assertEqual((updated["id"], updated["cents"], updated["category"]), (row["id"], 4000, "下午茶"))
        self.http_save(self.request("delete", tx_id=row["id"]))
        self.assertEqual(self.http("GET", "query?view=transactions")["data"]["rows"], [])
        bank = account(name="示例储蓄卡", opening_cents=120000)
        self.http_save(self.request("account", bank))
        stored, = self.http("GET", "query?view=accounts")["data"]["rows"]
        self.assertEqual((stored["name"], stored["balance"]), ("示例储蓄卡", 120000))
        self.http_save(self.request("account", dict(id="H", opening_cents=150000, default=True)))
        self.assertEqual(self.http("GET", "query?view=accounts")["data"]["rows"][0]["balance"], 150000)
        self.assertEqual(self.http("GET", "session")["default_account_id"], "H")
        self.http_save(self.request("record", purchase("16", occurred_at="2026-08-03", note="合成月度说明")))
        month = self.http("GET", "query?view=summary&start=2026-08-01&end=2026-09-01")
        self.assertEqual(month["data"]["totals"]["expense"], 1600)
        self.cli("query", "--view", "transactions", "--report", "month.json")
        report = json.loads((self.root / "reports/month.json").read_bytes())
        self.assertEqual(report["data"]["rows"][0]["note"], "合成月度说明")
        self.assertEqual(report["revision"], month["revision"])


if __name__ == "__main__":
    unittest.main()
