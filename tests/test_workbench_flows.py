"""Exercise the local workbench HTTP boundary with an isolated synthetic book."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread
import unittest
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ledger_core.storage import repository
from ledger_server import make_handler


class WorkbenchFlowsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = Path(folder.name) / "fixture.json"
        ledger = repository.load(self.book)
        for i, (day, amount) in enumerate([("2025-04-20", 75), ("2025-05-01", 15), ("2025-05-02", 20)]):
            ledger["transactions"].append({
                "id": f"row-{i}", "occurred_at": day, "type": "expense", "amount": amount,
                "currency": "CNY", "category": "交通", "merchant": f"出租车{i}", "tags": ["出差"],
            })
        repository.save(self.book, ledger)
        handler = make_handler(self.book)
        handler.log_message = lambda *args: None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)

    def request(self, path="", data=None, expected=200, origin=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            headers = {"Content-Type": "application/json"}
            if origin:
                headers["Origin"] = origin
            body = None if data is None else json.dumps(data).encode()
            connection.request("GET" if data is None else "POST", "/api/workbench" + path, body, headers)
            response = connection.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, expected, payload)
            return payload
        finally:
            connection.close()

    def version(self, op):
        view = self.request()
        return {"operation_id": op, "expected_revision": view["revision"], "context_token": view["write_token"]}

    def test_view_uses_all_ids_and_checks_origin_and_period(self):
        before = self.book.read_bytes()
        params = urlencode({"month": "2025-05", "include": ["row-1", "row-2"]}, doseq=True)
        group = self.request("/group?" + params)
        self.assertEqual(group["personal_spending"], 35)
        self.assertEqual(len(group["confirmed"]), 2)
        params = urlencode({"month": "2025-05", "exclude": ["row-1", "row-2"]}, doseq=True)
        self.assertEqual(self.request("/month-check?" + params)["totals"]["expense"], 0)
        self.assertEqual(self.request("/group?" + params + "&merchant=test")["confirmed"], [])
        self.request("/group?month=2025-05&start=2025-05-01", expected=400)
        self.request("/group?include=row-1&exclude=row-1", expected=400)
        self.request("/month-check?month=all", expected=400)
        for path in ("/month-check?month=2025-05", "/group"):
            self.request(path, expected=403, origin="http://localhost:9999")
        self.assertEqual(self.book.read_bytes(), before)

    def test_partial_writes_are_opt_in_versioned_and_never_allow_overrides(self):
        before = self.book.read_bytes()
        text = "2025-07-12 午饭18，咖啡忘了多少钱"
        base = {**self.version("first"), "text": text}
        self.assertTrue(self.request("/preview", {"text": text})["can_save_clear"])
        self.request("/transactions", base, 400)
        for fields in ({"save_clear": "true"}, {"save_clear": True, "amount": 15},
                       {"save_clear": True, "allow_duplicate": True}, {"save_clear": True, "context_token": ""},
                       {"save_clear": True, "text": "分摊午饭18，咖啡忘了多少钱"}):
            self.request("/transactions", {**base, **fields}, 400)
        self.assertEqual(self.book.read_bytes(), before)
        request = {**base, "save_clear": True}
        first = self.request("/transactions", request)
        saved = self.book.read_bytes()
        self.assertEqual([row["line"] for row in first["pending"]], [2])
        self.assertTrue(self.request("/transactions", request)["replayed"])
        follow = {**self.version("next"), "resume_operation": "first"}
        for answer in ({"line": 2, "skip": 1}, {"line": 2, "skip": False},
                       {"line": 2, "amount": True}, {"line": 2, "amount": 18, "skip": True},
                       {"line": True, "amount": 18}, {"line": 2, "amount": 8, "category": "交通"}):
            self.request("/transactions", {**follow, "answers": [answer]}, 400)
        reply = {**follow, "answers": [{"line": 2, "amount": 17}]}
        self.request("/transactions", {**reply, "text": "重复15"}, 400)
        self.request("/transactions", {**reply, "allow_duplicate": True}, 400)
        self.request("/transactions", {**reply, "context_token": "stale"}, 409)
        self.assertEqual(self.book.read_bytes(), saved)
        self.assertEqual(self.request("/transactions", reply)["count"], 1)
        saved = self.book.read_bytes()
        self.assertTrue(self.request("/transactions", reply)["replayed"])
        self.request("/transactions", {**reply, **self.version("repeated-answer")}, 400)
        self.assertEqual(self.book.read_bytes(), saved)
        self.assertFalse(self.request()["pending_entries"])

    def test_duplicate_resume_rolls_back_a_parallel_skip(self):
        first = {**self.version("first"), "save_clear": True,
                 "text": "2025-06-05 早餐12，测试茶店忘了多少钱，午饭忘了多少钱"}
        self.request("/transactions", first)
        self.request("/transactions", {**self.version("other"), "items": [
            {"date": "2025-06-05", "note": "测试茶店", "type": "expense", "amount": 18}]})
        follow = {**self.version("next"), "resume_operation": "first",
                  "answers": [{"line": 2, "amount": 18}, {"line": 3, "skip": True}]}
        before = self.book.read_bytes()
        self.assertEqual(self.request("/transactions", follow, 409)["error"], "likely_duplicate")
        self.assertEqual(self.book.read_bytes(), before)
        self.assertEqual(len(self.request()["pending_entries"][0]["pending"]), 2)
