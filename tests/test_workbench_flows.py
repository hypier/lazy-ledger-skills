"""The fixed workbench uses /query, /parse and /write on an explicit SQLite book.

Keep the original flow names for traceability. The former save-clear and resume
commands have no pending store. Complete the batch and review it again, or
choose an explicit skip on the particular import row.
"""
from urllib.parse import urlencode

from sqlite_entry_case import purchase
from test_round3_api import Fixture


class WorkbenchFlowsTest(Fixture):
    def setUp(self):
        super().setUp()
        self.rows = self.record(*(
            purchase(amount, occurred_at=day, category="交通", merchant=f"出租车{i}")
            for i, (day, amount) in enumerate([("2025-04-20", "75"), ("2025-05-01", "15"), ("2025-05-02", "20")])
        ))

    def test_view_uses_all_ids_and_checks_origin_and_period(self):
        before = self.snapshot()
        period = urlencode(dict(start="2025-05-01", end="2025-06-01", category="交通"))
        items = "query?view=transactions&" + period
        totals = "query?view=summary&" + period
        detail = self.http("GET", items)
        self.assertEqual(detail["revision"], self.revision)
        self.assertEqual(detail["data"]["total"], 2)
        self.assertEqual({r["id"]: r["cents"] for r in detail["data"]["rows"]},
                         {self.rows[1]["id"]: 1500, self.rows[2]["id"]: 2000})
        summary = self.http("GET", totals)["data"]
        self.assertEqual((summary["count"], summary["totals"]["expense"]), (2, 3500))
        self.assertEqual(self.http("GET", "query?view=summary&start=2025-05-03&end=2025-06-01")
                         ["data"]["totals"]["expense"], 0)
        # ID selection is now local to the page. Unknown or repeated filters
        # must never be silently ignored and broaden a report.
        for extra in ("month=all", "include=a&exclude=a", "merchant=test", "start=2025-04-01"):
            self.http("GET", items + "&" + extra, status=400)
        self.http("GET", "query?view=summary&start=2025-05-01&end=2025-05-01", status=400)
        for path in (items, totals):
            self.http("GET", path, status=403, Origin="http://localhost:9999")
        for route in ("workbench/group", "workbench/month-check"):
            self.http("GET", route, status=404)
        self.assertEqual(self.snapshot(), before)

    def test_partial_writes_are_opt_in_versioned_and_never_allow_overrides(self):
        before = self.snapshot()
        first = purchase("18", occurred_at="2025-07-12")
        missing = purchase(None, occurred_at="2025-07-12", merchant="待补")
        base = self.request("record", first, missing)
        result = self.http("POST", "write", base, status=400)
        self.assertEqual(result["conflicts"], [{"code": "invalid_amount", "row": 2}])
        self.assertFalse(result["saved"])
        self.assertIsNone(result["result_hash"])
        for route in ("workbench/preview", "workbench/transactions", "record/resume"):
            self.http("POST", route, base, status=404)
        complete = dict(base, items=[first, dict(missing, amount="17")])
        for fields in ({"save_clear": "true"}, {"save_clear": True}, {"amount": 15}, {"allow_duplicate": True},
                       {"context_token": ""}, {"text": "重复15"}, {"resume_operation": base["op_id"]}):
            self.http("POST", "write", dict(complete, **fields), status=400)
        for answer in ({"skip": 1}, {"skip": False}, {"amount": True}, {"skip": True, "amount": "17"},
                       {"line": True, "amount": "17"}, {"answers": [{"line": 2, "amount": "17"}]}):
            invalid = dict(complete, items=[first, dict(complete["items"][1], **answer)])
            self.http("POST", "write", invalid, status=400)
        confirmed = self.confirmed(complete)
        for changes, code in ((dict(expected_revision=0), "stale_revision"),
                              (dict(items=[first, dict(missing, amount="16")]), "result_mismatch")):
            error = self.http("POST", "write", dict(confirmed, **changes), status=400)
            self.assertEqual(error["conflicts"][0]["code"], code)
        self.assertEqual(self.snapshot(), before)
        _, saved = self.http_save(complete)
        self.assertEqual([row["cents"] for row in saved["rows"]], [1800, 1700])
        after = self.snapshot()
        self.assertTrue(self.http("POST", "write", confirmed)["replayed"])
        self.assertEqual(self.http("GET", "query?view=transactions&start=2025-07-01")["data"]["total"], 2)
        self.assertEqual(self.snapshot(), after)

    def test_duplicate_resume_rolls_back_a_parallel_skip(self):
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
