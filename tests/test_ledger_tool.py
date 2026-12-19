import json
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from sqlite_entry_case import LedgerCase, account, purchase


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "ledger_tool.py"


def run_tool(*args, check=True):
    result = subprocess.run(
        [sys.executable, str(TOOL), *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"command failed: {result.args}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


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


class LedgerToolTest(unittest.TestCase):
    def test_parse_text_outputs_proposal_without_writing_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"

            result = run_tool(
                "parse",
                "--ledger",
                str(ledger),
                "--text",
                "2026-07-07 星巴克 38",
            )

            proposal = json.loads(result.stdout)
            self.assertEqual(proposal["amount"], 38.0)
            self.assertEqual(proposal["type"], "expense")
            self.assertEqual(proposal["category"], "咖啡茶饮")
            self.assertEqual(proposal["merchant"], "星巴克")
            self.assertEqual(proposal["occurred_at"][:10], "2026-07-07")
            self.assertFalse(ledger.exists())

    def test_parse_keeps_known_coffee_merchant_when_keyword_also_sets_category(self):
        result = run_tool("parse", "--text", "2026-07-07 瑞幸咖啡 19.9")

        proposal = json.loads(result.stdout)
        self.assertEqual(proposal["category"], "咖啡茶饮")
        self.assertEqual(proposal["merchant"], "瑞幸")

    def test_add_text_refuses_likely_duplicate_unless_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"

            run_tool("init", "--ledger", str(ledger))
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38")

            duplicate = run_tool(
                "add",
                "--ledger",
                str(ledger),
                "--text",
                "2026-07-07 星巴克 38",
                check=False,
            )
            self.assertNotEqual(duplicate.returncode, 0)
            self.assertIn("likely_duplicate", duplicate.stderr)
            self.assertEqual(len(json.loads(ledger.read_text())["transactions"]), 1)

            run_tool(
                "add",
                "--ledger",
                str(ledger),
                "--text",
                "2026-07-07 星巴克 38",
                "--allow-duplicate",
            )
            self.assertEqual(len(json.loads(ledger.read_text())["transactions"]), 2)

    def test_add_text_to_new_ledger_defaults_currency_to_cny(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"

            run_tool("add", "--ledger", str(ledger), "--text", "昨天星巴克 38")

            data = json.loads(ledger.read_text())
            self.assertEqual(data["currency"], "CNY")
            self.assertEqual(data["transactions"][0]["currency"], "CNY")

    def test_recent_lists_latest_transactions(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"

            run_tool("init", "--ledger", str(ledger))
            run_tool("add", "--ledger", str(ledger), "--amount", "12", "--merchant", "旧商户", "--date", "2026-07-01")
            run_tool("add", "--ledger", str(ledger), "--amount", "34", "--merchant", "新商户", "--date", "2026-07-08")

            result = run_tool("recent", "--ledger", str(ledger), "--limit", "1")

            self.assertIn("新商户", result.stdout)
            self.assertNotIn("旧商户", result.stdout)

    def test_import_tsv_adds_multiple_transactions(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            source = Path(tmp) / "rows.tsv"
            source.write_text(
                "\n".join(
                    [
                        "occurred_at\ttype\tamount\tcategory\tmerchant\tnote\tsource\tconfidence",
                        "2026-07-01T10:00:00+08:00\texpense\t12.5\t餐饮\t早餐店\t豆浆油条\timport\t0.9",
                        "2026-07-01T12:00:00+08:00\tincome\t88\t红包\t朋友\t午饭红包\timport\t1.0",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            result = run_tool("import-tsv", "--ledger", str(ledger), "--input", str(source))

            report = json.loads(result.stdout)
            self.assertEqual(report["added"], 2)
            data = json.loads(ledger.read_text())
            self.assertEqual(len(data["transactions"]), 2)
            self.assertEqual(data["currency"], "CNY")
            self.assertEqual({tx["source"] for tx in data["transactions"]}, {"import"})

    def test_doctor_reports_likely_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            ledger.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "currency": "CNY",
                        "created_at": "2026-07-08T12:00:00+08:00",
                        "updated_at": "2026-07-08T12:00:00+08:00",
                        "transactions": [
                            {
                                "id": "tx_1",
                                "type": "expense",
                                "amount": 38,
                                "currency": "CNY",
                                "category": "咖啡",
                                "merchant": "星巴克",
                                "occurred_at": "2026-07-07T12:00:00+08:00",
                                "source": "text",
                                "created_at": "2026-07-08T12:00:00+08:00",
                                "updated_at": "2026-07-08T12:00:00+08:00",
                            },
                            {
                                "id": "tx_2",
                                "type": "expense",
                                "amount": 38,
                                "currency": "CNY",
                                "category": "咖啡",
                                "merchant": "星巴克",
                                "occurred_at": "2026-07-07T18:00:00+08:00",
                                "source": "text",
                                "created_at": "2026-07-08T12:00:00+08:00",
                                "updated_at": "2026-07-08T12:00:00+08:00",
                            },
                        ],
                        "categories": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = run_tool("doctor", "--ledger", str(ledger), "--json")

            report = json.loads(result.stdout)
            self.assertFalse(report["ok"])
            self.assertIn("likely_duplicate", {issue["code"] for issue in report["issues"]})

    def test_doctor_uses_wechat_transaction_id_and_type_for_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("init", "--ledger", str(ledger))
            data = json.loads(ledger.read_text())
            base = {
                "amount": 38,
                "currency": "CNY",
                "category": "其他",
                "merchant": "同一商户",
                "occurred_at": "2026-07-07T12:00:00+08:00",
                "source": "import",
                "created_at": "2026-07-08T12:00:00+08:00",
                "updated_at": "2026-07-08T12:00:00+08:00",
            }
            data["transactions"] = [
                {**base, "id": "tx_expense", "type": "expense", "wechat_transaction_id": "wx_1"},
                {**base, "id": "tx_refund", "type": "refund", "wechat_transaction_id": "wx_2"},
            ]
            ledger.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

            report = json.loads(run_tool("doctor", "--ledger", str(ledger), "--json").stdout)

            self.assertTrue(report["ok"])

            data["transactions"][1]["wechat_transaction_id"] = "wx_1"
            ledger.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            report = json.loads(run_tool("doctor", "--ledger", str(ledger), "--json").stdout)
            self.assertIn("likely_duplicate", {issue["code"] for issue in report["issues"]})

    def test_parse_paid_amount_beats_original_price(self):
        result = run_tool("parse", "--text", "2026-07-07 星巴克 原价45 实付38")
        proposal = json.loads(result.stdout)
        self.assertEqual(proposal["amount"], 38.0)

    def test_parse_prefers_labeled_total_over_quantity(self):
        result = run_tool("parse", "--text", "合计花了38元，买了2杯咖啡")
        proposal = json.loads(result.stdout)
        self.assertEqual(proposal["amount"], 38.0)

    def test_parse_supports_common_chinese_number_amount(self):
        result = run_tool("parse", "--text", "午饭花了三十五块")
        proposal = json.loads(result.stdout)
        self.assertEqual(proposal["amount"], 35.0)

    def test_parse_infers_wechat_method(self):
        result = run_tool("parse", "--text", "2026-07-07 微信 星巴克 38")
        proposal = json.loads(result.stdout)
        self.assertEqual(proposal["method"], "wechat")
        self.assertEqual(proposal["merchant"], "星巴克")

    def test_parse_splits_multiple_items(self):
        result = run_tool(
            "parse",
            "--text",
            "2026-07-07 午饭 26\n2026-07-07 晚饭 38",
        )
        payload = json.loads(result.stdout)
        self.assertEqual(payload["count"], 2)
        amounts = [item["amount"] for item in payload["proposals"]]
        self.assertEqual(amounts, [26.0, 38.0])

    def test_parse_splits_two_amounts_on_one_line(self):
        result = run_tool("parse", "--text", "午饭26 晚饭38")
        payload = json.loads(result.stdout)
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
        result = run_tool("parse", "--text", paste)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["proposals"][0]["merchant"], "星巴克")
        self.assertEqual(payload["proposals"][0]["amount"], 38.0)
        self.assertEqual(payload["proposals"][1]["merchant"], "瑞幸")

    def test_parse_month_day_token(self):
        result = run_tool("parse", "--text", "7月7日 星巴克 38")
        proposal = json.loads(result.stdout)
        self.assertEqual(proposal["occurred_at"][5:10], "07-07")
        self.assertEqual(proposal["amount"], 38.0)

    def test_prefer_overrides_builtin_category(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("init", "--ledger", str(ledger))
            run_tool(
                "prefer",
                "--ledger",
                str(ledger),
                "--merchant",
                "星巴克",
                "--category",
                "餐饮",
            )
            result = run_tool("parse", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38")
            proposal = json.loads(result.stdout)
            self.assertEqual(proposal["category"], "餐饮")

    def test_add_text_returns_month_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            result = run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38")
            payload = json.loads(result.stdout)
            self.assertEqual(payload["count"], 1)
            self.assertEqual(payload["added"][0]["merchant"], "星巴克")
            self.assertEqual(payload["month"]["totals"]["expense"], 38.0)

    def test_update_category_is_remembered_for_later_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            added = json.loads(
                run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38").stdout
            )["added"][0]
            run_tool(
                "update",
                "--ledger",
                str(ledger),
                "--id",
                added["id"],
                "--category",
                "餐饮",
                "--remember",
            )
            proposal = json.loads(
                run_tool("parse", "--ledger", str(ledger), "--text", "2026-07-08 星巴克 19").stdout
            )
            self.assertEqual(proposal["category"], "餐饮")

    def test_show_markdown_includes_category_and_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-06-07 午饭 20")
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38")
            result = run_tool("show", "--ledger", str(ledger), "--month", "2026-07", "--compare")
            self.assertIn("## 2026-07", result.stdout)
            self.assertIn("餐饮", result.stdout)
            self.assertIn("较2026-06", result.stdout)

    def test_export_csv_writes_header_and_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            output = Path(tmp) / "out.csv"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38")
            run_tool(
                "export",
                "--ledger",
                str(ledger),
                "--format",
                "csv",
                "--output",
                str(output),
            )
            text = output.read_text(encoding="utf-8")
            self.assertIn("merchant", text)
            self.assertIn("星巴克", text)

    def test_render_contains_core_report_and_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            output = Path(tmp) / "report.html"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38")
            run_tool("render", "--ledger", str(ledger), "--output", str(output))
            html = output.read_text(encoding="utf-8")
            self.assertIn("账务报告", html)
            self.assertIn("支出 38.00", html)
            self.assertNotIn("<script", html)
            self.assertIn("星巴克", html)
            self.assertNotIn("__LEDGER_DATA__", html)

    def test_add_keeps_unknown_account_and_preserves_named_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            added = json.loads(
                run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38").stdout
            )["added"][0]
            self.assertNotIn("account", added)
            self.assertNotIn("account_id", added)
            cash = json.loads(
                run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 现金 午饭 20").stdout
            )["added"][0]
            self.assertEqual(cash["account"], "现金")
            self.assertEqual(cash["account_id"], "acc_cash")

    def test_parse_transfer_sets_source_and_destination(self):
        result = run_tool("parse", "--text", "从微信转到支付宝 500")
        proposal = json.loads(result.stdout)
        self.assertEqual(proposal["type"], "transfer")
        self.assertEqual(proposal["account"], "微信零钱")
        self.assertEqual(proposal["to_account"], "支付宝")
        self.assertEqual(proposal["amount"], 500.0)

    def test_parse_person_transfer_remains_an_expense(self):
        result = run_tool("parse", "--text", "转账给陈超 500")
        proposal = json.loads(result.stdout)
        self.assertEqual(proposal["type"], "expense")
        self.assertEqual(proposal["category"], "人情往来")
        self.assertNotIn("to_account", proposal)

    def test_parse_credit_card_repayment_is_an_account_transfer(self):
        result = run_tool("parse", "--text", "银行卡还信用卡 500")
        proposal = json.loads(result.stdout)
        self.assertEqual(proposal["type"], "transfer")
        self.assertEqual(proposal["account"], "银行卡")
        self.assertEqual(proposal["to_account"], "信用卡")

    def test_account_balance_decreases_after_expense(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 微信 星巴克 38")
            result = run_tool("account", "list", "--ledger", str(ledger), "--json")
            payload = json.loads(result.stdout)
            wechat = next(item for item in payload["accounts"] if item["id"] == "acc_wechat")
            self.assertEqual(wechat["balance"], -38.0)

    def test_budget_progress_shows_remaining_in_show(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("budget", "set", "--ledger", str(ledger), "--month", "2026-07", "--category", "咖啡茶饮", "--amount", "100")
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38")
            result = run_tool("show", "--ledger", str(ledger), "--month", "2026-07")
            self.assertIn("### 预算", result.stdout)
            self.assertIn("咖啡茶饮", result.stdout)
            self.assertIn("剩余", result.stdout)

    def test_show_this_year_and_insights_include_recurring(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-05-10 腾讯视频 18")
            run_tool("add", "--ledger", str(ledger), "--text", "2026-06-10 腾讯视频 18")
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-10 腾讯视频 18")
            year = run_tool("show", "--ledger", str(ledger), "--range", "this-year", "--json")
            payload = json.loads(year.stdout)
            self.assertIn("年至今", payload["period"]["label"])
            labels = [item["label"] for item in payload.get("recurring") or []]
            self.assertIn("腾讯视频", labels)
            missing = next(item for item in payload["recurring"] if item["label"] == "腾讯视频")
            self.assertTrue(missing["missing_this_month"])
            markdown = run_tool("show", "--ledger", str(ledger), "--range", "this-year").stdout
            self.assertIn("### 观察", markdown)
            self.assertIn("### 周期账", markdown)

    def test_show_lists_pending_reimbursement(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool(
                "add",
                "--ledger",
                str(ledger),
                "--text",
                "2026-08-03 高铁 553",
                "--tags",
                "报销",
            )
            result = run_tool("show", "--ledger", str(ledger), "--month", "2026-08", "--json")
            payload = json.loads(result.stdout)
            self.assertEqual(len(payload.get("pending_reimbursement") or []), 1)
            self.assertIn("待报销", run_tool("show", "--ledger", str(ledger), "--month", "2026-08").stdout)

    def test_backup_copies_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            dest = Path(tmp) / "copy.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38")
            payload = json.loads(run_tool("backup", "--ledger", str(ledger), "--output", str(dest)).stdout)
            self.assertTrue(Path(payload["backup"]).exists())
            self.assertEqual(json.loads(dest.read_text(encoding="utf-8"))["transactions"][0]["merchant"], "星巴克")

    def test_bill_saves_letter_and_show_prints_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-08-03 午饭 16")
            pack = json.loads(
                run_tool("bill", "show", "--ledger", str(ledger), "--month", "2026-08", "--json").stdout
            )
            self.assertEqual(pack["month"], "2026-08")
            self.assertIsNone(pack["bill"])
            self.assertIn("facts", pack)
            self.assertEqual(pack["facts"]["category_counts"], {"餐饮": 1})
            self.assertEqual(pack["facts"]["daily_expense"][2], {"day": 3, "amount": 16.0})
            self.assertEqual(pack["facts"]["weekly_expense"][0], {"label": "01-07", "amount": 16.0, "count": 1})
            saved = json.loads(
                run_tool(
                    "bill",
                    "save",
                    "--ledger",
                    str(ledger),
                    "--month",
                    "2026-08",
                    "--title",
                    "八月午饭还是那些",
                    "--body",
                    "这月午饭比较固定，没有乱花。",
                ).stdout
            )
            self.assertNotIn("file", saved)
            self.assertFalse((ledger.parent / "ledger-bill-2026-08.html").exists())
            self.assertNotIn("file", json.loads(ledger.read_text(encoding="utf-8"))["bills"][0])
            shown = run_tool("bill", "show", "--ledger", str(ledger), "--month", "2026-08")
            self.assertIn("这月午饭比较固定", shown.stdout)
            self.assertIn("八月午饭还是那些", shown.stdout)

    def test_bill_render_writes_static_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "lazy-ledger.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-08-03 午饭 16")
            payload = json.loads(
                run_tool("bill", "render", "--ledger", str(ledger), "--month", "2026-08").stdout
            )
            html_path = Path(payload["file"])
            self.assertEqual(html_path.name, "lazy-ledger-bill-2026-08.html")
            html = html_path.read_text(encoding="utf-8")
            self.assertIn("<main>", html)
            self.assertIn("2026-08", html)

    def test_render_includes_accounts_and_budgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            output = Path(tmp) / "report.html"
            run_tool("budget", "set", "--ledger", str(ledger), "--amount", "8000")
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 星巴克 38")
            run_tool("render", "--ledger", str(ledger), "--output", str(output))
            html = output.read_text(encoding="utf-8")
            self.assertIn("账户余额", html)
            self.assertIn("预算", html)
            self.assertIn("8000.00", html)
            self.assertIn("38.00", html)

    def test_summary_json_includes_income_indicators(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--amount", "100", "--type", "income", "--merchant", "公司", "--date", "2026-07-01")
            run_tool("add", "--ledger", str(ledger), "--amount", "50", "--type", "income", "--merchant", "朋友", "--date", "2026-07-02")

            summary = json.loads(run_tool("summary", "--ledger", str(ledger), "--json").stdout)

            self.assertEqual(summary["totals"]["income"], 150.0)
            self.assertEqual(summary["income_count"], 2)
            self.assertEqual(summary["by_income_merchant"], {"公司": 100.0, "朋友": 50.0})

    def test_report_escapes_source_markup_and_preserves_income(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            output = Path(tmp) / "income.html"
            run_tool("add", "--ledger", str(ledger), "--amount", "150", "--type", "income", "--merchant", '<script>alert(1)</script>', "--date", "2026-07-01")
            run_tool("render", "--ledger", str(ledger), "--output", str(output))
            html = output.read_text()
            self.assertIn("收入 150.00", html)
            self.assertNotIn("<script", html)
            self.assertIn('width=device-width', html)
            self.assertIn("金额依据", html)

    def test_init_marks_json_as_document_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("init", "--ledger", str(ledger))
            data = json.loads(ledger.read_text(encoding="utf-8"))
            self.assertEqual(data["store"], "lazy-ledger-docs")
            self.assertEqual(data["store_version"], 1)
            self.assertIn("transactions", data)
            self.assertIn("accounts", data)
            self.assertIn("habits", data)

    def test_repeated_price_is_observation_not_permission_to_fill_amount(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 午饭 16")
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-08 午饭 16")
            payload = json.loads(run_tool("habit", "list", "--ledger", str(ledger), "--json").stdout)
            profile = payload["profile"]
            self.assertIn("午饭", profile["summary"])
            self.assertFalse(any(item["phrase"] == "午饭" for item in profile["stable_amounts"]))
            parsed = run_tool("parse", "--ledger", str(ledger), "--text", "午饭", check=False)
            self.assertNotEqual(parsed.returncode, 0)
            result = run_tool("add", "--ledger", str(ledger), "--text", "午饭", check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(len(json.loads(ledger.read_text())["transactions"]), 2)

    def test_habit_memory_markdown_is_written_beside_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 午饭 16")
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-08 午饭 16")
            payload = json.loads(run_tool("habit", "memory", "--ledger", str(ledger)).stdout)
            memory = Path(payload["path"])
            self.assertEqual(memory.name, "ledger-memory.md")
            self.assertTrue(memory.exists())
            text = memory.read_text(encoding="utf-8")
            self.assertIn("kind: lazy-ledger-memory", text)
            self.assertIn("## 画像", text)
            self.assertIn("午饭", text)
            self.assertIn("稳定金额", text)

    def test_usage_profile_respects_configured_default_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--amount", "10", "--merchant", "商户一", "--account", "银行卡")
            run_tool("add", "--ledger", str(ledger), "--amount", "20", "--merchant", "商户二", "--account", "银行卡")

            run_tool("account", "update", "--ledger", str(ledger), "--id", "acc_wechat", "--default")
            run_tool("habit", "memory", "--ledger", str(ledger))
            data = json.loads(ledger.read_text(encoding="utf-8"))
            defaults = data["preferences"]["usage_profile"]["defaults"]

            self.assertEqual(defaults["account_id"], "acc_wechat")
            self.assertEqual(defaults["account"], "微信零钱")
            self.assertEqual(defaults["method"], "wechat")

    def test_long_company_merchant_is_not_an_amount_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 深圳市顺易通信息科技有限公司 3")
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-08 深圳市顺易通信息科技有限公司 3")
            failed = run_tool(
                "parse",
                "--ledger",
                str(ledger),
                "--text",
                "深圳市顺易通信息科技有限公司",
                check=False,
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("Amount is required", failed.stderr)
            payload = json.loads(run_tool("habit", "list", "--ledger", str(ledger), "--json").stdout)
            phrases = [item.get("phrase") for item in payload.get("habits") or []]
            self.assertNotIn("深圳市顺易通信息科技有限公司", phrases)

    def test_habit_set_allows_recording_without_amount(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("init", "--ledger", str(ledger))
            saved = json.loads(
                run_tool(
                    "habit",
                    "set",
                    "--ledger",
                    str(ledger),
                    "--phrase",
                    "地铁",
                    "--amount",
                    "4",
                    "--category",
                    "交通",
                    "--pin",
                ).stdout
            )
            self.assertEqual(saved["phrase"], "地铁")
            self.assertEqual(saved["amount"], 4.0)
            parsed = json.loads(run_tool("parse", "--ledger", str(ledger), "--text", "地铁").stdout)
            self.assertEqual(parsed["amount"], 4.0)
            self.assertEqual(parsed["category"], "交通")

    def test_habit_does_not_fill_amount_when_prices_differ(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-07 午饭 16")
            run_tool("add", "--ledger", str(ledger), "--text", "2026-07-08 午饭 20")
            payload = json.loads(run_tool("habit", "list", "--ledger", str(ledger), "--json").stdout)
            lunch = next(item for item in payload["habits"] if item["phrase"] == "午饭")
            self.assertIsNone(lunch.get("amount"))
            failed = run_tool("parse", "--ledger", str(ledger), "--text", "午饭", check=False)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("Amount is required", failed.stderr)


def _scripts_on_path():
    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    return scripts


class DocumentStoreTest(unittest.TestCase):
    def test_insert_update_remove_persist(self):
        _scripts_on_path()
        from ledger_core.storage.documents import STORE_KIND, DocumentNotFound, DocumentStore

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.json"
            store = DocumentStore(path)
            store.collection("transactions").insert({"id": "tx_1", "type": "expense", "amount": 12.0})
            self.assertEqual(store.collection("transactions").get("tx_1")["amount"], 12.0)
            store.collection("transactions").update("tx_1", {"amount": 15.0})
            again = DocumentStore(path)
            self.assertEqual(again.data["store"], STORE_KIND)
            self.assertEqual(again.collection("transactions").get("tx_1")["amount"], 15.0)
            again.collection("transactions").remove("tx_1")
            with self.assertRaises(DocumentNotFound):
                DocumentStore(path).collection("transactions").get("tx_1")


class ServerArgsTest(unittest.TestCase):
    def test_add_and_update_args_include_cli_flags(self):
        _scripts_on_path()
        from ledger_core.services.business import _transaction_args

        update = _transaction_args({"id": "tx_1", "category": "餐饮"})
        self.assertFalse(update.remember)
        self.assertIsNone(update.related_transaction_id)
        self.assertIsNone(update.relation)
        self.assertFalse(update.exclude_from_totals)

        add = _transaction_args({"text": "星巴克 38"})
        self.assertFalse(add.remember)
        self.assertIsNone(add.related_transaction_id)
        self.assertIsNone(add.relation)
        self.assertFalse(add.exclude_from_totals)


class LiveServerTest(unittest.TestCase):
    def test_serve_rejects_non_localhost(self):
        _scripts_on_path()
        from ledger_server import run_server

        with self.assertRaises(SystemExit):
            run_server("/tmp/unused-ledger.json", host="0.0.0.0", port=8765, block=False)

    def test_live_server_can_add_patch_and_delete(self):
        _scripts_on_path()
        from ledger_server import run_server

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.json"
            run_tool("init", "--ledger", str(ledger), "--git-mode", "off")
            server = run_server(ledger, port=18765, block=False)
            try:
                port = server.server_address[1]
                base = f"http://127.0.0.1:{port}"
                deadline = time.time() + 5
                last_error = None
                while time.time() < deadline:
                    try:
                        with urllib.request.urlopen(base + "/api/health", timeout=1) as resp:
                            health = json.loads(resp.read().decode("utf-8"))
                        break
                    except (urllib.error.URLError, ConnectionRefusedError, OSError) as exc:
                        last_error = exc
                        time.sleep(0.05)
                else:
                    raise AssertionError(f"server did not start: {last_error}")
                self.assertTrue(health["ok"])

                with urllib.request.urlopen(base + "/", timeout=2) as resp:
                    html = resp.read().decode("utf-8")
                self.assertIn("账务报告", html)
                self.assertIn("<main>", html)
                self.assertNotIn("<script", html)
                with urllib.request.urlopen(base + "/settings", timeout=2) as resp:
                    settings_html = resp.read().decode("utf-8")
                self.assertIn("账务报告", settings_html)

                def guards(operation):
                    with urllib.request.urlopen(base + "/api/view", timeout=5) as resp:
                        view = json.load(resp)
                    return {"expected_revision": view["revision"], "context_token": view["write_token"],
                            "operation_id": operation}

                add_req = urllib.request.Request(
                    base + "/api/record",
                    data=json.dumps({**guards("op0"), "text": "2026-07-07 星巴克 38"}).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(add_req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(payload["count"], 1)
                tx_id = payload["added"][0]["id"]

                rename_category = urllib.request.Request(
                    base + "/api/categories/%E5%92%96%E5%95%A1%E8%8C%B6%E9%A5%AE",
                    data=json.dumps({**guards("op1"), "name": "下午茶", "icon": "coffee"}).encode("utf-8"),
                    method="PATCH",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(rename_category, timeout=5) as resp:
                    category = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(category["category"]["name"], "下午茶")
                create_category = urllib.request.Request(
                    base + "/api/categories",
                    data=json.dumps({**guards("op2"), "name": "旅行", "icon": "car"}).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(create_category, timeout=5) as resp:
                    category = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(category["category"], {"name": "旅行", "icon": "car"})

                with urllib.request.urlopen(base + "/api/ledger", timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(data["transactions"]), 1)
                self.assertEqual(data["transactions"][0]["category"], "下午茶")
                self.assertIn({"name": "下午茶", "icon": "coffee", "parent": None}, data["categories"])
                self.assertEqual(data["store"], "lazy-ledger-docs")

                patch_req = urllib.request.Request(
                    base + f"/api/transactions/{tx_id}",
                    data=json.dumps(
                        {
                            **guards("edit"), "amount": 40,
                            "category": "下午茶",
                            "type": "expense",
                            "merchant": "星巴克",
                            "excluded_from_totals": False,
                        }
                    ).encode("utf-8"),
                    method="PATCH",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(patch_req, timeout=5) as resp:
                    updated = json.loads(resp.read().decode("utf-8"))["updated"]
                self.assertEqual(updated["amount"], 40.0)
                self.assertEqual(updated["category"], "下午茶")

                with urllib.request.urlopen(base + "/api/workbench", timeout=5) as resp:
                    context = json.load(resp)
                delete_req = urllib.request.Request(
                    base + f"/api/transactions/{tx_id}",
                    method="DELETE",
                    headers={"Content-Type": "application/json"},
                    data=json.dumps({"expected_revision": context["revision"], "context_token": context["write_token"],
                                     "operation_id": "test-delete", "confirm": True}).encode(),
                )
                urllib.request.urlopen(delete_req, timeout=5).close()
                with urllib.request.urlopen(base + "/api/ledger", timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["transactions"], [])

                add_acc = urllib.request.Request(
                    base + "/api/accounts",
                    data=json.dumps({**guards("op3"), "name": "招行储蓄卡", "type": "bank", "opening": "1200"}).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(add_acc, timeout=5) as resp:
                    account = json.loads(resp.read().decode("utf-8"))["account"]
                self.assertEqual(account["name"], "招行储蓄卡")
                self.assertEqual(account["opening_balance"], 1200.0)
                patch_acc = urllib.request.Request(
                    base + f"/api/accounts/{account['id']}",
                    data=json.dumps({**guards("op4"), "opening": "1500", "default": True}).encode("utf-8"),
                    method="PATCH",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(patch_acc, timeout=5) as resp:
                    updated_acc = json.loads(resp.read().decode("utf-8"))["account"]
                self.assertEqual(updated_acc["opening_balance"], 1500.0)
                with urllib.request.urlopen(base + "/api/ledger", timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["preferences"]["default_account_id"], account["id"])
                with urllib.request.urlopen(base + "/api/summary?range=this-year&compare=1", timeout=5) as resp:
                    summary = json.loads(resp.read().decode("utf-8"))
                self.assertIn("insights", summary)
                with urllib.request.urlopen(base + "/api/bill?month=2026-08", timeout=5) as resp:
                    bill = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(bill["month"], "2026-08")
                save_bill = urllib.request.Request(
                    base + "/api/bills",
                    data=json.dumps({**guards("op5"), "month": "2026-08", "title": "八月", "body": "花得不多。"}).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(save_bill, timeout=5) as resp:
                    saved = json.loads(resp.read().decode("utf-8"))["bill"]
                self.assertIn("花得不多", saved["body"])
                with urllib.request.urlopen(base + "/bill/2026-08", timeout=5) as resp:
                    canvas = resp.read().decode("utf-8")
                self.assertIn("<main>", canvas)
                self.assertIn("花得不多", canvas)
                self.assertTrue((Path(tmp) / "ledger-bill-2026-08.html").exists())
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
