"""Projection, confinement and export invariants of the fixed workbench.

Keep the historical scenario names. Selection now means a view and its filters,
a frozen presentation is query JSON, and only bundled static resources can be
served. No generated markup, extension, or legacy renderer is executed here.
"""
from contextlib import closing
import hashlib
from http.client import HTTPConnection
import json
import re
import shutil
import stat
import subprocess
import sys
import unittest
from urllib.parse import urlencode

from sqlite_entry_case import ROOT, LedgerCase, purchase
from test_round3_api import Fixture
from package_skill import validate


class GenerativeUITest(Fixture):
    period = ("--start", "2026-10-01", "--end", "2026-11-01")

    def setUp(self):
        super().setUp()
        self.rows = self.record(
            purchase("12.35", occurred_at="2026-10-01", merchant="测试商户", category="餐饮", note="RAW_SENTINEL"),
            purchase("9.65", occurred_at="2026-10-02", merchant="第二商户", category="交通"))
        self.reports = self.root / "reports"

    def get(self, path, status=200):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request("GET", path)
            response = conn.getresponse()
            self.assertEqual(response.status, status, path)
            return response.headers, response.read()

    def export(self, view, filename, *filters):
        result = self.cli("query", "--view", view, *self.period, *filters, "--report", filename)
        target = self.reports / filename
        self.assertEqual(json.loads(target.read_bytes()), result)
        self.assertEqual(result["revision"], self.revision)
        return result["data"]

    def test_projection_matches_core_and_excludes_private_data(self):
        self.save("settings", {"display": {"label": "PROFILE_SENTINEL"}})
        self.record(purchase("50", occurred_at="2026-11-01", merchant="OUT_OF_PERIOD_SENTINEL"))
        before = self.snapshot()
        result = self.export("summary", "monthly.json")
        self.assertEqual(result["totals"]["expense"], 2200)
        self.assertEqual(result["count"], 2)
        detail = self.query("transactions", *self.period)
        self.assertEqual({r["id"] for r in detail["rows"]}, {r["id"] for r in self.rows})
        self.assertEqual(sum(r["cents"] for r in detail["rows"]), result["totals"]["expense"])
        self.assertEqual(self.query("accounts", *self.period)["unknown_count"], 2)
        page = self.get("/app")[1]
        for marker in ("PROFILE_SENTINEL", "RAW_SENTINEL", "OUT_OF_PERIOD_SENTINEL"):
            self.assertNotIn(marker.encode(), (self.reports / "monthly.json").read_bytes())
            self.assertNotIn(marker.encode(), page)
        self.assertEqual(self.snapshot(), before)

    def test_income_charts_and_details_share_accounting_rules_and_frozen_rows(self):
        def income(value, day, label, **fields):
            return purchase(value, kind="income", occurred_at=day, merchant=label, **fields)

        salary, bonus, *_ = self.record(
            income("100.10", "2026-10-01", "公司"), income("50.20", "2026-10-03", "项目"),
            income("999", "2026-10-01", "excluded", excluded_from_totals=True,
                   allocations=[dict(part="x", kind="neutral", cents=99900)]),
            income("500", "2026-10-02", "repayment", excluded_from_totals=True,
                   allocations=[dict(part="r", kind="neutral", cents=50000)]),
            purchase("9", kind="refund", occurred_at="2026-10-02"),
            income("9999", "2026-09-30", "outside"))
        summary = self.export("summary", "income.json")
        self.assertEqual(summary["totals"]["income"], 15030)
        self.assertEqual(summary["counts"], {"income": 2, "expense": 2, "refund": 1})
        details = self.export("transactions", "details.json")
        recognized = [(r["id"], r["merchant"], r["day"], part["cents"]) for r in details["rows"]
                      for part in r["allocations"] if part["kind"] == "income"]
        self.assertCountEqual(recognized, [(salary["id"], "公司", "2026-10-01", 10010),
                                           (bonus["id"], "项目", "2026-10-03", 5020)])
        # The workbench requests daily summary intervals for the chart.
        daily = [self.http("GET", f"query?view=summary&start=2026-10-0{day}&end=2026-10-0{day+1}")
                 ["data"]["totals"]["income"] for day in (1, 2, 3)]
        self.assertEqual(daily, [10010, 0, 5020])
        self.save("edit", dict(tx_id=salary["id"], amount="101"))
        self.assertEqual(json.loads((self.reports / "details.json").read_bytes())["data"], details)
        self.assertEqual(json.loads((self.reports / "income.json").read_bytes())["data"], summary)
        self.assertEqual(self.query("summary", *self.period)["totals"]["income"], 15120)

    def test_custom_composition_only_includes_requested_datasets(self):
        before = self.snapshot()
        data = self.export("summary", "selected.json", "--category", "交通")
        self.assertEqual((data["count"], data["totals"]["expense"]), (1, 965))
        self.assertNotIn("rows", data)
        for excluded in ("餐饮", "RAW_SENTINEL", "第二商户", "allocations"):
            self.assertNotIn(excluded, json.dumps(data, ensure_ascii=False))
        self.assertEqual(self.snapshot(), before)

    def test_untrusted_layout_cannot_inject_values_tools_or_markup(self):
        before = self.snapshot()
        for key, value in (("value", "999"), ("component", "HtmlArtifact"), ("action", "delete"),
                           ("ref", "__proto__"), ("layout", "ImportRows"), ("sql", "private")):
            with self.subTest(key=key):
                url = "query?" + urlencode({"view": "summary", key: value})
                rejected = self.http("GET", url, status=400)
                self.assertEqual(rejected["conflicts"], [{"code": "invalid_request"}])
                self.assertNotIn("data", rejected)
                self.assertFalse(rejected["saved"])
        self.assertFalse(self.reports.exists())
        self.assertEqual(self.snapshot(), before)

    def test_html_is_offline_and_escapes_source_strings(self):
        text = '示例 <b>金额</b> & "原文"'
        before_page = self.get("/app")[1]
        self.record(purchase("4", occurred_at="2026-10-04", merchant=text))
        headers, page = self.get("/app")
        self.assertEqual(before_page, page)
        self.assertNotIn(text.encode(), page)
        self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
        headers, raw = self.get("/api/query?view=transactions")
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(raw)["data"]["rows"][0]["merchant"], text)
        exported = self.export("transactions", "text.json")
        self.assertEqual(exported["rows"][0]["merchant"], text)

    def test_report_rejects_dangerous_suffix_without_creating_a_file(self):
        self.record(purchase("4", occurred_at="2026-10-04", merchant="<b>demo</b>"))
        before = self.snapshot()
        # Distinct basenames isolate the cases on case-insensitive filesystems.
        for index, suffix in enumerate((".htm", ".svg", ".js", ".html", ".HtMl")):
            with self.subTest(suffix=suffix):
                filename = f"untrusted-{index}{suffix}"
                code, out, err = self.invoke(["query", "--db", str(self.db), "--view", "transactions",
                                              "--report", filename], b"")
                self.assertFalse((self.reports / filename).exists(), "active-content filename was published")
                self.assertEqual(code, 2)
                self.assertFalse(out)
                self.assertFalse(json.loads(err)["saved"])
        self.assertEqual(self.snapshot(), before)

    def test_missing_assets_retains_same_projection_fallback(self):
        # A script-only copy has neither HTML assets nor a Node runtime on PATH.
        _, files = validate(ROOT)
        for rel in files:
            if rel.startswith("scripts/"):
                target = self.root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, target)
        self.assertFalse((self.root / "assets").exists())
        proc = subprocess.run(
            [sys.executable, "-IB", self.root / "scripts/ledger_tool.py", "query", "--view", "summary",
             "--db", self.db, *self.period], cwd=self.root, env=dict(self.env, PATH=str(self.root)),
            capture_output=True, timeout=5, check=True)
        self.assertEqual(json.loads(proc.stdout), self.cli("query", "--view", "summary", *self.period))
        self.assertEqual(json.loads(proc.stdout)["data"]["totals"]["expense"], 2200)
        self.assertNotIn(b"RAW_SENTINEL", proc.stdout)

    def test_archive_replays_exact_bytes_without_installed_renderer(self):
        # JSON exports are inert snapshots. They are neither authenticated backups
        # nor trusted inputs for restore, including after a manual alteration.
        self.export("summary", "original.json")
        target = self.reports / "original.json"
        original = target.read_bytes()
        self.record(purchase("100", occurred_at="2026-10-03"))
        self.assertEqual(self.query("summary", *self.period)["totals"]["expense"], 12200)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(json.loads(original)["data"]["totals"]["expense"], 2200)
        before = self.snapshot()
        other = self.root / "untrusted.db"
        for raw in (original, original + b"tampered"):
            self.cli("restore", "--stdin", db=other, stdin=raw, code=2)
            self.assertFalse(other.exists())
        self.assertEqual(self.snapshot(), before)

    def test_archive_keeps_custom_layout(self):
        # Persist the selected window, order and total independently of later queries.
        page = self.export("transactions", "page.json", "--offset", "1", "--limit", "1")
        self.assertEqual(page["total"], 2)
        self.assertEqual([row["id"] for row in page["rows"]], [self.rows[0]["id"]])
        self.assertNotIn("totals", page)
        self.assertEqual(self.query()["total"], 2)
        self.assertEqual(json.loads((self.reports / "page.json").read_bytes())["data"], page)

    def test_import_preview_and_errors_are_read_only_and_redacted(self):
        raw = ("occurred_at,amount,type,merchant,secret\n2026-10-01,12.35,expense,测试商户,PRIVATE_CELL\n"
               "2026-10-03,5,expense,新商户,PRIVATE_CELL\n").encode()
        before = self.snapshot()
        route = "parse?provider=normalized&format=csv"
        bad = self.http("POST", route, raw + b"bad,4,expense,wrong,PRIVATE_ERROR_CELL\n", status=400)
        self.assertEqual(bad["conflicts"], [{"code": "invalid_time", "row": 4}])
        self.assertNotIn("items", bad)
        parsed = self.http("POST", route, raw)
        plan = self.http("POST", "write", self.request("import", **parsed), status=400)
        self.assertEqual(plan["conflicts"], [dict(code="likely_duplicate", candidates=[self.rows[0]["id"]], row=2)])
        self.assertEqual([(r["row"], r["status"]) for r in plan["dispositions"]], [(2, "pending"), (3, "new")])
        self.assertIsNone(plan["result_hash"])
        self.assertFalse(plan["saved"])
        for value in (bad, parsed, plan):
            self.assertNotIn("PRIVATE", json.dumps(value))
        self.assertEqual(self.snapshot(), before)

    def test_agent_source_chooses_nested_layout_and_only_selected_data(self):
        self.save("budget", dict(month="2026-10", amount="25"),
                  dict(month="2026-10", category="餐饮", amount="10"))
        budget = self.export("budget", "budget.json")
        self.assertEqual({r["category"]: (r["limit"], r["spent"], r["remaining"]) for r in budget["rows"]},
                         {"": (2500, 2200, 300), "餐饮": (1000, 1235, -235)})
        self.assertNotIn("RAW_SENTINEL", json.dumps(budget))
        self.assertNotIn("transactions", budget)
        self.assertNotIn("settings", budget)
        empty = self.http("GET", "query?view=summary&start=2026-11-01")["data"]
        self.assertEqual((empty["count"], empty["totals"]["expense"]), (0, 0))

    def test_agent_source_errors_are_structured_and_no_node_is_explicit(self):
        before = self.snapshot()
        for key in ("--openui", "--html", "--layout"):
            proc = subprocess.run(
                [sys.executable, "-IB", self.scripts / "ledger_tool.py", "query", "--db", self.db,
                 "--view", "summary", key, "PRIVATE_INPUT", "--report", "unexpected.json"],
                cwd=self.root, env=dict(self.env, PATH=str(self.root)), capture_output=True, timeout=5)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)["conflicts"], [{"code": "invalid_request"}])
            self.assertFalse(proc.stdout)
            self.assertNotIn(b"PRIVATE_INPUT", proc.stderr)
        self.assertFalse(self.reports.exists())
        self.assertEqual(self.snapshot(), before)

    def test_authored_archive_freezes_source_and_bundle(self):
        self.export("summary", "frozen.json")
        target = self.reports / "frozen.json"
        self.assertEqual(stat.S_IMODE(self.reports.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        original = target.read_bytes()
        self.cli("report", "compose", "--output", str(target), "--replace", code=2)
        self.cli("query", "--view", "transactions", "--report", "frozen.json", code=2)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(list(self.reports.iterdir()), [target])

    def test_view_json_archive_keeps_agent_source_when_rendered_later(self):
        # Explicitly exported notes remain data. Neither a later edit nor a
        # request to render an archive can publish a page from that content.
        self.export("transactions", "view.json")
        self.save("edit", dict(tx_id=self.rows[0]["id"], note="corrected"))
        target = self.reports / "view.json"
        frozen = json.loads(target.read_bytes())
        self.assertEqual(frozen["revision"], self.revision - 1)
        self.assertEqual(frozen["data"]["rows"][1]["note"], "RAW_SENTINEL")
        self.assertEqual(self.query()["rows"][1]["note"], "corrected")
        for path in ("/app/view.json", "/reports/view.json", "/api/reports/view.json"):
            self.get(path, 404)
        self.assertNotIn(b"RAW_SENTINEL", self.get("/app")[1])
        self.assertEqual(list(self.reports.iterdir()), [target])

    def test_html_receives_only_selected_data_and_is_archived_with_source(self):
        before = self.snapshot()
        target = self.root / "source.txt"
        target.write_text("PRIVATE_SOURCE")
        self.cli("report", "compose", "--html", str(target), "--refs", "totals.expense", "--archive", code=2)
        self.http("GET", "query?view=summary&report=external.json", status=400)
        self.assertFalse(self.reports.exists())
        self.export("summary", "facts.json")
        self.assertEqual([p.name for p in self.reports.iterdir()], ["facts.json"])
        facts = (self.reports / "facts.json").read_bytes()
        self.assertEqual(json.loads(facts)["data"]["totals"]["expense"], 2200)
        for forbidden in (b"PRIVATE_SOURCE", b"RAW_SENTINEL", b"<script", b"html_source", b"merchant"):
            self.assertNotIn(forbidden, facts)
        self.assertEqual(target.read_text(), "PRIVATE_SOURCE")
        self.assertEqual(self.snapshot(), before)

    def test_html_rejects_external_resources_and_authority_channels(self):
        before = self.snapshot()
        headers, html = self.get("/app")
        policy = {part.strip() for part in headers["Content-Security-Policy"].split(";")}
        self.assertTrue({"default-src 'none'", "script-src 'self'", "connect-src 'self'",
                         "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'"} <= policy)
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertCountEqual(re.findall(rb'(?:src|href)="([^"]*)"', html),
                              [b"/app/workbench.css", b"/app/workbench.js"])
        self.assertNotRegex(html, rb"<(?:iframe|base|form)\b|\bonclick=|http-equiv=")
        self.http("GET", "query?view=summary", status=403, Origin="http://localhost:1")
        self.http("POST", "report/compose", {"refs": ["profile_document"]}, status=404)
        self.assertEqual(self.snapshot(), before)

    def test_source_renderer_asset_integrity(self):
        _, included = validate(ROOT)
        manifest = json.loads((ROOT / "assets/openui/build.json").read_bytes())
        lock = json.loads((ROOT / "frontend/openui/package-lock.json").read_bytes())
        for name in ("react", "react-dom", "scheduler"):
            self.assertEqual(manifest["dependencies"][name], lock["packages"]["node_modules/" + name]["version"])
        for name, mime in (("workbench.js", "text/javascript"), ("workbench.css", "text/css")):
            headers, content = self.get("/app/" + name)
            self.assertEqual(headers.get_content_type(), mime)
            self.assertEqual(hashlib.sha256(content).hexdigest(), manifest["sha256"][name])
            self.assertIn("assets/openui/" + name, included)
        for name in ("renderer.js", "renderer.css", "validate.cjs", "catalog.json", "generation.json"):
            self.assertNotIn("assets/openui/" + name, included)
            self.get("/app/" + name, 404)
        self.assertFalse(any("generative_ui" in p or "ui_generation" in p for p in included))


class PortablePresentationTest(LedgerCase):
    """Check the distributable independently of the loopback fixture.

    The fixed workbench is the only shipped UI. Save projections as immutable
    JSON under the dedicated report root. No agent markup or renderer discovery.
    """

    def test_fixed_assets_are_discoverable_without_changing_the_book(self):
        from ledger_server import WORKBENCH_ASSETS, WORKBENCH_HTML
        before = self.snapshot()
        for url, (name, _) in WORKBENCH_ASSETS.items():
            self.assertIn(url, WORKBENCH_HTML)
            self.assertTrue((ROOT / "assets/openui" / name).is_file())
        self.cli("context", "--task", "report", code=2)
        self.assertEqual(self.snapshot(), before)

    def test_cli_write_output_and_reject_overwriting(self):
        folder = self.root / "reports"
        folder.mkdir(mode=0o700)
        args = ("query", "--view", "summary", "--report", "report.json")
        result = self.cli(*args)
        self.record(purchase())
        self.cli(*args, code=2)
        self.assertEqual(json.loads((folder / "report.json").read_bytes()), result)
        self.cli(*args[:-1], "../other.json", code=2)
        self.assertFalse((self.root / "other.json").exists())

    def test_cli_freezes_selected_data_and_refuses_generated_html_or_replacement(self):
        folder = self.root / "reports"
        folder.mkdir(mode=0o700)
        self.record(purchase("12.35", note="PRIVATE_SENTINEL"), purchase("9.65"))
        original = self.cli("query", "--view", "summary", "--report", "frozen.json")
        self.assertEqual(original["data"]["totals"]["expense"], 2200)
        self.assertNotIn("PRIVATE_SENTINEL", json.dumps(original))
        self.record(purchase("1"))
        self.assertEqual(self.query("summary")["totals"]["expense"], 2300)
        before = self.snapshot()
        for action in ("compose", "validate", "data"):
            self.cli("report", action, "--output", str(folder / "frozen.json"), "--replace", code=2)
        self.assertEqual(json.loads((folder / "frozen.json").read_bytes()), original)
        self.assertEqual(before, self.snapshot())

    def test_generation_spec_is_retired_even_without_a_ledger(self):
        self.cli("report", "ui-spec", db=False, code=2)

    def test_asset_integrity_and_packaging(self):
        from package_skill import validate
        _, included = validate(ROOT)
        self.assertIn("assets/openui/workbench.js", included)
        self.assertIn("assets/openui/workbench.css", included)
        self.assertNotIn("assets/openui/renderer.js", included)
        self.assertIn("assets/openui/THIRD_PARTY_LICENSES.txt", included)
        self.assertFalse(any("node_modules" in p or p.startswith("frontend/") for p in included))


if __name__ == "__main__":
    unittest.main()
