import copy
import json
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ledger_app
from ledger_server import _add_args
from ledger_core.services import mutations, profile, proposals, reports, web_app
from ledger_core.storage import repository
from ledger_core.storage.documents import read_json


class WebAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "book.json"
        repository.save(self.path, repository.load(self.path))

    def record(self, amount="28", **kw):
        return mutations.add_transaction_result(_add_args(self.path, {
            "amount": amount, "date": "2026-10-03", "category": "餐饮", "merchant": "早餐店", **kw}))

    def request(self, action="add", **kw):
        return {"action": action, "operation_id": "web_" + uuid.uuid4().hex,
                "context": proposals.context_token(repository.load(self.path)), **kw}

    def fields(self, **kw):
        return {"amount": "19.80", "date": "2026-10-03", "type": "expense", "category": "餐饮",
                "merchant": "早餐店", "note": "", "account": "", "to_account": "", **kw}

    def state(self, **kw):
        return web_app.snapshot(self.path, {"start": "2026-10-01", "end": "2026-10-31", **kw})

    def test_read_only_view_matches_report_and_keeps_filters_separate(self):
        self.record()
        self.record("8000", type="income", category="收入", merchant="工资")
        before = self.path.read_bytes()
        state = self.state(type="expense", query="早餐")
        expected = reports.build(self.path, start="2026-10-01", end="2026-10-31")
        self.assertEqual(state["totals"]["income"], "8000.00")
        self.assertEqual(float(state["totals"]["expense"]), expected["metrics"]["totals"]["expense"])
        self.assertEqual(state["pagination"]["count"], 1)
        self.assertFalse(state["coverage"]["complete"])
        self.assertNotIn("profile", state)
        self.assertEqual(self.path.read_bytes(), before)

    def test_add_retries_once_and_rejects_reused_identity(self):
        request = self.request(fields=self.fields())
        first = web_app.mutate(self.path, request)
        self.assertTrue(first["saved"])
        self.assertTrue(web_app.mutate(self.path, request)["replayed"])
        self.assertEqual(len(repository.load(self.path)["transactions"]), 1)
        changed = copy.deepcopy(request); changed["fields"]["amount"] = "99"
        with self.assertRaisesRegex(web_app.AppError, "操作编号"):
            web_app.mutate(self.path, changed)

    def test_duplicate_needs_explicit_choice(self):
        web_app.mutate(self.path, self.request(fields=self.fields()))
        request = self.request(fields=self.fields())
        with self.assertRaises(web_app.AppError) as raised:
            web_app.mutate(self.path, request)
        self.assertEqual(raised.exception.code, "likely_duplicate")
        web_app.mutate(self.path, self.request(fields=self.fields(), allow_duplicate=True))
        self.assertEqual(len(repository.load(self.path)["transactions"]), 2)

    def test_stale_page_or_profile_cannot_write(self):
        request = self.request(fields=self.fields())
        self.record()
        with self.assertRaises(web_app.AppError) as raised:
            web_app.mutate(self.path, request)
        self.assertEqual(raised.exception.code, "stale_context")
        request = self.request(fields=self.fields())
        p = profile.profile_path(self.path); p.write_text(p.read_text() + "\n记录偏好改变\n")
        with self.assertRaises(web_app.AppError) as raised:
            web_app.mutate(self.path, request)
        self.assertEqual(raised.exception.code, "stale_context")

    def test_manual_choices_are_not_reinterpreted_from_note_or_default(self):
        ledger = repository.load(self.path)
        ledger["accounts"].append({"id":"cash", "name":"现金", "type":"cash", "opening_balance":0})
        ledger.profile_override = copy.deepcopy(ledger.profile)
        ledger.profile_override["defaults"]["account_id"] = "cash"
        repository.save(self.path, ledger)
        web_app.mutate(self.path, self.request(fields=self.fields(note="明天从微信转到银行卡，不是这笔")))
        row = repository.load(self.path)["transactions"][0]
        self.assertEqual(row["type"], "expense")
        self.assertFalse(row.get("account_id"))

    def test_edit_delete_and_undo_keep_other_later_records(self):
        original = self.record()["added"][0]
        edit = self.request("update", id=original["id"], fields=self.fields(amount="32"))
        web_app.mutate(self.path, edit)
        self.assertTrue(web_app.mutate(self.path, edit)["replayed"])
        row = repository.load(self.path)["transactions"][0]
        self.assertEqual(row["amount"], 32)
        self.assertEqual(row["occurred_at"], original["occurred_at"])
        delete = self.request("delete", id=row["id"])
        web_app.mutate(self.path, delete)
        self.record("4", merchant="公交", category="交通")
        undo = self.request("undo", id=delete["operation_id"])
        web_app.mutate(self.path, undo)
        self.assertEqual(sorted(r["amount"] for r in repository.load(self.path)["transactions"]), [4,32])
        self.assertTrue(web_app.mutate(self.path, undo)["replayed"])

    def test_unassign_account_removes_both_name_and_identity(self):
        ledger = repository.load(self.path)
        ledger["accounts"].append({"id":"cash", "name":"现金", "type":"cash", "opening_balance":0})
        repository.save(self.path, ledger)
        row = self.record(account="cash")["added"][0]
        web_app.mutate(self.path, self.request("update", id=row["id"], fields=self.fields()))
        row = repository.load(self.path)["transactions"][0]
        self.assertFalse(row.get("account_id")); self.assertFalse(row.get("account"))

    def test_transfer_requires_distinct_accounts_and_preserves_total_basis(self):
        ledger = repository.load(self.path)
        ledger["accounts"].extend([
            {"id":"cash", "name":"现金", "type":"cash", "opening_balance":100},
            {"id":"bank", "name":"银行卡", "type":"bank", "opening_balance":0}])
        repository.save(self.path, ledger)
        with self.assertRaises(web_app.AppError):
            web_app.mutate(self.path, self.request(fields=self.fields(type="transfer", account="cash", to_account="cash")))
        web_app.mutate(self.path, self.request(fields=self.fields(type="transfer", account="cash", to_account="bank")))
        state = self.state()
        self.assertEqual(state["totals"]["expense"], "0.00")
        self.assertEqual(state["totals"]["income"], "0.00")
        self.assertEqual(state["totals"]["transfer"], "19.80")
        self.assertEqual({a["id"]:a["balance"] for a in state["accounts"]}["bank"], "19.80")

    def test_linked_record_cannot_be_edited_or_deleted(self):
        original = self.record()["added"][0]
        self.record("5", type="refund", related_transaction_id=original["id"], relation="refund")
        self.assertTrue(all(not r["editable"] for r in self.state()["transactions"]))
        for action in ("update", "delete"):
            with self.assertRaises(web_app.AppError) as raised:
                web_app.mutate(self.path, self.request(action, id=original["id"], fields=self.fields()))
            self.assertEqual(raised.exception.code, "linked_record")

    def test_invalid_fields_and_pagination(self):
        for extra in ({"amount":"-1"}, {"amount":"NaN"}, {"date":"not a date"}, {"account":"missing"}):
            with self.assertRaises((ValueError, SystemExit)):
                web_app.mutate(self.path, self.request(fields=self.fields(**extra)))
        self.assertEqual(self.state(page="999")["pagination"]["page"], 1)
        with self.assertRaises(web_app.AppError):
            web_app.mutate(self.path, self.request(fields={**self.fields(), "excluded_from_totals":True}))


