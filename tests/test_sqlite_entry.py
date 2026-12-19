"""Isolated entry contracts. No ledger discovery, SQLite kernel or real transactions."""
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ledger_core
from ledger_core.adapters import commands
import ledger_server
import ledger_tool

TX = dict(id="T", kind="expense", day="2032-11-02", cents=317, account_id="H", merchant="样例",
          allocations=[dict(kind="expense", part="1", cents=317)], refs=[])
ITEM = dict(kind="expense", amount="3.17", occurred_at=TX["day"], date_only=True, account_id="H")
PREVIEW = dict(book_id="demo", expected_revision=7, op_id="demo-op", mode="preview", dry_run=True,
               action="record", items=[ITEM])
DIGEST = "a" * 64
CONFIRM = dict(PREVIEW, mode="confirm", dry_run=False, confirm=True, result_hash=DIGEST)
DIRECT = dict(PREVIEW, mode="direct", dry_run=False)
STATS = dict(income=0, expense=317, refund=0, net=-317, owned=-317, custody_open=0)
META = dict(book_id="demo", currency="CNY", tz="Asia/Shanghai", settings='{"members":{"M1":"甲"}}', revision=7,
            first_day=TX["day"], last_day=TX["day"])
ACCOUNTS = [dict(id=k, name=k + "户", type="bank", role="work" if k == "W" else "household",
                 balance=0, opening_confirmed=1) for k in ("H", "K", "W")]


class Contracts:
    """Transparent spies with fixed synthetic receipts, never a replacement business engine."""

    def __init__(self):
        self.calls = []
        self.inputs = []
        self.options = []
        self.outputs = []
        self.queries = []
        self.connections = []
        self.previews = {}

    def connect(self, path, *, readonly=False):
        self.connections.append((path, readonly))
        return SimpleNamespace(readonly=readonly, close=lambda: None)

    def write_report(self, output_dir, filename, content):
        self.outputs.append((output_dir, filename, json.loads(content)))

    def backup(self, conn, output_dir):
        assert conn.readonly
        self.outputs.append(output_dir)
        return output_dir / "synthetic.json"

    def restore(self, json_path, new_db_path):
        self.outputs.append((new_db_path, json_path.read_bytes()))

    def read_sql(self, conn, sql):
        assert conn.readonly
        return [META]

    def query(self, conn, filters):
        assert conn.readonly
        self.queries.append(filters)
        view = filters["view"]
        confirmed = {"observed_on": TX["day"], "cents": 0, "balance": -17, "difference": 17}
        members = {"unassigned": dict(income=-70, expense=0, refund=0, net=-70),
                   "untagged": dict(income=0, expense=317, refund=0, net=-317)}
        summary = dict(totals=dict(income=-70, expense=317, refund=0, net=-387), count=2,
                       counts=dict(income=1, expense=1, refund=0), members=members,
                       budgets={filters.get("start", TX["day"])[:7]: {"": 317, "日用": 317}})
        custody = dict(tx_id="C", part="hold", cents=500, work_source="demo", account_id="H",
                       pay=200, pay_refund=100, settled=100, custody_open=400, links=[
                           dict(tx_id="P", part="pay1", cents=200, kind="pay", day=TX["day"],
                                parent_tx="C", parent_part="hold", root_tx="C", root_part="hold"),
                           dict(tx_id="R", part="refund1", cents=100, kind="pay_refund", day="2032-12-01",
                                parent_tx="P", parent_part="pay1", root_tx="C", root_part="hold"),
                       ])
        data = {
            "summary": summary,
            "transactions": dict(rows=[TX], total=1),
            "accounts": dict(rows=[dict(ACCOUNTS[0], balance=-17, confirmed=confirmed), *ACCOUNTS[1:]],
                             total=3, totals=dict(assets=0, liabilities=17, net_assets=-17)),
            "work_funds": dict(rows=[custody], total=1, income=-70, by_income_member={"unassigned": -70},
                               owned=-417, totals={"custody_open": 400}, household_balance=-17),
            "members": dict(rows=[dict(member_id=key, totals=value) for key,value in members.items()], total=2),
            "budget": {"rows": [{"month": "2032-11", "category": "", "limit": 300,
                                  "spent": 317, "remaining": -17}], "total": 1},
            "reconcile": {"rows": [{"scope_key": '["account",["H"]]', "latest": confirmed,
                                     "history": [confirmed]}], "total": 1},
        }
        return dict(revision=7, data=data[view])

    def parse_statement(self, path, *, provider, options=None):
        self.inputs.append((path, provider, path.read_bytes(), path.parent.stat().st_mode & 0o777))
        self.options.append(options)
        first = dict(ITEM, row=8, source_type=provider, source_cancelled=False)
        if provider in ("bank", "credit"):
            if not options or not options.get("issuer"):
                raise ValueError("invalid_reference", {"row": 8})
            first["refs"] = [{"namespace": provider + "/" + options["issuer"], "ref": "0001"}]
        cancelled = dict(ITEM, row=9, source_type=provider, source_cancelled=True)
        return dict(items=[first, cancelled], controls={"count": None} if provider == "credit" else {}, file_hash="b" * 64)

    def write(self, req, dry_run, *, conn, allow_direct=False):
        self.calls.append((req, dry_run, allow_direct))
        assert conn.readonly == dry_run
        assert "dry_run" not in req
        if req.get("items"):
            item = req["items"][0]
            if item.get("note") == "stale":
                raise ValueError("stale_revision", {"blocking_op_ids": ["O2", "O1"], "secret": "PRIVATE"})
            if item.get("note") == "error":
                raise RuntimeError("PRIVATE")
            if (req["action"] == "import" or item.get("note") == "same") and not (
                    item.get("distinct_from") or item.get("link_to") or item.get("skip")):
                raise ValueError("likely_duplicate", {"row": item.get("row"), "candidates": ["T"]})
        key = req["op_id"]
        if dry_run:
            self.previews[key] = req
        elif not allow_direct:
            if req.get("result_hash") != DIGEST or key in self.previews and req != dict(
                    self.previews[key], mode="confirm", confirm=True, result_hash=DIGEST):
                raise ValueError("result_mismatch", {})
        return dict(op_id=key, revision=7 if dry_run else 8, saved=not dry_run, replayed=False,
                    rows=[TX], balance_delta={"H": -317}, allocation_delta={"expense": 317},
                    stats_delta=STATS, conflicts=[], dispositions=[], result_hash=DIGEST)


