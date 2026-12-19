"""SQLite workflows and read-only interpretation of historical evidence."""
import hashlib
import json
import unittest

from sqlite_entry_case import LedgerCase, purchase
from ledger_core.domain.model import empty_ledger
from ledger_core.services import findings, imports, migrations, observations, proposals, reports
from ledger_core.storage import repository


class WorkflowTest(LedgerCase):
    def proposal(self, amount="10", **fields):
        return self.confirmed(self.request("record", purchase(amount, **fields)))

    def test_proposal_is_previewed_stale_guarded_and_idempotent(self):
        proposal = self.proposal()
        self.assertEqual(self.query()["rows"], [])
        receipt = self.commit(proposal)
        again = self.write(proposal)
        self.assertTrue(again["replayed"])
        self.assertEqual(receipt["op_id"], again["op_id"])
        self.assertEqual(self.query()["total"], 1)
        stale = self.proposal("20")
        self.save("settings", dict(members={"M": "甲"}))
        self.reject(stale, "stale_revision")
        self.assertEqual(self.query()["total"], 1)

    def test_targeted_undo_preserves_unrelated_later_records(self):
        first = self.commit(self.proposal())
        self.commit(self.proposal("20"))
        self.save("undo", target_op_id=first["op_id"])
        self.assertEqual([r["cents"] for r in self.query()["rows"]], [2000])
        self.reject(self.request("undo", target_op_id=first["op_id"]), "undo_conflict")

    def test_undo_refuses_a_later_change_to_the_same_row(self):
        receipt = self.commit(self.proposal())
        edit = self.save("edit", dict(tx_id=receipt["rows"][0]["id"], amount="15"))
        conflict = self.reject(self.request("undo", target_op_id=receipt["op_id"]), "undo_conflict")
        self.assertIn(edit["op_id"], conflict["blocking_op_ids"])
        self.assertEqual(self.query()["rows"][0]["cents"], 1500)

    def statement(self, lines):
        return ("交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号\n"
                + lines).encode("utf-8-sig")

    def parse_csv(self, raw, provider="wechat", *flags, code=0):
        data = self.cli("parse", "--provider", provider, "--format", "csv", "--stdin",
                        *flags, stdin=raw, code=code)
        if not code:
            self.assertEqual(data["file_hash"], hashlib.sha256(raw).hexdigest())
        return data

    def test_import_replays_source_identity_and_preserves_real_repeat_purchase(self):
        raw = self.statement("2026-10-01 12:00:00,商户消费,饭馆,午饭,支出,28,零钱,支付成功,wx1\n"
                             "2026-10-01 12:01:00,商户消费,饭馆,午饭,支出,28,零钱,支付成功,wx2\n")
        plan = self.parse_csv(raw)
        plan["controls"].update(count=2, expense_cents=5600)
        self.save("import", **plan)
        again = self.save("import", **self.parse_csv(raw))
        self.assertEqual([d["status"] for d in again["dispositions"]], ["existing", "existing"])
        rows = self.query()["rows"]
        self.assertEqual([r["cents"] for r in rows], [2800, 2800])
        self.assertEqual({r["ref"] for tx in rows for r in tx["refs"] if r["namespace"] == "wechat"},
                         {"wx1", "wx2"})
        self.assertEqual(imports.parse_file(raw)["rows"][0]["candidate"]["field_evidence"]["amount"]["original"], "28")

    def test_import_discrepancies_block_writes(self):
        raw = self.statement("2026-10-01 12:00:00,商户消费,饭馆,午饭,支出,28,零钱,支付成功,wx1\n")
        plan = self.parse_csv(raw)
        plan["controls"]["count"] = 2
        self.reject(self.request("import", **plan), "control_mismatch")
        self.assertEqual(self.query()["rows"], [])

    def test_refunded_original_is_reviewed_without_becoming_refund_income(self):
        raw = self.statement("2026-10-01 12:00:00,商户消费,商店,商品,支出,28,零钱,退款成功,wx1\n")
        self.assertEqual(self.parse_csv(raw, code=2)["conflicts"], [{"code": "confirmation_required", "row": 2}])
        self.assertEqual(imports.parse_file(raw)["rows"][0]["candidate"]["type"], "expense")
        self.assertEqual(self.query()["rows"], [])

    def test_alipay_header_and_refund_keep_original_cells(self):
        raw = ("支付宝交易记录\n交易号,交易创建时间,交易对方,商品名称,金额（元）,收/支,交易状态\n"
               "a1,2026-10-01 12:00:00,商店,退货,12,收入,退款成功\n").encode()
        plan = self.parse_csv(raw, "alipay")
        self.save("import", **plan)
        row, = self.query()["rows"]
        self.assertEqual(row["kind"], "refund")
        self.assertIn(dict(namespace="alipay", ref="a1"), row["refs"])
        self.assertIn(dict(namespace="row/" + plan["file_hash"], ref="3"), row["refs"])
        self.assertEqual(self.query("summary")["totals"]["income"], 0)
        source = imports.parse_file(raw)["rows"][0]["candidate"]["sources"][0]
        self.assertEqual((source["provider"], source["raw"]["交易状态"]), ("alipay", "退款成功"))

    def test_cross_source_overlap_needs_explicit_link(self):
        raw = self.statement("2026-10-01 12:00:00,商户消费,饭馆,午饭,支出,28,零钱,支付成功,wx1\n")
        tx, = self.save("import", **self.parse_csv(raw))["rows"]
        bank = "交易日期,摘要,支出金额,收入金额,余额,流水号\n2026-10-01,饭馆,28,,88,bank1\n"
        plan = self.parse_csv(bank.encode(), "bank", "--issuer", "I")
        issue = self.reject(self.request("import", **plan), "likely_duplicate")
        self.assertEqual(issue["candidates"], [tx["id"]])
        plan["items"][0]["link_to"] = tx["id"]
        self.save("import", **plan)
        row, = self.query()["rows"]
        self.assertEqual(row["id"], tx["id"])
        self.assertEqual({(r["namespace"], r["ref"]) for r in row["refs"] if not r["namespace"].startswith("row/")},
                         {("wechat", "wx1"), ("bank/I", "bank1")})
        self.assertEqual(self.query("summary")["totals"]["expense"], 2800)

    def test_observations_invalidate_on_same_count_edit_and_never_rewrite_profile(self):
        self.save("rule", dict(match_key="Example", category="餐饮", confirm=True))
        row, = self.record(purchase())
        before = json.loads(self.snapshot())["tables"]
        self.assertEqual(self.query("transactions", "--category", "餐饮")["total"], 1)
        self.save("edit", dict(tx_id=row["id"], category="交通"))
        now = json.loads(self.snapshot())["tables"]
        self.assertEqual(self.query("transactions", "--category", "餐饮")["total"], 0)
        self.assertEqual(self.query("transactions", "--category", "交通")["total"], 1)
        self.assertEqual(before["merchant_rules"], now["merchant_rules"])
        path = self.root / "offline.json"
        path.write_text(json.dumps(empty_ledger()))
        source = repository.load(path)
        source["transactions"] = [dict(type="expense", amount=10, category="餐饮")]
        old = observations.build(source)
        source["transactions"][0]["category"] = "交通"
        new = observations.build(source)
        self.assertNotEqual(new["input_token"], old["input_token"])
        self.assertEqual(new["category_counts"], {"交通": 1})

    def test_archived_report_is_independent_of_later_corrections_and_escapes_content(self):
        merchant = "<script>alert(1)</script>"
        tx = self.commit(self.proposal(merchant=merchant))
        self.cli("query", "--view", "transactions", "--report", "frozen.json")
        self.save("undo", target_op_id=tx["op_id"])
        frozen = json.loads((self.root / "reports/frozen.json").read_bytes())
        row, = frozen["data"]["rows"]
        self.assertEqual((row["id"], row["cents"], row["merchant"]), (tx["rows"][0]["id"], 1000, merchant))
        self.assertEqual(self.query("summary")["totals"]["expense"], 0)
        path = self.root / "offline.json"
        path.write_text(json.dumps(empty_ledger()))
        book = repository.load(path)
        book["transactions"] = [dict(id="old", type="expense", amount=10, merchant=merchant, occurred_at="2026-10-01")]
        report = reports.from_ledger(book, start="2026-10-01", end="2026-10-31")
        self.assertNotIn("<script>", reports.render(report, "html"))
        self.assertEqual(report["evidence"]["expense"], ["old"])
        self.assertFalse(report["coverage"]["complete"])