class AppHTTPTest(WebAppTest):
    def setUp(self):
        super().setUp()
        self.server, self.started = ledger_app.start(self.path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        def close():
            self.server.shutdown(); self.thread.join(timeout=3); self.server.server_close()
        self.addCleanup(close)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def http(self, route, *, body=None, headers=None, auth=True):
        request = Request(self.base + route, data=json.dumps(body).encode() if body is not None else None,
            headers={**({"X-Ledger-Token":self.server.token} if auth else {}), "Content-Type":"application/json", **(headers or {})})
        try:
            with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
                return response.status, response.read(), dict(response.headers)
        except HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def test_auth_origin_host_and_asset_allowlist(self):
        for route in ("/api/state", "/api/health", "/api/session"):
            self.assertEqual(self.http(route, auth=False)[0], 401)
        self.assertEqual(self.http("/api/health", headers={"Origin":"http://127.0.0.1:9999"})[0], 403)
        self.assertEqual(self.http("/api/health", headers={"Origin":"null"})[0], 403)
        self.assertEqual(self.http("/api/health", headers={"Host":"evil.example"})[0], 403)
        self.assertEqual(self.http("/api/health", headers={"Sec-Fetch-Site":"cross-site"})[0], 403)
        self.assertEqual(self.http("/../SKILL.md")[0], 404)
        status, body, headers = self.http("/", auth=False)
        self.assertEqual(status, 200)
        self.assertIn("懒人账本".encode(), body)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])

    def test_http_mutation_and_bad_bodies(self):
        self.assertEqual(self.http("/api/mutate", body=[])[0], 400)
        self.assertEqual(self.http("/api/mutate", body={}, headers={"Content-Type":"text/plain"})[0], 415)
        request = self.request(fields=self.fields())
        self.assertEqual(self.http("/api/mutate", body=request, auth=False)[0], 401)
        self.assertEqual(self.http("/api/mutate", body=request)[0], 200)
        self.assertEqual(self.http("/api/mutate", body=request)[0], 200)
        self.assertEqual(len(repository.load(self.path)["transactions"]), 1)

    def test_reuse_status_stop_and_session_permissions(self):
        session = ledger_app.session_path(self.path)
        self.assertEqual(session.stat().st_mode & 0o777, 0o600)
        other, reused = ledger_app.start(self.path)
        self.assertIsNone(other); self.assertTrue(reused["reused"])
        self.assertEqual(ledger_app.status(self.path)["state"], "running")
        self.assertEqual(self.http("/api/stop", body={})[0], 200)
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())
        self.server.server_close()
        self.assertFalse(session.exists())


if __name__ == "__main__":
    unittest.main()
