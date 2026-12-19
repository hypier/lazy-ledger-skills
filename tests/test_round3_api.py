"""Check the local SQLite web app against the same ledger as the CLI."""
import json
import re
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

from sqlite_entry_case import LedgerCase, STATEMENT, account, purchase
import ledger_server


class Fixture(LedgerCase):
    def setUp(self):
        super().setUp()
        server = ThreadingHTTPServer(("127.0.0.1", 0), ledger_server.make_handler(self.db))
        self.port = server.server_port
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)

    def http(self, method, route, body=None, status=200, **headers):
        binary = isinstance(body, bytes)
        headers.setdefault("Origin", f"http://127.0.0.1:{self.port}")
        headers.setdefault("Content-Type", "application/octet-stream" if binary else "application/json")
        if not binary and body is not None:
            body = json.dumps(body).encode()
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, "/api/" + route, body=body, headers=headers)
            response = conn.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, status, (route, payload))
            return payload
        finally:
            conn.close()

    def http_save(self, req):
        preview = self.http("POST", "write", req)
        self.assertEqual(preview, self.write(req))
        self.assertFalse(preview["saved"])
        confirmed = dict(req, mode="confirm", dry_run=False, confirm=True, result_hash=preview["result_hash"])
        saved = self.http("POST", "write", confirmed)
        self.assertTrue(saved["saved"], saved)
        self.assertEqual(saved["revision"], self.revision + 1)
        self.assertEqual(saved["rows"], preview["rows"])
        self.revision = saved["revision"]
        return confirmed, saved


class RoutesTest(Fixture):
    def test_budget_retry_is_bound_to_book(self):
        req = self.request("budget", dict(month="2032-11", amount="300"))
        confirmed, saved = self.http_save(req)
        self.assertTrue(self.http("POST", "write", confirmed)["replayed"])
        other = self.http("POST", "write", dict(confirmed, book_id="other"), 400)
        self.assertFalse(other["saved"])
        self.assertEqual(other["conflicts"], [{"code": "invalid_request"}])
        self.assertEqual(self.http("GET", "session")["revision"], saved["revision"])
        self.http_save(self.request("budget", dict(month="2032-11", category="", delete=True, confirm=True)))
        self.assertEqual(self.query("budget")["total"], 0)

    def test_deleting_and_undoing_an_entry_is_retryable(self):
        item = purchase(refs=[dict(namespace="wechat", ref="demo-1")])
        row, = self.record(item)
        req = self.request("delete", tx_id=row["id"])
        for prefix in ("transactions/", "workbench/transactions/"):
            self.http("DELETE", prefix + row["id"], req, 404)
        self.http("POST", "write", req, 403, Origin="http://localhost:1")
        self.http("POST", "write", dict(req, mode="direct", dry_run=False), 400)
        confirmed, deleted = self.http_save(req)
        self.assertTrue(self.http("POST", "write", confirmed)["replayed"])
        self.assertEqual(self.query()["total"], 0)
        self.reject(self.request("record", purchase()), "likely_duplicate")
        self.reject(self.request("record", item), "deleted_match")
        undo, _ = self.http_save(self.request("undo", target_op_id=deleted["op_id"]))
        self.assertTrue(self.http("POST", "write", undo)["replayed"])
        self.assertEqual(self.query()["rows"][0]["id"], row["id"])

    def test_import_and_rule_permissions(self):
        rule = self.request("rule", dict(match_key="Tea", fixed_cents=300))
        self.http("POST", "write", rule, 400)
        rule["items"][0]["confirm"] = True
        self.http_save(rule)
        self.http("POST", "parse?provider=normalized&format=tsv&filename=other", STATEMENT, 400)
        parsed = self.http("POST", "parse?provider=normalized&format=tsv", STATEMENT)
        self.assertEqual(self.parse(), {k: parsed[k] for k in ("items", "file_hash", "controls")})
        self.http_save(self.request("import", **self.parse()))
        self.assertEqual(self.query()["total"], 1)

    def test_real_accounts_and_prior_year_periods(self):
        self.save("account", account(), account("W", role="work", opening_cents=1000))
        self.record(purchase("3", occurred_at="2031-11-02", account_id="H"), purchase("7", account_id="H"))
        accounts = self.http("GET", "query?view=accounts")["data"]
        self.assertEqual(accounts["totals"]["net_assets"], -1000)
        for year, expected in ((2030, 0), (2031, 300), (2032, 700)):
            result = self.http("GET", f"query?view=summary&start={year}-11-01&end={year}-12-01")
            self.assertEqual(result["data"]["totals"]["expense"], expected)

    def test_serve_rejects_non_localhost(self):
        for host in ("0.0.0.0", "::", "192.0.2.1"):
            with self.subTest(host=host), self.assertRaises(ValueError) as failure:
                ledger_server.run_server(self.db, host=host, port=0, block=False)
            self.assertEqual(failure.exception.args, ("unsafe_path", {}))

    def test_duplicate_blocks_the_batch_until_linked(self):
        # A real source row can be skipped. A different unresolved row must
        # prevent saving even the clear rows or consuming the operation ID.
        raw = (b"occurred_at,type,amount,merchant\n2025-06-05,expense,12,A\n"
               b"2025-06-05,expense,18,B\n2025-06-05,expense,21,C\n")
        existing, = self.record(purchase("18", occurred_at="2025-06-05", merchant="B"))
        before = self.snapshot()
        parsed = self.http("POST", "parse?provider=normalized&format=csv", raw)
        req = self.request("import", **parsed)
        req["items"][2]["skip"] = True
        conflict = self.http("POST", "write", req, status=400)
        self.assertEqual(conflict["conflicts"], [dict(code="likely_duplicate", row=3, candidates=[existing["id"]])])
        self.assertEqual([(r["row"], r["status"]) for r in conflict["dispositions"]],
                         [(2, "new"), (3, "pending"), (4, "skipped")])
        self.assertFalse(conflict["saved"])
        self.assertIsNone(conflict["result_hash"])
        self.assertEqual(self.snapshot(), before)
        req["items"][1]["link_to"] = existing["id"]
        confirmed, saved = self.http_save(req)
        self.assertEqual([r["status"] for r in saved["dispositions"]], ["new", "link", "skipped"])
        self.assertEqual(saved["dispositions"][1]["id"], existing["id"])
        self.assertTrue(self.http("POST", "write", confirmed)["replayed"])
        rows = self.http("GET", "query?view=transactions&start=2025-06-05")["data"]["rows"]
        self.assertEqual(sorted(r["cents"] for r in rows), [1200, 1800])


