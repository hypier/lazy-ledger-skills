"""CLI, browser and local HTTP integration against synthetic WAL databases."""
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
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
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
from ledger_core import db, write
from ledger_core.adapters import commands
import ledger_server
import ledger_tool
from test_sqlite_integration import movement, part

ITEM = dict(kind="expense", amount="3.17", occurred_at="2032-11-02", date_only=True, account_id="H")
PREVIEW = dict(book_id="demo", expected_revision=7, op_id="demo-op", mode="preview", dry_run=True,
               action="record", items=[ITEM])
DIGEST = "a" * 64
CONFIRM = dict(PREVIEW, mode="confirm", dry_run=False, confirm=True, result_hash=DIGEST)
DIRECT = dict(PREVIEW, mode="direct", dry_run=False)


class Entry(unittest.TestCase):
    def setUp(self):
        self.start_book()

    def start_book(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name).resolve()
        self.db = self.folder / "scratch.sqlite"
        db.initialize(self.db, book_id="demo")
        self.today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        for key in ("H", "K", "W"):
            self.seed(key, "account", dict(id=key, type="bank", role="work" if key == "W" else "household",
                name=key + "户", default=key == "H", opening_confirmed=key == "H"))
        self.seed("members", "settings", dict(members={"M1": "甲"}))
        self.seed("limit", "budget", dict(cents=936))
        for k, n in enumerate((17, 0)):
            self.seed("obs" + str(k), "reconcile", dict(scope_key=["account", ["H"]], cents=n, observed_on=self.today))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ledger_server.make_handler(self.db))
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)

    def seed(self, op, action, *items):
        with closing(db.connect(self.db)) as conn:
            req = dict(book_id="demo", op_id=op, action=action, items=list(items),
                       expected_revision=db.revision(conn), mode="direct")
            result = write.write(req, False, conn=conn, allow_direct=True)
            self.assertTrue(result["saved"], result)
            return result["rows"][0]

    def revision(self):
        return self.http(path="/api/session", method="GET")["revision"]

    def confirmed(self, req):
        trial = self.http(req)
        self.assertFalse(trial["conflicts"], trial)
        self.assertEqual(trial, self.cli(["write", "--stdin"], req))
        return dict(req, mode="confirm", dry_run=False, confirm=True, result_hash=trial["result_hash"])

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
            self.assertEqual(response.status, expected, result[:300])
            return json.loads(result)
        finally:
            conn.close()

    def test_same_preview_confirm_and_query(self):
        # The skill example is a real request, executed by the local wrapper.
        raw = (ROOT / "references/request.md").read_text().split("```json")[1].split("```")[0].strip()
        proc = subprocess.run([ROOT / "scripts/ledger", "write", "--stdin", "--db", self.db],
                              cwd=self.folder, input=raw.encode(), capture_output=True, check=True)
        req = json.loads(raw)
        preview = self.http(req)
        self.assertEqual(json.loads(proc.stdout), preview)
        self.assertEqual(preview["balance_delta"], {"H": -317})
        self.assertEqual(self.revision(), 7)
        self.assertFalse(preview["saved"])
        confirmed = self.confirmed(req)
        bad = dict(confirmed, items=[dict(ITEM, amount="3.18")])
        self.assertEqual(self.http(bad, expected=400), self.cli(["write", "--stdin"], bad, 2))
        self.assertEqual(self.revision(), 7)
        saved = self.http(confirmed)
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["rows"], preview["rows"])
        replay = self.cli(["write", "--stdin"], confirmed)
        self.assertEqual(self.http(confirmed), replay)
        self.assertTrue(replay["replayed"])
        self.assertEqual(self.revision(), 8)
        for name in commands.VIEWS:
            self.assertEqual(self.cli(["query", "--view", name, "--limit", "1"], b""),
                             self.http(path="/api/query?view=" + name + "&limit=1", method="GET"))
        self.assertEqual(self.cli(["sql", "--stdin"], b"SELECT book_id FROM meta"), [{"book_id": "demo"}])
        for sql in (b"DELETE FROM transactions", b"ATTACH ':memory:' AS scratch", b"SELECT 1; SELECT 2"):
            self.assertEqual(self.cli(["sql", "--stdin"], sql, 2)["conflicts"][0]["code"], "read_only")

    def test_sql_optional_revision_includes_empty_results(self):
        args = ["sql", "--stdin", "--with-revision"]
        revision = self.cli(["query", "--view", "summary"], b"")["revision"]
        self.assertEqual(self.cli(args, b"SELECT book_id FROM meta"),
                         {"revision": revision, "data": [{"book_id": "demo"}]})
        self.assertEqual(self.cli(args, b"SELECT id FROM transactions"), {"revision": revision, "data": []})
        self.assertEqual(self.cli(args, b"DELETE FROM accounts", 2)["conflicts"], [{"code": "read_only"}])

    def test_sql_row_limit_never_returns_partial_data(self):
        sql = (b"WITH d(n) AS (VALUES (0),(1),(2),(3),(4),(5),(6),(7),(8),(9)) "
               b"SELECT a.n+b.n+c.n+e.n+f.n AS n FROM d a, d b, d c, d e, d f LIMIT 10001")
        for options in ([], ["--with-revision"]):
            with self.subTest(options=options):
                self.assertEqual(self.cli(["sql", "--stdin", *options], sql, 2),
                                 dict(saved=False, replayed=False, conflicts=[dict(code="query_row_limit")]))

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
        self.assertEqual(self.revision(), 7)
        bad = self.http(dict(CONFIRM, result_hash="wrong"), expected=400)
        self.assertEqual(bad["conflicts"], [{"code": "result_mismatch"}])
        self.assertTrue(self.cli(["write", "--stdin", "--direct"], DIRECT)["saved"])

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
        self.assertEqual(self.revision(), 7)
        req = dict(PREVIEW, expected_revision=6, items=[dict(ITEM, note="PRIVATE")])
        result = self.http(req, expected=400)
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual(result, self.cli(["write", "--stdin"], req, 2))
        self.assertEqual(result["conflicts"][0]["code"], "stale_revision")

    def test_database_failure_is_redacted(self):
        # Corrupt only this disposable book, after the last connection closed.
        self.db.write_bytes(b"PRIVATE" * 200)
        result = self.http(PREVIEW, expected=500)
        self.assertEqual(result, self.cli(["write", "--stdin"], PREVIEW, 2))
        self.assertEqual(result, dict(saved=False, replayed=False, conflicts=[dict(code="invalid_request")]))

    def test_target_and_configuration_guards(self):
        for action in ("edit", "link", "split", "settle"):
            self.http(dict(PREVIEW, action=action, items=[dict(id="T")]), expected=400)
            missing = self.http(dict(PREVIEW, action=action, items=[dict(tx_id="T")]), expected=400)
            self.assertEqual(missing["conflicts"][0]["code"], "tx_not_found")
        for action in ("rule", "budget", "account"):
            self.http(dict(PREVIEW, action=action, items=[dict(delete=True)]), expected=400)
            req = dict(DIRECT, action=action, items=[dict(delete=True, confirm=True)])
            self.cli(["write", "--stdin", "--direct"], req, 2)
        parts = [dict(kind="expense", part="1", cents=317)]
        correction = dict(tx_id="T", previous_allocations=parts, allocations=parts)
        self.http(dict(PREVIEW, action="settle", items=[correction]), expected=400)
        correction["evidence"] = "synthetic"
        self.http(dict(PREVIEW, action="settle", items=[correction]), expected=400)
        denied = self.cli(["write", "--stdin", "--direct"], dict(DIRECT, action="settle", items=[correction]), 2)
        self.assertEqual(denied["conflicts"][0]["code"], "confirmation_required")
        for row, digest in ((0, DIGEST), (False, DIGEST), (1, DIGEST.upper()), (1, "bad")):
            self.http(dict(PREVIEW, action="import", items=[dict(ITEM, row=row)], controls={}, file_hash=digest),
                      expected=400)

    def test_report_directory_is_private_and_never_follows_links(self):
        other = self.folder / "elsewhere"
        other.mkdir(mode=0o700)
        args = ["query", "--view", "summary", "--report", "probe.json"]
        target = self.folder / "reports"
        target.symlink_to(other, target_is_directory=True)
        self.assertEqual(self.cli(args, b"", 2)["conflicts"][0]["code"], "unsafe_path")
        self.assertFalse(list(other.iterdir()))
        target.unlink()
        target.mkdir()
        target.chmod(0o755)
        self.assertEqual(self.cli(args, b"", 2)["conflicts"][0]["code"], "unsafe_path")
        self.assertFalse(list(target.iterdir()))
        target.rmdir()
        self.cli(args, b"")
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)
        output, = target.iterdir()
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_offline_confirmation_table_cannot_overwrite_a_ledger_or_follow_a_link(self):
        import bill_screenshot
        table = self.folder / "rows.tsv"
        for bad in (self.db, self.folder / "ledger.json", "relative.tsv"):
            with self.assertRaisesRegex(ValueError, "unsafe_path"):
                bill_screenshot.write_tsv(bad, [])
        table.symlink_to(self.db)
        with self.assertRaisesRegex(ValueError, "unsafe_path"):
            bill_screenshot.write_tsv(table, [])
        self.assertEqual(self.revision(), 7)

    def test_edit_retains_allocation_and_evidence(self):
        item = dict(ITEM, refs=[dict(namespace="credit/test", ref="0001")],
                    allocations=[dict(kind="expense", part="1", cents=211, member_id="M1"),
                                 dict(kind="expense", part="2", cents=106)])
        row = self.save("initial", items=[item])["rows"][0]
        updated = self.save("edit", "edit", items=[dict(tx_id=row["id"], note="corrected")])["rows"][0]
        self.assertEqual(updated, dict(row, note="corrected"))
        self.assertEqual(self.http(path="/api/query?view=transactions", method="GET")["data"]["rows"][0]
                         ["allocations"], row["allocations"])

    def test_report_rejects_unsafe_names_and_existing_files(self):
        query = ["query", "--view", "summary", "--report"]
        for name in ("/bad", "../bad", "a/b", "a\\b", "."):
            self.cli([*query, name], b"", 2)
        self.assertFalse((self.folder / "reports").exists())
        result = self.cli([*query, "demo.json"], b"")
        target = self.folder / "reports" / "demo.json"
        self.assertEqual(json.loads(target.read_bytes()), result)
        self.cli([*query, "demo.json"], b"", 2)
        target.unlink()
        target.symlink_to(self.db)
        self.cli([*query, "demo.json"], b"", 2)

    def test_import(self):
        tx = self.http(self.confirmed(PREVIEW))["rows"][0]
        content = b"occurred_at,type,amount,account\n2032-11-02,expense,3.17,card"
        options = '{"accounts":{"card":"H"}}'
        parsed = self.http(content, "/api/parse?provider=normalized&format=csv",
                           **{"Content-Type": "application/octet-stream", "X-Ledger-Options": quote(options)})
        self.assertEqual(parsed, self.cli(["parse", "--stdin", "--provider", "normalized", "--format", "csv",
                                          "--accounts", '{"card":"H"}'], content))
        self.assertFalse(any(p.is_dir() for p in self.folder.iterdir()))
        self.assertEqual(self.revision(), 8)
        body = dict(PREVIEW, action="import", op_id="file", expected_revision=8, **parsed)
        conflict = self.http(body, expected=400)["conflicts"][0]
        self.assertEqual((conflict["code"], conflict["row"], conflict["candidates"]), ("likely_duplicate", 2, [tx["id"]]))
        body["items"][0]["link_to"] = tx["id"]
        confirmed = self.confirmed(body)
        linked = self.cli(["write", "--stdin"], confirmed)
        self.assertEqual(linked["dispositions"][0]["status"], "link")
        self.assertTrue(self.http(confirmed)["replayed"])
        self.assertEqual(self.http(path="/api/query?view=transactions", method="GET")["data"]["total"], 1)

    def test_issuer_cancelled_and_empty_controls(self):
        for provider in ("bank", "credit"):
            cli = ["parse", "--stdin", "--provider", provider, "--format", "csv"]
            path = "/api/parse?provider=" + provider + "&format=csv"
            headers = {"Content-Type": "application/octet-stream"}
            raw = ("交易日期,交易号,交易性质,金额,当前状态,account\n2032-11-02,0001,支出,3.17,成功,card\n"
                   "2032-11-03,0002,支出,9.99,交易关闭,card\n").encode()
            denied = self.http(raw, path, expected=400, **headers)
            self.assertEqual(self.cli(cli, raw, 2), denied)
            self.assertEqual(denied["conflicts"], [{"code": "invalid_reference", "row": 2}])
            options = {"issuer": "issuer1", "source_tz": "Asia/Shanghai", "accounts": {"card": "H"}, "account_id": "H"}
            headers["X-Ledger-Options"] = quote(json.dumps(options))
            parsed = self.http(raw, path, **headers)
            self.assertEqual(parsed, self.cli([*cli, "--issuer", "issuer1", "--source-tz", "Asia/Shanghai",
                                               "--accounts", '{"card":"H"}', "--account-id", "H"], raw))
            self.assertEqual(parsed["items"][0]["account_id"], "H")
            self.assertEqual(parsed["items"][0]["refs"], [{"namespace": provider + "/issuer1", "ref": "0001"}])
            self.assertTrue(parsed["items"][1]["source_cancelled"])
            self.assertTrue(all(v is None for v in parsed["controls"].values()))
            req = dict(PREVIEW, action="import", **parsed)
            self.assertEqual(self.http(req), self.cli(["write", "--stdin"], req))
            preview = self.http(req)
            self.assertEqual(preview["controls"]["expense_cents"], 317)
            self.assertEqual([d["status"] for d in preview["dispositions"]], ["new", "cancelled"])
            headers["X-Ledger-Options"] = quote('{"path":"x"}')
            self.http(raw, path, expected=400, **headers)

    def save(self, op, action="record", **extra):
        body = dict(book_id="demo", op_id=op, action=action, expected_revision=self.revision(),
                    mode="preview", dry_run=True, **extra)
        request = self.confirmed(body)
        result = self.http(request)
        self.assertTrue(result["saved"], result)
        replay = self.cli(["write", "--stdin"], request)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["rows"], result["rows"])
        return result

    def test_report_drilldown_uses_recognition_day_in_both_adapters(self):
        self.seed("later", "record", dict(ITEM, category="lunch", allocations=[
            dict(kind="expense", part="1", cents=317, recognized_on="2032-12-01")]))
        self.assertEqual(self.http(path="/api/session", method="GET")["last_day"], "2032-12-01")
        start = "/api/query?view=transactions&start=2032-12-01"
        self.assertEqual(self.http(path=start, method="GET")["data"]["total"], 0)
        result = self.http(path=start + "&basis=expense&exact_category=lunch", method="GET")
        self.assertEqual(result, self.cli(["query", "--view", "transactions", "--start", "2032-12-01",
                                           "--basis", "expense", "--exact-category", "lunch"], b""))
        row, = result["data"]["rows"]
        self.assertEqual((row["day"], row["report_days"], row["report_cents"]), ("2032-11-02", ["2032-12-01"], 317))
        data = self.http(path="/api/query?view=summary", method="GET")["data"]
        self.assertEqual(list(data["daily"]), ["2032-12-01"])
        self.assertEqual(data["daily"]["2032-12-01"]["totals"], data["totals"])
        self.assertEqual(data["daily"]["2032-12-01"]["counts"], data["counts"])

    def test_correction_with_frontend_before_image(self):
        root = self.seed("in", "record", movement("in", "income", "11-01",
                         dict(part("custody", 500), part="a"), dict(part("custody", 300), part="b")))
        buy = self.seed("buy", "record", movement("buy", "expense", "11-02", part("pay", 300, (root["id"], "a"))))
        before = [{k: v for k, v in row.items() if k != "tx_id"} for row in buy["allocations"]]
        change = dict(tx_id=buy["id"], previous_allocations=before, evidence="sample",
                      allocations=[part("pay", 300, (root["id"], "b"))])
        for wrong in (dict(before[0], tx_id="wrong"), dict(before[0], cents=299)):
            packet = dict(PREVIEW, expected_revision=self.revision(), action="settle",
                          items=[dict(change, previous_allocations=[wrong])])
            self.assertEqual(self.http(packet, expected=400)["conflicts"][0]["code"], "confirmation_required")
        result = self.save("correct", "settle", items=[change])
        self.assertEqual(result["balance_delta"]["H"], 0)
        self.assertEqual(result["rows"][0]["allocations"][0]["parent_part"], "b")
        self.assertEqual(self.save("reverse", "undo", target_op_id="correct")["rows"][0], buy)

    def test_funding_refund_mixed_route_and_observation(self):
        def add(key, event):
            return self.save(key, items=[event])["rows"][0]["id"]

        root = add("ext", movement("ext", "income", "11-01", part("custody", 500)))
        buy = add("mix", movement("mix", "expense", "11-02", part("pay", 400, (root, "custody")),
                                  part("expense", 120, member_id="M1"), excluded_from_totals=False))
        add("back", movement("back", "expense", "11-03", part("return", 100, (root, "custody"))))
        add("refund", movement("refund", "refund", "12-03", part("pay_refund", 120, (buy, "pay")),
            part("refund", 50, (buy, "expense"), member_id="M1"), excluded_from_totals=False, original_id=buy))
        add("work", movement("work", "transfer", "12-04", part("custody", 500), part("earned", 400),
                             account_id="W", to_account_id="H"))
        for view in commands.VIEWS:
            result = self.http(path="/api/query?view=" + view, method="GET")
            self.assertEqual(result, self.cli(["query", "--view", view], b""))
            if view == "work_funds":
                self.assertEqual(result["data"]["totals"]["custody_open"], 620)
                self.assertEqual(result["data"]["owned"], 330)
            if view == "summary":
                self.assertEqual(result["data"]["totals"], dict(income=400, expense=120, refund=50, net=330))
        self.save("rollback", "undo", target_op_id="obs1")
        observation = self.http(path="/api/query?view=reconcile", method="GET")
        self.assertEqual(observation["data"]["rows"][0]["latest"]["cents"], 17)

    def test_private_colocated_book(self):
        skill = self.folder / "lazy-ledger"
        book = skill / "book"
        skill.mkdir(mode=0o700)
        book.mkdir(mode=0o700)
        skill.chmod(0o700)
        book.chmod(0o700)
        target = book / "book.sqlite"
        with patch.object(commands, "SKILL_DIR", skill), \
                patch.dict(os.environ, HOME="/ignored", LAZY_LEDGER_FILE=str(self.db)):
            def denied(path=None, **kwargs):
                with self.assertRaisesRegex(ValueError, "unsafe_path"):
                    commands.isolated_db(path, **kwargs)

            denied()
            denied(target, new=True)
            db.initialize(target, book_id="colocated")
            target.chmod(0o600)
            self.assertEqual(commands.isolated_db(None), target)
            self.assertEqual(commands.isolated_db(str(target)), target)
            self.assertEqual(ledger_tool.execute(ledger_tool.build_parser().parse_args(["which"]), None)
                             ["book_id"], "colocated")
            self.assertEqual(commands.query_request(None, {"view": "accounts"})["revision"], 0)
            denied(book / "other.sqlite")
            denied(book / "../book/book.sqlite")
            denied(skill.parent / "other" / "book" / "book.sqlite")
            for node in (book, target):
                original = node.stat().st_mode
                node.chmod(original | 0o040)
                denied()
                node.chmod(original)
            for suffix in ("-wal", "-shm", "-journal"):
                linked = Path(str(target) + suffix)
                linked.symlink_to(self.db)
                denied()
                linked.unlink()
            for node in (target, book):
                moved = node.with_name(node.name + ".saved")
                node.rename(moved)
                node.symlink_to(moved)
                denied()
                node.unlink()
                moved.rename(node)
            os.link(target, book / "second")
            denied()

    def test_wrapper_and_isolation(self):
        # Apple SQLite can retain its own WAL and shared-memory index after
        # the fixture writer closes. Invalid commands must touch none of them.
        def snapshot():
            return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.folder.iterdir()}

        before = snapshot()
        self.assertIn(self.db.name, before)
        self.assertLessEqual(before.keys(), {self.db.name + suffix for suffix in ("", "-wal", "-shm")})
        argv = str(ROOT / "scripts" / "ledger")
        env = dict(PATH=os.environ["PATH"], HOME=str(self.folder), TMPDIR=str(self.folder),
                   LAZY_LEDGER_FILE=str(self.folder / "ignored.json"), LAZY_LEDGER_HOME=str(self.folder))
        for args in (["write", "--stdin", "--db", str(self.db)], ["write", "--stdin", "--db", "relative.sqlite"],
                     ["write", "--stdin", "--dire", "--db", str(self.db)], ["request"], ["profile", "apply"]):
            proc = subprocess.run([argv, *args], cwd=self.folder, env=env, capture_output=True, timeout=5)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)["saved"], False)
        self.assertEqual(snapshot(), before)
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
            with self.subTest(width=width):
                self.browser_case(runner, width, script.with_suffix(".js"))
            if width == 1280:
                # There are no shared connections. Seed a fresh book for the second viewport.
                self.server.shutdown()
                self.server.server_close()
                self.start_book()

    def browser_case(self, runner, width, script):
        self.seed("loan", "account", dict(id="sample_installment_loan", type="credit",
                  name="示例银行分期借款（用于检查窄屏账户选择器）", opening_confirmed=True, opening_cents=-1234567890))
        self.seed("archived", "account", dict(id="old_bank", type="bank", name="已归档储蓄卡",
                  archived=True, opening_confirmed=True, opening_cents=12345678))
        self.seed("categories", "settings", dict(categories={"Lunch": "Food"},
                  display={"loan_account_ids": ["sample_installment_loan"],
                           "repayment_estimates": {"as_of": self.today, "items": [
                               dict(account_id="sample_installment_loan", due_month=self.today[:7], amount_cents=4321)]}}))
        base = dict(occurred_at=self.today, date_only=True, account_id="H",
                    excluded_from_totals=True, work_source="external")
        root = self.seed("hold", "record", dict(base, day_order=1, kind="income", category="Salary", amount="5.01", allocations=[
            dict(kind="custody", part="hold", cents=500), dict(kind="earned", part="income", cents=1)]))
        paid = self.seed("pay", "record", dict(base, day_order=2, kind="expense", amount="2.00", allocations=[
            dict(kind="pay", part="pay1", cents=200, parent_tx=root["id"], parent_part="hold")]))
        self.seed("refund", "record", dict(base, day_order=3, kind="refund", original_id=paid["id"],
            amount="1.00", allocations=[dict(kind="pay_refund", part="refund1", cents=100,
                                            parent_tx=paid["id"], parent_part="pay1")]))
        self.seed("deduct", "record", dict(base, day_order=4, kind="expense", amount="0.70",
            allocations=[dict(kind="deduct", part="cut", cents=70, member_id="M1")]))
        self.seed("target", "record", dict(ITEM, occurred_at=self.today + "T12:00:00+08:00",
                                           date_only=False, merchant="target", category="Lunch"))
        # Distinct dates and categories for chart selection, with no net change to the account.
        prior = (datetime.fromisoformat(self.today).replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        self.seed("daily", "record", *[
            dict(ITEM, account_id="K", occurred_at=f"{prior}-{i:02d}", amount=f"{i}.00", category=f"Day{i}")
            for i in range(1, 7)
        ], dict(ITEM, account_id="K", occurred_at=prior + "-07", amount="21.00", kind="income"))
        rev = self.revision()
        subprocess.run([str(runner), self.origin + "/app", str(width), str(script)], check=True, timeout=40)
        with closing(db.connect(self.db, readonly=True)) as conn:
            ops = list(conn.execute("SELECT * FROM operations WHERE revision>? ORDER BY revision", (rev,)))
            self.assertEqual([o["action"] for o in ops], [
                "record", "record", "link", "edit", "delete", "undo", "import", "reconcile", "settings", "budget",
                "record", "record", "split", "edit", "import",
            ])
            self.assertEqual(ops[4]["op_id"], ops[5]["undo_of"])
            receipts = [json.loads(o["receipt"]) for o in ops]
            self.assertNotEqual(receipts[0]["rows"][0]["id"], receipts[1]["rows"][0]["id"])
            edited = receipts[3]["rows"][0]
            self.assertEqual(edited, dict(receipts[2]["rows"][0], note="changed"))
            restored = receipts[5]["rows"][0]
            self.assertEqual(restored, edited)
            self.assertEqual((restored["id"], restored["note"]), (receipts[0]["rows"][0]["id"], "changed"))
            self.assertEqual(restored["refs"], [dict(namespace="bank/test", ref="0002")])
            self.assertEqual([d["status"] for d in receipts[6]["dispositions"]], ["link", "cancelled"])
            self.assertEqual(receipts[6]["controls"]["expense_cents"], 317)
            self.assertEqual(receipts[7]["rows"][0]["scope_key"], ["account", ["H"]])
            self.assertEqual(receipts[10]["rows"][0]["allocations"][0]["kind"], "pay_refund")
            part, = receipts[12]["rows"][0]["allocations"]
            self.assertEqual((part["recognized_on"], part["member_id"], part["cents"]), (self.today, "M1", 799))
            self.assertEqual(receipts[13]["rows"][0], dict(receipts[12]["rows"][0], channel="offline",
                                                           account_id=None, note=None))
            self.assertEqual(receipts[14]["balance_delta"], {"H": -50000, "K": 54500})
            self.assertEqual((receipts[14]["stats_delta"]["income"], receipts[14]["stats_delta"]["refund"]), (0, 4500))
            self.assertTrue(all(r["saved"] and not r["conflicts"] for r in receipts))
            self.assertEqual(conn.execute("SELECT count(*) FROM source_refs WHERE namespace='credit/issuer1'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
