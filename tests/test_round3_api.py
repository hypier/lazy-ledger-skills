"""Exercise the shared write/query contract through CLI and local HTTP.

Legacy per-action routes, profile tokens, separate snapshots, and open-ended
requests retired. The book + revision + operation ID and reviewed result bind
each commit. Conflicts in a kernel receipt are distinct from malformed requests.
"""
import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock, patch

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


class BusinessTest(LedgerCase):
    def test_one_load_minimal_receipt_and_read_path(self):
        from ledger_core import db
        req = self.confirmed(self.request("record", purchase("5")))
        with patch.object(db, "connect", wraps=db.connect) as connect:
            receipt = self.commit(req)
            connect.assert_called_once()
        self.assertTrue({"changes", "inverse", "profile", "path"}.isdisjoint(receipt))
        self.assertEqual(self.query("summary")["totals"]["expense"], 500)
        self.cli("summary", "--json", code=2)

    def test_cli_stdin_retry_duplicate_and_read_only_errors(self):
        req = self.confirmed(self.request("record", purchase()))
        self.commit(req)
        self.assertTrue(self.write(req)["replayed"])
        self.reject(self.request("record", purchase()), "likely_duplicate")
        for raw in (b'{"mode":"direct","mode":"preview"}', b"[]", b"PRIVATE"):
            error = self.cli("write", "--stdin", stdin=raw, code=2)
            self.assertNotIn("PRIVATE", json.dumps(error))
        self.assertEqual(self.query()["total"], 1)

    def test_concurrent_guard_stale_context_and_request_replay(self):
        from ledger_core.adapters import commands
        requests = [self.confirmed(self.request("record", purchase(v))) for v in ("1", "2")]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda req: commands.write_request(self.db, req), requests))
        self.assertEqual(sum(r["saved"] for r in results), 1)
        winner = next(i for i, r in enumerate(results) if r["saved"])
        self.assertEqual(results[1 - winner]["conflicts"][0]["code"], "stale_revision")
        self.assertTrue(self.write(requests[winner])["replayed"])
        self.assertEqual(self.query()["total"], 1)

    def test_single_commit_mixed_batch_and_atomic_failures(self):
        rows = [purchase("8"), purchase("12", kind="income")]
        self.reject(self.request("record", *rows, purchase(None)), "invalid_amount")
        self.assertEqual(self.query()["total"], 0)
        self.record(*rows)
        self.assertEqual(self.revision, 1)
        self.assertEqual(self.query("summary")["totals"]["net"], 400)

    def test_partial_and_resume_replaced_by_whole_batch_and_undo(self):
        req = self.request("record", purchase("8"), purchase("12"), purchase(None))
        self.assertEqual(self.reject(req)["row"], 3)
        self.reject(dict(req, save_clear=True))
        req["items"][2]["amount"] = "9"
        saved = self.commit(self.confirmed(req))
        self.assertEqual(len(saved["rows"]), 3)
        self.save("undo", target_op_id=saved["op_id"])
        self.assertEqual(self.query()["total"], 0)

    def test_confirmed_rules_apply_only_when_lacking_explicit_facts(self):
        self.save("account", account())
        self.save("rule", dict(match_key="Example", fixed_cents=500, category="Tea", account_id="H", confirm=True))
        item = purchase()
        del item["amount"]
        inferred, explicit = self.record(item, purchase("23", category="Coffee", account_id=None))
        self.assertEqual((inferred["cents"], inferred["category"], inferred["account_id"]), (500, "Tea", "H"))
        self.assertEqual((explicit["cents"], explicit["category"], explicit["account_id"]), (2300, "Coffee", None))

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

    def test_external_mutation_after_rule_selection_aborts_before_commit(self):
        self.save("rule", dict(match_key="Example", category="Old", confirm=True))
        req = self.confirmed(self.request("record", purchase()))
        self.save("rule", dict(match_key="Example", category="New", confirm=True))
        self.reject(req, "stale_revision")

    def test_import_ambiguous_cross_source_link_preserves_evidence(self):
        original, = self.record(purchase("5", merchant="Bus", occurred_at="2032-11-03",
                                         refs=[dict(namespace="wechat", ref="a")]))
        req = self.request("import", **self.parse())
        req["items"][0]["refs"].append(dict(namespace="bank/demo", ref="b"))
        self.assertEqual(self.reject(req, "likely_duplicate")["candidates"], [original["id"]])
        req["items"][0]["link_to"] = original["id"]
        self.commit(self.confirmed(req))
        row, = self.query()["rows"]
        self.assertEqual({r["ref"] for r in row["refs"]}, {"a", "b", str(req["items"][0]["row"])})

    def test_failed_synchronous_backup_retries_without_duplicate(self):
        req = self.confirmed(self.request("record", purchase()))
        self.commit(req)
        from ledger_core import backup
        with patch.object(backup, "backup", side_effect=OSError("synthetic")):
            self.cli("backup", code=2)
        self.assertTrue(self.write(req)["replayed"])
        self.assertEqual(json.loads(self.snapshot())["counts"]["transactions"], 1)

    def test_linked_refund_requires_coordinated_edit(self):
        row, = self.record(purchase())
        self.record(purchase("1", kind="refund", original_id=row["id"], occurred_at="2032-11-02",
                             allocations=[dict(kind="refund", part="r", cents=100,
                                               parent_tx=row["id"], parent_part="1")]))
        self.reject(self.request("edit", dict(tx_id=row["id"], amount="1")), "refund_exists")
        self.reject(self.request("delete", tx_id=row["id"]), "refund_exists")
        self.assertEqual(self.query()["total"], 2)

    def test_source_preview_reconciliation_import_and_duplicate(self):
        parsed = self.parse()
        self.reject(self.request("import", **(parsed | {"controls": {"count": 2}})), "control_mismatch")
        saved = self.save("import", **parsed)
        self.assertEqual(saved["file_hash"], parsed["file_hash"])
        again = self.write(self.request("import", **parsed))
        self.assertEqual(again["dispositions"][0]["status"], "existing")
        self.assertEqual(self.query()["total"], 1)

    def test_lost_receipt_survives_restart_in_order(self):
        req = self.confirmed(self.request("record", purchase()))
        self.commit(req)
        self.record(purchase("10", kind="income"))
        target = self.root / "restart.db"
        self.cli("restore", "--stdin", stdin=self.snapshot(), db=target)
        retry = self.write(req, db=target)
        self.assertEqual((retry["revision"], retry["current_revision"], retry["replayed"]), (1, 2, True))
        self.assertEqual(self.query(db=target)["total"], 2)