class Entry(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.db = self.folder / "scratch.sqlite"
        self.db.touch()
        self.core = Contracts()
        for name in ("db", "query", "match", "write", "backup"):
            substitute = patch.object(ledger_core, name, self.core, create=True)
            substitute.start()
            self.addCleanup(substitute.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ledger_server.make_handler(self.db))
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)

    def cli(self, args, raw, expected=0):
        out, err = StringIO(), StringIO()
        stdin = SimpleNamespace(buffer=BytesIO(raw if isinstance(raw, bytes) else json.dumps(raw).encode()))
        with patch.object(sys, "stdin", stdin), redirect_stdout(out), redirect_stderr(err):
            code = ledger_tool.main([*args, "--db", str(self.db)])
        self.assertEqual(code, expected, err.getvalue())
        return json.loads(out.getvalue() or err.getvalue())

    def http(self, body=None, path="/api/write", method="POST", expected=200, **headers):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            headers = {"Content-Type": "application/json", "Origin": self.origin, **headers}
            conn.request(method, path, raw, {k: v for k, v in headers.items() if v is not None})
            response = conn.getresponse()
            result = response.read()
            self.assertEqual(response.status, expected, result[:150])
            return json.loads(result)
        finally:
            conn.close()

    def test_same_preview_confirm_and_query(self):
        for req in (PREVIEW, CONFIRM):
            cli = self.cli(["write", "--stdin"], req)
            self.assertEqual(cli, self.http(req))
            self.assertEqual(self.core.calls[-2], self.core.calls[-1])
            self.assertEqual(cli["saved"], not req["dry_run"])
            self.assertEqual(cli["balance_delta"], {"H": -317})
        self.assertEqual(self.cli(["query", "--view", "transactions", "--limit", "1"], b""),
                         self.http(path="/api/query?view=transactions&limit=1", method="GET"))
        self.assertEqual(self.core.queries, [{"view": "transactions", "limit": 1}] * 2)
        self.assertEqual(self.cli(["sql", "--stdin"], b"SELECT book_id FROM meta"), [META])
        self.assertTrue(self.core.connections[-1][1])

    def test_modes(self):
        self.assertEqual(self.http(DIRECT, expected=400)["conflicts"][0]["code"], "invalid_mode")
        for req, direct, code in [
            (DIRECT, False, "invalid_mode"), (PREVIEW, True, "invalid_mode"), (CONFIRM, True, "invalid_mode"),
            (dict(PREVIEW, mode=None), False, "invalid_mode"), (dict(PREVIEW, dry_run=1), False, "invalid_mode"),
            (dict(PREVIEW, result_hash=""), False, "invalid_mode"), (dict(CONFIRM, confirm=1), False, "confirmation_required"),
            (dict(CONFIRM, result_hash=" "), False, "result_hash_required"),
            (dict(DIRECT, action="delete"), True, "confirmation_required"), (dict(DIRECT, action="undo"), True, "confirmation_required"),
            (dict(PREVIEW, expected_revision=True), False, "invalid_request"),
            (dict(PREVIEW, action="init"), False, "invalid_request"),
            (dict(PREVIEW, action="delete", tx_id="T"), False, "invalid_request"),
        ]:
            args = ["write", "--stdin"] + (["--direct"] if direct else [])
            with self.subTest(code=code, mode=req["mode"]):
                self.assertEqual(self.cli(args, req, 2)["conflicts"][0]["code"], code)
                if not direct:
                    self.assertEqual(self.http(req, expected=400)["conflicts"][0]["code"], code)
        for key in ("dry_run", "mode", "book_id", "op_id", "expected_revision", "action"):
            self.http({k: v for k, v in PREVIEW.items() if k != key}, expected=400)
        self.assertFalse(self.core.connections)
        self.cli(["write", "--stdin", "--direct"], DIRECT)
        self.assertEqual(self.core.calls[-1][1:], (False, True))
        bad = self.http(dict(CONFIRM, result_hash="wrong"), expected=400)
        self.assertEqual(bad["conflicts"], [{"code": "result_mismatch"}])

    def test_errors_paths_and_legacy_routes(self):
        for request in [b'{"dry_run":true,"dry_run":false}', b'[]', b'{', b'{"n":NaN}',
                        dict(PREVIEW, db="/outside"), dict(PREVIEW, items=[dict(ITEM, sql="X")]),
                        dict(PREVIEW, items=[dict(ITEM, allow_direct=True)]), dict(PREVIEW, inverse=[])]:
            self.http(request, expected=400)
        for path in ("/api/query?view=summary&path=x", "/api/query?view=accounts&view=summary", "/api/session?db=x"):
            self.http(path=path, method="GET", expected=400)
        for path, method in [("/api/ledger", "GET"), ("/api/record", "POST"), ("/api/undo", "POST"),
                             ("/api/transactions/T", "PATCH"), ("/api/transactions/T", "DELETE"),
                             ("/api/write?db=x", "POST"), ("/api/sql", "POST")]:
            self.http(PREVIEW, path, method, expected=404)
        for header in [{"Host": "example.invalid"}, {"Origin": "null"}, {"Origin": None},
                       {"Sec-Fetch-Site": "same-site"}, {"Origin": "http://127.0.0.1:1"}]:
            self.http(PREVIEW, expected=403, **header)
        self.http(PREVIEW, expected=400, **{"Content-Type": "text/plain"})
        self.http(PREVIEW, path="/api/parse?format=csv&provider=../x", expected=400,
                  **{"Content-Type": "application/octet-stream"})
        self.assertFalse(self.core.connections)
        self.assertFalse(self.core.inputs)
        for note, status in [("stale", 400), ("error", 500)]:
            req = dict(PREVIEW, items=[dict(ITEM, note=note)])
            result = self.http(req, expected=status)
            self.assertNotIn("PRIVATE", str(result))
            self.assertEqual(result, self.cli(["write", "--stdin"], req, 2))
            if note == "stale":
                self.assertEqual(result["conflicts"][0]["blocking_op_ids"], ["O2", "O1"])

    def test_target_and_configuration_guards(self):
        for action in ("edit", "link", "split", "settle"):
            self.http(dict(PREVIEW, action=action, items=[dict(id="T")]), expected=400)
            self.http(dict(PREVIEW, action=action, items=[dict(tx_id="T")]))
        for action in ("rule", "budget", "account"):
            self.http(dict(PREVIEW, action=action, items=[dict(delete=True)]), expected=400)
            req = dict(DIRECT, action=action, items=[dict(delete=True, confirm=True)])
            self.cli(["write", "--stdin", "--direct"], req, 2)
        correction = dict(tx_id="T", previous_allocations=TX["allocations"], allocations=TX["allocations"])
        self.http(dict(PREVIEW, action="settle", items=[correction]), expected=400)
        correction["evidence"] = "synthetic"
        self.http(dict(PREVIEW, action="settle", items=[correction]))
        denied = self.cli(["write", "--stdin", "--direct"], dict(DIRECT, action="settle", items=[correction]), 2)
        self.assertEqual(denied["conflicts"][0]["code"], "confirmation_required")
        for row, digest in ((0, DIGEST), (False, DIGEST), (1, DIGEST.upper()), (1, "bad")):
            self.http(dict(PREVIEW, action="import", items=[dict(ITEM, row=row)], controls={}, file_hash=digest),
                      expected=400)

    def test_offline_file_commands_delegate_to_kernel(self):
        query = ["query", "--view", "summary", "--report"]
        for name in ("/bad", "../bad", "a/b", "a\\b", "."):
            self.cli([*query, name], b"", 2)
        self.assertEqual(self.core.outputs, [])
        result = self.cli([*query, "demo.json"], b"")
        self.assertEqual(self.core.outputs[-1], (self.folder.resolve() / "reports", "demo.json", result))
        self.assertEqual(self.cli(["backup"], b""), {"backup": "synthetic.json"})
        self.assertEqual(self.core.outputs[-1], self.folder.resolve() / "backups")
        self.cli(["restore", "--stdin"], b"{}", 2)
        self.db = self.folder / "new.sqlite"
        self.assertTrue(self.cli(["restore", "--stdin"], b"{}")["restored"])
        self.assertEqual(self.core.outputs[-1], (self.db.resolve(), b"{}"))

    def test_import(self):
        content = b"amount\n3.17"
        parsed = self.http(content, "/api/parse?provider=demo&format=csv",
                           **{"Content-Type": "application/octet-stream"})
        self.assertEqual(parsed, self.cli(["parse", "--stdin", "--provider", "demo", "--format", "csv"], content))
        self.assertEqual(len(self.core.inputs), 2)
        for path, provider, raw, permissions in self.core.inputs:
            self.assertEqual((provider, raw, permissions), ("demo", content, 0o700))
            self.assertFalse(path.parent.exists())
        self.assertFalse(self.core.calls)
        body = dict(PREVIEW, action="import", **parsed)
        self.assertEqual(self.http(body, expected=400)["conflicts"],
                         [{"code": "likely_duplicate", "row": 8, "candidates": ["T"]}])
        body["items"][0]["link_to"] = "T"
        self.assertEqual(self.cli(["write", "--stdin"], body), self.http(body))

    def test_issuer_cancelled_and_empty_controls(self):
        for provider in ("bank", "credit"):
            cli = ["parse", "--stdin", "--provider", provider, "--format", "csv"]
            path = "/api/parse?provider=" + provider + "&format=csv"
            headers = {"Content-Type": "application/octet-stream"}
            raw = b"synthetic"
            denied = self.http(raw, path, expected=400, **headers)
            self.assertEqual(self.cli(cli, raw, 2), denied)
            self.assertEqual(denied["conflicts"], [{"code": "invalid_reference", "row": 8}])
            self.assertIsNone(self.core.options[-1])
            options = {"issuer": "issuer1", "source_tz": "Asia/Shanghai", "accounts": {"card": "H"}, "account_id": "H"}
            headers["X-Ledger-Options"] = quote(json.dumps(options))
            parsed = self.http(raw, path, **headers)
            self.assertEqual(parsed, self.cli([*cli, "--issuer", "issuer1", "--source-tz", "Asia/Shanghai",
                                               "--accounts", '{"card":"H"}', "--account-id", "H"], raw))
            self.assertEqual(self.core.options[-2:], [options, options])
            self.assertEqual(parsed["items"][0]["refs"], [{"namespace": provider + "/issuer1", "ref": "0001"}])
            self.assertTrue(parsed["items"][1]["source_cancelled"])
            parsed["items"][0]["distinct_from"] = ["T"]
            req = dict(PREVIEW, action="import", **parsed)
            self.assertEqual(self.http(req), self.cli(["write", "--stdin"], req))
            for call, _, _ in self.core.calls[-2:]:
                for key in ("controls", "file_hash", "items"):
                    self.assertEqual(call[key], parsed[key])
            headers["X-Ledger-Options"] = quote('{"path":"x"}')
            self.http(raw, path, expected=400, **headers)

    def test_wrapper_and_isolation(self):
        argv = str(ROOT / "scripts" / "ledger")
        env = dict(PATH=os.environ["PATH"], HOME=str(self.folder), TMPDIR=str(self.folder),
                   LAZY_LEDGER_FILE=str(self.folder / "ignored.json"), LAZY_LEDGER_HOME=str(self.folder))
        for args in (["write", "--stdin"], ["write", "--stdin", "--db", "relative.sqlite"],
                     ["write", "--stdin", "--dire", "--db", str(self.db)], ["request"], ["which"], ["profile", "apply"]):
            proc = subprocess.run([argv, *args], cwd=self.folder, env=env, capture_output=True, timeout=5)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)["saved"], False)
        self.assertEqual(list(self.folder.iterdir()), [self.db])
        for name in ("link", "hard"):
            file = self.folder / (name + ".sqlite")
            if name == "link":
                file.symlink_to(self.db)
            else:
                os.link(self.db, file)
            with self.assertRaisesRegex(ValueError, "unsafe_path"):
                commands.isolated_db(file)
            file.unlink()
        for path in (self.folder / "data/ledgers/default/x.db", "/outside/x.db", self.folder / "../x.db"):
            with self.assertRaisesRegex(ValueError, "unsafe_path"):
                commands.isolated_db(path, new=True)
        with self.assertRaisesRegex(ValueError, "unsafe_path"):
            ledger_server.run_server(self.db, host="0.0.0.0", block=False)

    @unittest.skipUnless(os.environ.get("RUN_ENTRY_WEBKIT") == "1" and sys.platform == "darwin",
                         "opt in to the local, ephemeral WebKit workflow on macOS")
    def test_webkit(self):
        runner = self.folder / "browser"
        script = Path(__file__).with_name("test_sqlite_entry_browser.swift")
        subprocess.run(["swiftc", "-module-cache-path", str(self.folder / "modules"), str(script), "-o", str(runner)],
                       check=True, timeout=90)
        for width in (1280, 390):
            self.core.calls.clear()
            subprocess.run([str(runner), self.origin + "/app", str(width), str(script.with_suffix(".js"))],
                           check=True, timeout=40)
            requests = [req for req, dry_run, direct in self.core.calls if not dry_run]
            self.assertEqual([r["action"] for r in requests], [
                "record", "record", "delete", "undo", "import", "reconcile", "settings", "budget", "record",
            ])
            self.assertEqual(requests[1]["items"][0]["distinct_from"], ["T"])
            self.assertEqual(requests[2]["op_id"], requests[3]["target_op_id"])
            self.assertEqual(requests[4]["items"][0]["link_to"], "T")
            self.assertTrue(requests[4]["items"][1]["source_cancelled"])
            self.assertEqual(requests[4]["controls"], {"count": None})
            self.assertEqual(self.core.options[-1]["issuer"], "issuer1")
            self.assertEqual(requests[5]["items"][0]["scope_key"], '["account",["H"]]')
            self.assertEqual(requests[-1]["items"][0]["allocations"][0]["kind"], "pay_refund")
            self.assertTrue(all(r["mode"] == "confirm" for r in requests))


if __name__ == "__main__":
    unittest.main()
