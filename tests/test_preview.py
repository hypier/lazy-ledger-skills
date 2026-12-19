"""The live preview is now a fixed local app with version-bound transaction previews.

Keep the prior case names for traceability. Publication is explicit via query --report,
and validation errors must preserve the last confirmed data and previously saved files.
"""
from http.client import HTTPConnection
import json
import selectors
import signal
import stat
import subprocess
from urllib.parse import urlsplit

from sqlite_entry_case import purchase
from test_round3_api import Fixture
from ledger_core.adapters.commands import MAX_BODY_BYTES


class PreviewTest(Fixture):
    def read_page(self, path="/app", port=None):
        conn = HTTPConnection("127.0.0.1", port or self.port, timeout=5)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            body = response.read()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return body, response.headers
        finally:
            conn.close()

    def test_debounce_publish_failure_and_repair_preserve_frozen_data(self):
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
        self.assertEqual(stat.S_IMODE(self.db.stat().st_mode), 0o600)

    def test_unchanged_source_does_not_revalidate_or_republish(self):
        req = self.request("record", purchase())
        confirmed, receipt = self.http_save(req)
        replay = self.http("POST", "write", confirmed)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay, dict(receipt, replayed=True, current_revision=1, undone_by=None, deleted_by=[]))
        self.assertEqual(self.http("GET", "session")["revision"], 1)
        self.assertEqual(self.query()["total"], 1)

    def test_storage_failure_retries_without_publishing_a_new_version(self):
        args = ("query", "--view", "summary", "--report", "preview.json")
        folder = self.root / "reports"
        folder.write_bytes(b"occupied")
        failed = self.cli(*args, code=2)
        self.assertEqual(failed["conflicts"][0]["code"], "unsafe_path")
        self.assertEqual(folder.read_bytes(), b"occupied")
        folder.unlink()
        result = self.cli(*args)
        self.assertEqual(result["revision"], 0)
        self.assertEqual(json.loads((folder / "preview.json").read_bytes()), result)
        self.assertEqual(self.http("GET", "session")["revision"], 0)

    def test_source_changed_during_validation_is_not_published(self):
        confirmed = self.confirmed(self.request("record", purchase()))
        changed = dict(confirmed, items=[purchase("10")])
        error = self.http("POST", "write", changed, status=400)
        self.assertEqual(error["conflicts"][0]["code"], "result_mismatch")
        self.assertEqual(self.query()["rows"], [])
        _, saved = self.http_save(self.request("record", purchase("10")))
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["rows"][0]["cents"], 1000)
        self.reject(confirmed, "stale_revision")

    def test_missing_or_oversized_source_keeps_last_good_page_and_recovers(self):
        self.record(purchase())
        page, _ = self.read_page()
        # The server rejects a bad length before consuming the body.
        for length in (0, MAX_BODY_BYTES + 1):
            result = self.http("POST", "parse?provider=normalized&format=tsv", b"", status=400,
                               **{"Content-Length": str(length)})
            self.assertEqual(result["conflicts"][0]["code"], "invalid_request")
            self.assertEqual(self.read_page()[0], page)
            self.assertEqual(self.http("GET", "session")["revision"], 1)
        oversized = self.cli("parse", "--provider", "normalized", "--format", "tsv", "--stdin",
                             stdin=b"x" * (MAX_BODY_BYTES + 1), code=2)
        self.assertEqual(oversized["conflicts"][0]["code"], "invalid_request")
        self.http_save(self.request("import", **self.parse()))
        self.assertEqual(self.query()["total"], 2)

    def test_html_updates_require_refs_and_reject_invalid_resources(self):
        merchant = '<script src="/untrusted.js"></script>'
        self.record(purchase(merchant=merchant))
        page, headers = self.read_page()
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertIn("script-src 'self';", headers["Content-Security-Policy"])
        self.assertIn(b'src="/app/workbench.js"', page)
        self.assertNotIn(merchant.encode(), page)
        self.assertEqual(self.query()["rows"][0]["merchant"], merchant)
        self.http("POST", "write", self.request("record", purchase(html=merchant)), status=400)
        self.assertEqual(self.read_page()[0], page)

    def test_session_directory_cannot_overwrite_existing_files(self):
        args = ("query", "--view", "summary", "--report")
        original = self.cli(*args, "view.json")
        self.record(purchase())
        for name in ("view.json", "../outside.json", "/outside.json"):
            failure = self.cli(*args, name, code=2)
            self.assertEqual(failure["conflicts"][0]["code"], "unsafe_path")
        self.assertEqual(json.loads((self.root / "reports/view.json").read_bytes()), original)
        self.assertFalse((self.root / "outside.json").exists())
        self.assertEqual(self.cli("query", "--view", "summary", "--limit", "nan", code=2)
                         ["conflicts"][0]["code"], "invalid_request")

    def test_cli_watch_help_has_no_extra_runtime_requirement(self):
        for command, option in (("serve", b"--port"), ("query", b"--report")):
            result = subprocess.run([self.scripts / "ledger", command, "--help"], env=self.env,
                                    cwd=self.root, capture_output=True, timeout=10, check=True)
            self.assertIn(option, result.stdout)
            self.assertIn(b"--db", result.stdout)
            self.assertFalse(result.stderr)

    def test_cli_session_publishes_and_stops_without_changing_ledger(self):
        before = self.snapshot()
        with subprocess.Popen([self.scripts / "ledger", "serve", "--db", self.db, "--port", "0"],
                              env=self.env, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(timeout=10), "server startup timed out")
                url = urlsplit(json.loads(process.stdout.readline())["url"])
                self.assertEqual((url.hostname, url.path), ("127.0.0.1", "/app"))
                self.assertIn(b"ledger-workbench", self.read_page(url.path, url.port)[0])
                self.assertEqual(json.loads(self.read_page("/api/session", url.port)[0])["revision"], 0)
                process.send_signal(signal.SIGINT)
                _, err = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, err)
            finally:
                if process.poll() is None:
                    process.kill()
        self.assertEqual(self.snapshot(), before)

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