class EvolutionTest(LedgerCase):
    def test_metadata_migration_preserves_financial_metrics_and_retries_once(self):
        path = self.root / "offline.json"
        path.write_text(json.dumps(empty_ledger()))
        ledger = repository.load(path)
        ledger.runtime["custom_fields"]["x_project"] = dict(type="string", description="项目", affects_totals=False)
        ledger["transactions"] = [proposals.normalize_row(ledger, dict(amount=10, occurred_at="2026-10-01", x_project="12"))]
        request = dict(operations=[dict(field="x_project", rename="x_project_id", type="number")])
        changed = migrations.candidate(ledger, request)
        self.assertEqual(migrations.financial_snapshot(ledger), migrations.financial_snapshot(changed))
        self.assertEqual(migrations.candidate(ledger, request), changed)
        self.assertEqual(ledger["transactions"][0]["x_project"], "12")
        self.assertEqual(changed["transactions"][0]["x_project_id"], 12)
        self.assertNotIn("x_project", changed.runtime["custom_fields"])
        with self.assertRaisesRegex(ValueError, "registered"):
            migrations.candidate(ledger, dict(operations=[dict(field="amount", type="string")]))
        self.reject(self.request("record", purchase(x_project="12")), "invalid_request")

    def test_finding_decisions_follow_evidence_and_snooze_expires(self):
        candidate = dict(key="low:t1", code="low", transaction_id="t1", amount=12, detail="需确认", status="open")
        ledger = {"review_queue": []}
        item = findings.reconcile(ledger, [candidate])[0]
        findings.transition(item, "dismissed", "已确认")
        ledger["review_queue"] = [item]
        self.assertEqual(findings.reconcile(ledger, [candidate])[0]["status"], "dismissed")
        changed = findings.reconcile(ledger, [dict(candidate, amount=13)])[0]
        self.assertEqual(changed["status"], "open")
        item.update(status="snoozed", snooze_until="2000-01-01")
        self.assertEqual(findings.reconcile(ledger, [candidate])[0]["status"], "open")
        self.assertEqual(findings.reconcile(ledger, [])[0]["status"], "resolved")
        # No local notification journal remains. Verify acknowledgement against
        # stable and changed evidence with the retained read-only reconciler.
        findings.transition(changed, "resolved", "核实")
        ledger["review_queue"] = [changed]
        same, = findings.reconcile(ledger, [dict(candidate, amount=13)])
        self.assertEqual(same["status"], "resolved")
        newer, = findings.reconcile(ledger, [dict(candidate, amount=14)])
        self.assertEqual(newer["status"], "open")
        self.assertEqual(newer["previous_decision"]["evidence"], same["evidence"])


if __name__ == "__main__":
    unittest.main()
