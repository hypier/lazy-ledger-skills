"""Cross-cutting acceptance at public service boundaries. Synthetic data only."""
import datetime
import json
import sys
import unittest

from sqlite_entry_case import LedgerCase, ROOT, purchase
import test_sqlite_migration_fixture as fixture
from ledger_core import match
from ledger_core.domain.merge import align_source_identities
from ledger_core.domain.model import empty_ledger
from ledger_core.services import findings, imports, inspections, profile, proposals, reports
from ledger_core.storage import repository

sys.path.insert(0, str(ROOT))
from tools import check_v2, migrate_v2


class ReleaseAcceptanceTest(LedgerCase):
    def test_bank_debit_credit_and_credit_refunds_preserve_cells(self):
        raw = ("交易日期,摘要,支出金额,收入金额,余额,流水号\n"
               "2026-10-01,午饭,12,,88,b1\n2026-10-02,工资,,100,188,b2\n").encode()
        plan = self.cli("parse", "--provider", "bank", "--issuer", "I", "--format", "csv", "--stdin", stdin=raw)
        rows = self.save("import", **plan)["rows"]
        self.assertEqual([r["kind"] for r in rows], ["expense", "income"])
        self.assertIn(dict(namespace="bank/I", ref="b1"), rows[0]["refs"])
        self.assertEqual(imports.parse_file(raw)["rows"][0]["candidate"]["sources"][0]["raw"]["余额"], "88")
        card = "消费日期,交易说明,入账金额,交易性质,交易号\n2026-10-03,退货,5,退款,c1\n".encode()
        plan = self.cli("parse", "--provider", "credit", "--issuer", "I", "--format", "csv", "--stdin", stdin=card)
        row, = self.save("import", **plan)["rows"]
        self.assertEqual(row["kind"], "refund")
        self.assertIn(dict(namespace="credit/I", ref="c1"), row["refs"])

    def test_bank_ambiguous_signed_row_and_unconfirmed_image_do_not_write(self):
        raw = "交易日期,支出金额,收入金额\n2026-10-01,12,100\n".encode()
        issue = self.cli("parse", "--provider", "bank", "--issuer", "I", "--format", "csv", "--stdin",
                         stdin=raw, code=2)
        self.assertEqual(issue["conflicts"], [{"code": "invalid_amount", "row": 2}])
        source = self.root / "image.tsv"
        source.write_text("occurred_at\tamount\ttype\tsource\n2026-10-01\t12\texpense\timage\n")
        issue = self.cli("parse", "--provider", "normalized", "--format", "tsv", "--stdin",
                         stdin=source.read_bytes(), code=2)
        self.assertEqual(issue["conflicts"], [{"code": "confirmation_required", "row": 2}])
        confirmed = match.parse_statement(source, provider="normalized", options=dict(confirmed_image=True))
        preview = self.write(self.request("import", **confirmed))
        self.assertEqual(preview["rows"][0]["cents"], 1200)
        self.assertEqual(self.query()["rows"], [])

    def test_legacy_entry_replays_without_duplicate_or_losing_evidence(self):
        raw = ("occurred_at\tamount\ttype\tnote\texcluded_from_totals\n"
               "2026-10-01\t12\texpense\tkeep\ttrue\n").encode()
        plan = self.parse(raw)
        self.assertEqual(plan["items"][0]["excluded_from_totals"], 1)
        plan["items"][0]["allocations"] = [dict(part="1", kind="neutral", cents=1200)]
        self.assertEqual(self.save("import", **plan)["dispositions"][0]["status"], "new")
        self.assertEqual(self.save("import", **plan)["dispositions"][0]["status"], "existing")
        row, = self.query()["rows"]
        self.assertEqual((row["excluded_from_totals"], row["note"]), (1, "keep"))
        self.assertEqual(row["refs"], [dict(namespace="row/" + plan["file_hash"], ref="2")])
        self.assertEqual(self.query("summary")["totals"]["expense"], 0)

    def test_identity_alignment_rewrites_active_references_not_audit(self):
        base = {"ledger": {"transactions": []}}
        evidence = dict(provider="bank", transaction_id="x")
        left = {"ledger": {"transactions": [dict(id="b", amount=5, sources=[evidence])], "changes": [{"after_id": "b"}]}}
        right = {"ledger": {"transactions": [dict(id="a", amount=5, sources=[evidence]),
                                              dict(id="r", amount=5, related_transaction_id="b")]}}
        _, left, right = align_source_identities([base, left, right])
        self.assertEqual(left["ledger"]["transactions"][0]["id"], "a")
        self.assertEqual(right["ledger"]["transactions"][1]["related_transaction_id"], "a")
        self.assertEqual(left["ledger"]["changes"], [{"after_id": "b"}])

    def test_full_core_migration_preview_preserves_unknown_and_financial_state(self):
        pkg = fixture.package()
        pkg["ledger"]["vendor_metadata"] = {"retained": True}
        source, destination = self.root / "source.json", self.root / "candidate.db"
        digest = fixture.seal(source, pkg)
        original = source.read_bytes()
        tables, _ = migrate_v2.prepare(source, digest, self.root)
        self.assertFalse(destination.exists())
        self.assertIn(dict(namespace="wechat", ref="0001", tx_id="sale"), tables["source_refs"])
        self.assertIn("custody", {part["kind"] for part in tables["allocations"]})
        result = migrate_v2.migrate(source, digest, destination)
        self.assertTrue(result["ok"])
        self.assertTrue(check_v2.verify(source, digest, destination, self.root)["roundtrip"])
        # Unknown metadata stays in the sealed source, never in a new executable field.
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(json.loads(original)["ledger"]["vendor_metadata"], {"retained": True})

    def test_actionable_findings_are_persisted_and_dismissals_survive_refresh(self):
        book = empty_ledger()
        book["transactions"] = [dict(id=str(i), type="expense", amount=800, occurred_at="2026-10-01",
                                     currency="CNY", merchant="商户") for i in range(2)]
        duplicate = next(r for r in inspections.build_review_queue(book) if r["code"] == "duplicate_suspected")
        findings.transition(duplicate, "dismissed", "confirmed separate purchases")
        book["review_queue"] = [duplicate]
        path = self.root / "review.json"
        path.write_text(json.dumps(book))
        self.assertFalse(any(f["kind"] == "duplicate_suspected" for f in findings.active_insights(repository.load(path))))
        item = purchase("800", merchant="商户")
        first, = self.record(item)
        self.reject(self.request("record", item), "likely_duplicate")
        distinct = self.confirmed(self.request("record", dict(item, distinct_from=[first["id"]])))
        self.commit(distinct)
        self.assertTrue(self.write(distinct)["replayed"])
        self.assertEqual(self.query()["total"], 2)

    def test_comparisons_use_matching_elapsed_month_window(self):
        from ledger_core.services.analysis import resolve_period, previous_period
        current = resolve_period(range_name="this-month", now=datetime.datetime(2026, 10, 18))
        previous = previous_period(current)
        self.assertEqual((previous["start"], previous["end"]), ("2026-09-01", "2026-09-18"))
        full = previous_period(resolve_period(month="2026-10"))
        self.assertEqual(full["end"], "2026-09-30")

    def test_legacy_memory_is_preserved_without_becoming_confirmed_rules(self):
        pkg = fixture.package()
        pkg["ledger"]["habits"].append(dict(source="observed", phrase="午饭", amount="20"))
        source, destination = self.root / "source.json", self.root / "candidate.db"
        digest = fixture.seal(source, pkg)
        original = source.read_bytes()
        self.assertTrue(migrate_v2.migrate(source, digest, destination)["ok"])
        self.assertEqual(source.read_bytes(), original)
        rules = self.sql("SELECT match_key, fixed_cents, enabled FROM merchant_rules", db=destination)
        self.assertTrue(rules)
        self.assertNotIn("午饭", [r["match_key"] for r in rules])
        self.assertIn(dict(match_key="old", fixed_cents=None, enabled=0), rules)
        self.assertIn(dict(match_key="tap", fixed_cents=317, enabled=1), rules)

    def test_correction_evidence_replaces_stale_source_value_and_undo_restores_it(self):
        original = dict(amount=12, field_evidence={"amount": {"kind": "source", "value": 12}})
        marked = proposals.mark_corrections(original, {"amount": 15}, ["receipt"])
        evidence = marked["field_evidence"]["amount"]
        self.assertEqual((evidence["kind"], evidence["value"], evidence["previous_value"]), ("correction", 15, 12))
        row, = self.record(purchase("12", refs=[dict(namespace="wechat", ref="proof")]))
        before = self.query()
        correction = self.save("edit", dict(tx_id=row["id"], amount="15"))
        op = json.loads(self.snapshot())["tables"]["operations"][-1]
        self.assertIn(dict(table="transactions", key=[row["id"]], before={"cents": 1200}, after={"cents": 1500}),
                      op["changes"])
        self.save("undo", target_op_id=correction["op_id"])
        self.assertEqual(self.query(), before)

    def test_compact_report_retains_metrics_and_archived_snapshot(self):
        path = self.root / "summary.json"
        path.write_text(json.dumps(empty_ledger()))
        book = repository.load(path)
        book.profile["presentation"] = {"density": "compact"}
        report = reports.from_ledger(book, start="2026-10-01", end="2026-10-31")
        self.assertIn("收入 0.00", reports.render(report))
        self.assertIn("不代表全部实际收支", reports.render(report))
        self.assertNotIn("<script", reports.render(report, "html"))
        archive = profile.runtime_dir(path) / "reports" / report["id"]
        archive.mkdir(parents=True)
        (archive / "data.json").write_text(reports.render(report, "json"))
        self.assertEqual(reports.read_archive(path, report["id"])["digest"], report["digest"])


if __name__ == "__main__":
    unittest.main()
