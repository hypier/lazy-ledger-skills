"""Retain the converter threat model at the supported SQLite boundary.

No user program, device grant or proposal is portable. Only built-in statement
parsers produce candidates, and a separate reviewed write accepts them. Check
the real entry points and distribution, without running legacy converter code.
"""
from contextlib import closing
import hashlib
import json
import sqlite3
import subprocess
import sys
import unittest
from urllib.parse import quote

from sqlite_entry_case import ROOT
from test_round3_api import Fixture
from package_skill import validate


class ExtensionTest(Fixture):
    source = b"occurred_at,type,amount,merchant\n2026-10-01,expense,12,Sample\n"
    route = "parse?provider=normalized&format=csv"

    def test_candidate_validation_enable_proposal_tamper_and_device_grant(self):
        # Even a local file claiming a grant cannot enable an extension.
        grant = self.root / "extensions-local.json"
        grant.write_text('{"bank-csv@1.0.0":{"enabled":true,"validated":"local-only"}}')
        manifest = self.root / "manifest.json"
        manifest.write_text('{"id":"bank-csv","version":"1.0.0","entrypoint":"fixture.txt"}')
        before = self.snapshot()
        entries = set(self.root.iterdir())
        files = {p: p.read_bytes() for p in (grant, manifest)}
        for args in (("extension", "register", "--manifest", str(manifest)),
                     ("extension", "validate", "--id", "bank-csv", "--version", "1.0.0"),
                     ("extension", "enable", "--id", "bank-csv", "--version", "1.0.0"),
                     ("extension", "run", "--id", "bank-csv", "--version", "1.0.0"),
                     ("proposal", "commit", "--input", str(manifest))):
            self.cli(*args, code=2)
        parsed = self.http("POST", self.route, self.source)
        self.assertEqual(parsed["file_hash"], hashlib.sha256(self.source).hexdigest())
        self.assertEqual(parsed["items"][0]["amount"], "12.00")
        req = self.request("import", **parsed)
        reviewed = self.confirmed(req)
        self.assertEqual(set(self.root.iterdir()), entries)
        tampered = dict(reviewed, items=[dict(req["items"][0], amount="12.01")])
        self.reject(tampered, "result_mismatch")
        self.assertEqual(self.snapshot(), before)
        # The rejected commit opened a real writer. Apple retains both
        # SQLite sidecars on close even when the transaction rolls back.
        wal = self.root / (self.db.name + "-wal")
        shm = self.root / (self.db.name + "-shm")
        if wal.exists():
            with closing(sqlite3.connect(":memory:")) as probe:
                self.assertTrue(probe.execute("SELECT sqlite_source_id()").fetchone()[0].endswith("aapl"))
            self.assertEqual(wal.stat().st_size, 0)
            self.assertEqual(shm.stat().st_size, 32768)
            entries.update((wal, shm))
        self.assertEqual(set(self.root.iterdir()), entries)
        self.assertEqual({p: p.read_bytes() for p in files}, files)
        saved = self.http("POST", "write", reviewed)
        self.assertTrue(saved["saved"])
        self.assertEqual([r["cents"] for r in saved["rows"]], [1200])
        self.assertTrue(self.write(reviewed)["replayed"])
        self.assertEqual(self.query()["total"], 1)
        self.assertNotIn(b"local-only", self.snapshot())
        self.assertNotIn("extensions", self.http("GET", "session"))

    def test_invalid_financial_fixture_cannot_be_enabled(self):
        before = self.snapshot()
        for amount in (b"-1", b"0", b"12.001"):
            raw = self.source + b"2026-10-02,expense," + amount + b",PRIVATE_CELL\n"
            result = self.http("POST", self.route, raw, status=400)
            self.assertEqual(result["conflicts"], [{"code": "invalid_amount", "row": 3}])
            self.assertNotIn("PRIVATE_CELL", json.dumps(result))
            self.assertNotIn("items", result)
        parsed = self.http("POST", self.route, self.source)
        req = self.request("import", **parsed)
        req["controls"]["expense_cents"] = 1199
        self.reject(req, "control_mismatch")
        req["items"][0]["amount"] = "-1"
        self.reject(req, "invalid_amount")
        self.assertEqual(self.snapshot(), before)

    def test_missing_sandbox_never_falls_back(self):
        # The package cannot even import the runner. With no external programs
        # on PATH a built-in parser still works, and unknown providers fail.
        _, files = validate(ROOT)
        self.assertFalse(any("extension" in path or "proposal" in path for path in files))
        before = self.snapshot()
        empty = self.root / "empty"
        empty.mkdir()
        for provider, code in (("normalized", 0), ("bank-csv", 2)):
            result = subprocess.run(
                [sys.executable, "-IB", self.scripts / "ledger_tool.py", "parse", "--db", self.db,
                 "--provider", provider, "--format", "csv", "--stdin"],
                cwd=self.root, env=dict(self.env, PATH=str(empty)), input=self.source,
                capture_output=True, timeout=5)
            self.assertEqual(result.returncode, code, result.stderr)
            if code:
                self.assertEqual(json.loads(result.stderr)["conflicts"], [{"code": "invalid_request", "row": 1}])
                self.assertFalse(result.stdout)
            else:
                self.assertEqual(json.loads(result.stdout), self.http("POST", self.route, self.source))
        self.assertEqual(list(empty.iterdir()), [])
        self.assertEqual(self.snapshot(), before)

    def test_real_sandbox_denies_files_network_and_process_creation(self):
        # No sandbox invocation is supported. The actual server rejects each
        # requested capability before parsing and never accepts a code bundle.
        secret = self.root / "secret.txt"
        secret.write_text("PRIVATE_SENTINEL")
        target = self.root / "outside.txt"
        before = self.snapshot()
        entries = set(self.root.iterdir())
        for options in ({"path": str(secret)}, {"output": str(target)}, {"network": True},
                        {"entrypoint": "fixture.txt"}, {"permissions": {"writes": "scratch-only"}}):
            with self.subTest(options=list(options)):
                error = self.http("POST", self.route, self.source, status=400,
                                  **{"X-Ledger-Options": quote(json.dumps(options))})
                self.assertEqual(error["conflicts"], [{"code": "invalid_request"}])
                self.assertNotIn("PRIVATE_SENTINEL", json.dumps(error))
                self.assertNotIn(str(self.root), json.dumps(error))
        self.http("POST", "extensions/run", {"id": "demo"}, status=404)
        self.http("POST", "write", self.request("extension", {"entrypoint": "fixture.txt"}), status=400)
        oversized = self.source + b" " * 5_000_001
        result = self.cli("parse", "--provider", "normalized", "--format", "csv", "--stdin",
                          stdin=oversized, code=2)
        self.assertEqual(result["conflicts"], [{"code": "invalid_request"}])
        self.assertFalse(target.exists())
        self.assertEqual(secret.read_text(), "PRIVATE_SENTINEL")
        self.assertEqual(set(self.root.iterdir()), entries)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