class RoutesTest(Fixture):
    def test_no_unguarded_routes_and_budget_retry_is_bound_to_book(self):
        for method, routes in (("POST", ("budgets", "workbench/budgets", "workbench/transactions", "transactions",
                                         "accounts", "categories", "rules", "habits", "bills", "record")),
                               ("PATCH", ("accounts/a", "transactions/a", "workbench/transactions/a",
                                          "categories/a", "habits/a")),
                               ("DELETE", ("budgets/a", "rules/a", "habits/a"))):
            for route in routes:
                self.http(method, route, {"amount": 1}, 404)
        req = self.request("budget", dict(month="2032-11", amount="300"))
        confirmed, saved = self.http_save(req)
        self.assertTrue(self.http("POST", "write", confirmed)["replayed"])
        other = self.http("POST", "write", dict(confirmed, book_id="other"), 400)
        self.assertFalse(other["saved"])
        self.assertEqual(other["conflicts"], [{"code": "invalid_request"}])
        self.assertEqual(self.http("GET", "session")["revision"], saved["revision"])
        self.http_save(self.request("budget", dict(month="2032-11", category="", delete=True, confirm=True)))
        self.assertEqual(self.query("budget")["total"], 0)

    def test_old_views_are_closed_and_new_views_need_no_sync(self):
        before = self.snapshot()
        for route in ("workbench", "group", "checkup", "month-check", "summary"):
            self.http("GET", route, status=404)
        for view in ("accounts", "transactions", "work_funds", "reconcile", "summary", "budget", "members"):
            self.assertEqual(self.http("GET", "query?view=" + view)["data"], self.query(view))
        self.assertEqual(before, self.snapshot())

    def test_cancelled_page_read_closes_the_connection(self):
        handler = Mock()
        handler.close_connection = False
        handler.wfile.write.side_effect = BrokenPipeError()
        ledger_server._send(handler, 200, {"read_only": True})
        self.assertTrue(handler.close_connection)

    def test_both_delete_routes_fail_closed_and_undo_replays(self):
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

    def test_record_and_edit_share_version_guards_without_resume(self):
        self.http("POST", "record/resume", {}, 404)
        req = self.request("record", purchase("12"))
        _, saved = self.http_save(req)
        edit = self.request("edit", dict(tx_id=saved["rows"][0]["id"], amount="10"))
        stale = self.http("POST", "write", dict(edit, expected_revision=0), 400)
        self.assertFalse(stale["saved"])
        self.assertIsNone(stale["result_hash"])
        self.assertEqual(stale["conflicts"][0]["code"], "stale_revision")
        confirmed, _ = self.http_save(edit)
        self.assertTrue(self.write(confirmed)["replayed"])
        self.assertEqual(self.query("summary")["totals"]["expense"], 1000)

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

    def test_read_contract_and_legacy_summary(self):
        self.http("GET", "summary?month=2032-11", status=400)
        self.http("GET", "query?view=summary", status=403, Host="invalid")
        self.http("GET", "query?view=summary", status=403, Origin="http://localhost:1")
        self.http("GET", "query?view=summary&sql=select", status=400)
        self.assertEqual(self.http("GET", "session")["book_id"], "demo")
        self.assertEqual(self.http("GET", "query?view=summary")["data"], self.query("summary"))

    def test_live_read_guards_and_filtered_summary_use_one_load_without_writes(self):
        from ledger_core import db
        self.record(purchase("7", category="Ride"), purchase("3", category="Food"))
        before = self.snapshot()
        for field in ("path", "db", "file", "ledger", "view"):
            self.http("GET", "query?view=transactions&" + field + "=other", status=400)
        with patch.object(db, "connect", wraps=db.connect) as connect:
            summary = self.http("GET", "query?view=summary&category=Ride")
            connect.assert_called_once_with(self.db, readonly=True)
        self.assertEqual(summary["data"]["totals"]["expense"], 700)
        self.assertEqual(before, self.snapshot())

    def test_real_accounts_and_prior_year_periods(self):
        self.save("account", account(), account("W", role="work", opening_cents=1000))
        self.record(purchase("3", occurred_at="2031-11-02", account_id="H"), purchase("7", account_id="H"))
        accounts = self.http("GET", "query?view=accounts")["data"]
        self.assertEqual(accounts["totals"]["net_assets"], -1000)
        for year, expected in ((2030, 0), (2031, 300), (2032, 700)):
            result = self.http("GET", f"query?view=summary&start={year}-11-01&end={year}-12-01")
            self.assertEqual(result["data"]["totals"]["expense"], expected)
