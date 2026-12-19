"""Black-box SQLite entry fixtures. Only explicit disposable paths and synthetic inputs."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def purchase(amount="3.17", **values):
    return dict(kind="expense", amount=amount, occurred_at="2032-11-01",
                date_only=True, merchant="Example") | values


def account(identity="H", **values):
    return dict(id=identity, name=identity, role="household", type="bank", opening_confirmed=True) | values


STATEMENT = b"occurred_at\ttype\tamount\tmerchant\n2032-11-03\texpense\t5\tBus\n"


class ScratchCase(unittest.TestCase):
    """Run a real wrapper from a clean environment, including when extracted."""
    scripts = ROOT / "scripts"

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.env = dict(HOME=str(self.root), TMPDIR=str(self.root),
                        PATH=str(Path(sys.executable).parent) + os.pathsep + os.defpath)
        self.db = self.root / "book.sqlite"
        self.revision = self.serial = 0

    def initialize(self):
        self.assertEqual(self.cli("init", "--book-id", "demo"), {"book_id": "demo", "revision": 0})

    def invoke(self, argv, stdin, cwd=None):
        result = subprocess.run([self.scripts / "ledger", *argv], input=stdin, capture_output=True,
                                cwd=cwd or self.root, env=self.env, timeout=15)
        return result.returncode, result.stdout, result.stderr

    def cli(self, command, *args, stdin=b"", code=0, db=None, cwd=None):
        argv = [command, *args]
        if db is not False:
            argv.extend(["--db", str(db or self.db)])
        if not isinstance(stdin, bytes):
            stdin = json.dumps(stdin).encode()
        status, out, err = self.invoke(argv, stdin, cwd)
        self.assertEqual(status, code, (argv, out, err))
        if not code:
            self.assertFalse(err, err)
        response = json.loads(out or err)
        if code:
            self.assertFalse(response["saved"])
            self.assertTrue(response["conflicts"])
        return response

    def query(self, view="transactions", *flags, **options):
        return self.cli("query", "--view", view, *flags, **options)["data"]

    def sql(self, sql, **options):
        return self.cli("sql", "--stdin", stdin=sql.encode(), **options)

    def request(self, action="record", *items, **fields):
        self.serial += 1
        req = dict(book_id="demo", expected_revision=self.revision, op_id=f"op-{self.serial}",
                   mode="preview", dry_run=True, action=action)
        if action not in ("delete", "undo"):
            req["items"] = list(items)
        return req | fields

    def write(self, req, **options):
        return self.cli("write", "--stdin", stdin=req, **options)

    def confirmed(self, req):
        preview = self.write(req)
        self.assertFalse(preview["saved"])
        self.assertEqual(preview["revision"], self.revision)
        self.assertTrue(preview["result_hash"])
        return dict(req, mode="confirm", dry_run=False, confirm=True, result_hash=preview["result_hash"])

    def commit(self, req):
        result = self.write(req)
        self.assertTrue(result["saved"])
        self.assertFalse(result["replayed"])
        self.assertEqual(result["revision"], self.revision + 1)
        self.assertEqual(result["result_hash"], req["result_hash"])
        self.revision = result["revision"]
        return result

    def save(self, action, *items, **fields):
        return self.commit(self.confirmed(self.request(action, *items, **fields)))

    def record(self, *items, **fields):
        return self.save("record", *items, **fields)["rows"]

    def reject(self, req, code=None):
        response = self.write(req, code=2)
        if code:
            self.assertEqual(response["conflicts"][0]["code"], code, response)
        self.assertEqual(self.cli("query", "--view", "transactions")["revision"], self.revision)
        return response["conflicts"][0]

    def parse(self, raw=STATEMENT):
        result = self.cli("parse", "--provider", "normalized", "--format", "tsv", "--stdin", stdin=raw)
        return {k: result[k] for k in ("items", "file_hash", "controls")}

    def snapshot(self):
        """Compare the contents of a scratch book before and after a request."""
        from ledger_core import db
        with closing(db.connect(self.db, readonly=True)) as conn:
            return {table: list(conn.execute(f"SELECT * FROM {table} ORDER BY {','.join(keys)}"))
                    for table, keys in db.KEYS.items()}


class LedgerCase(ScratchCase):
    """Use the same parser, JSON boundaries and exit codes without spawning per call."""
    def setUp(self):
        super().setUp()
        self.initialize()

    def invoke(self, argv, stdin, cwd=None):
        import ledger_tool
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin))), \
                redirect_stdout(out), redirect_stderr(err):
            code = ledger_tool.main(argv)
        return code, out.getvalue(), err.getvalue()