class PreviewTest(Fixture):
    def read_page(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/app")
            response = conn.getresponse()
            body = response.read()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return body, response.headers
        finally:
            conn.close()

    def test_invalid_input_can_be_fixed_before_saving(self):
        before = self.snapshot()
        req = self.request("record", purchase())
        original = self.http("POST", "write", req)
        self.assertEqual(self.http("POST", "write", req), original)
        error = self.http("POST", "write", dict(req, items=[purchase("broken")]), status=400)
        self.assertEqual(error["conflicts"][0]["code"], "invalid_amount")
        repaired = self.http("POST", "write", dict(req, items=[purchase("4")]))
        self.assertEqual(repaired["revision"], 0)
        self.assertNotEqual(repaired["result_hash"], original["result_hash"])
        self.assertEqual(repaired["conflicts"], [])
        self.assertEqual(self.snapshot(), before)

    def test_app_never_executes_merchant_text(self):
        merchant = '<script src="/untrusted.js"></script>'
        self.record(purchase(merchant=merchant))
        page, headers = self.read_page()
        policy = {part.strip() for part in headers["Content-Security-Policy"].split(";")}
        self.assertTrue({"default-src 'none'", "script-src 'self'", "connect-src 'self'",
                         "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'"} <= policy)
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertCountEqual(re.findall(rb'(?:src|href)="([^"]*)"', page),
                              [b"/app/workbench.css", b"/app/workbench.js"])
        self.assertNotRegex(page, rb"<(?:iframe|base|form)\b|\bonclick=|http-equiv=")
        self.assertIn(b'src="/app/workbench.js"', page)
        self.assertNotIn(merchant.encode(), page)
        self.assertEqual(self.query()["rows"][0]["merchant"], merchant)
        self.http("POST", "write", self.request("record", purchase(html=merchant)), status=400)
        self.assertEqual(self.read_page()[0], page)

    def test_http_serves_only_capability_scoped_preview_and_diagnostics(self):
        page, headers = self.read_page()
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.http("GET", "session")["book_id"], "demo")
        for headers in ({"Host": "attacker.invalid"}, {"Origin": "https://attacker.invalid"},
                        {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.http("GET", "session", status=403, **headers)["error"], "forbidden_origin")
        for route in ("../../book.sqlite", "ledger", "status", "sql", "report"):
            self.assertEqual(self.http("GET", route, status=404)["error"], "not_found")
        self.http("POST", "session", {}, status=404)
        self.http("POST", "write", {}, status=400)
        self.assertEqual(self.http("GET", "session")["revision"], 0)
        self.assertEqual(self.read_page()[0], page)

    def test_report_matches_detail_without_exposing_private_notes(self):
        self.record(purchase("12.35", note="PRIVATE_NOTE"), purchase("9.65"),
                    purchase("50", occurred_at="2032-12-01", merchant="OUT_OF_PERIOD"))
        period = ("--start", "2032-11-01", "--end", "2032-12-01")
        report = self.cli("query", "--view", "summary", *period, "--report", "month.json")
        rows = self.query("transactions", *period)["rows"]
        self.assertEqual(sum(row["cents"] for row in rows), 2200)
        self.assertEqual(report["data"]["totals"]["expense"], 2200)
        data = (self.root / "reports/month.json").read_bytes()
        self.assertEqual(json.loads(data), report)
        self.assertNotIn(b"PRIVATE_NOTE", data)
        self.assertNotIn(b"OUT_OF_PERIOD", data)
