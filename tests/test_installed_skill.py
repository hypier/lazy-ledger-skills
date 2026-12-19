"""Exercise a temporary, extracted distribution without checkout imports or installation.

Only fixed UI, guided writes, projections, report JSON and SQLite backup interchange
are portable. Legacy profiles, plugins, proposals, Git history, schema extensions,
generative HTML and migration tools are outside this runtime.
"""
import hashlib
import json
import os
import select
import shutil
import subprocess
import zipfile
from http.client import HTTPConnection
from urllib.parse import urlsplit

from sqlite_entry_case import ROOT, ScratchCase, purchase
from package_skill import REQUIRED, ValidationError, package, validate


class InstalledSkillTest(ScratchCase):
    def source(self):
        root = self.root / "arbitrary-checkout-name"
        for rel in REQUIRED | {".skillignore"}:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, root / rel)
        return root

    def extract(self):
        archive, included = package(ROOT, self.root / "dist")
        self.assertIn("scripts/ledger_core/schema.sql", included)
        self.assertIn("scripts/ledger_core/adapters/commands.py", included)
        for retired in ("scripts/ledger_core/services/", "scripts/ledger_core/storage/",
                        "scripts/ledger_core/extensions/", "scripts/ledger_core/adapters/runtime_cli.py",
                        "scripts/ledger_audit.py", "scripts/bill_screenshot.py", "scripts/migrate"):
            self.assertFalse(any(p.startswith(retired) for p in included), retired)
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(bundle.namelist(), ["lazy-ledger/" + p for p in included])
            mode = bundle.getinfo("lazy-ledger/scripts/ledger").external_attr >> 16
            self.assertTrue(mode & 0o111)
            bundle.extractall(self.root / "extracted")
        self.scripts = self.root / "extracted/lazy-ledger/scripts"
        # Python's extractall does not apply UNIX permission bits.
        (self.scripts / "ledger").chmod(mode & 0o777)
        self.initialize()

    def test_packaged_local_server_serves_only_fixed_workbench_assets(self):
        self.extract()
        with subprocess.Popen([self.scripts / "ledger", "serve", "--db", self.db, "--port", "0"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              cwd=self.root, env=self.env) as server:
            try:
                self.assertTrue(select.select([server.stdout], [], [], 10)[0], "local server startup timed out")
                url = urlsplit(json.loads(server.stdout.readline())["url"])
                self.assertEqual((url.scheme, url.hostname, url.path), ("http", "127.0.0.1", "/app"))
                conn = HTTPConnection("127.0.0.1", url.port, timeout=5)
                try:
                    conn.request("GET", "/api/session")
                    self.assertEqual(json.loads(conn.getresponse().read())["book_id"], "demo")
                    for view in ("transactions", "accounts", "budget", "members", "summary", "reconcile", "work_funds"):
                        conn.request("GET", "/api/query?view=" + view)
                        response = conn.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(json.loads(response.read())["data"], self.query(view))
                    conn.request("GET", "/app")
                    page = conn.getresponse().read()
                    root = self.scripts.parent / "assets/openui"
                    for name, digest in json.loads((root / "build.json").read_bytes())["sha256"].items():
                        path = "/app/" + name
                        self.assertIn(path.encode(), page)
                        conn.request("GET", path)
                        self.assertEqual(hashlib.sha256(conn.getresponse().read()).hexdigest(), digest)
                    conn.request("GET", "/app/renderer.js")
                    self.assertEqual(conn.getresponse().status, 404)
                finally:
                    conn.close()
            finally:
                server.terminate()
                server.wait(timeout=5)

    def test_packaged_skill_runs_without_html_for_core_workflows(self):
        self.extract()
        self.record(purchase("28"), purchase("12", occurred_at="2032-11-02"))
        self.save("rule", dict(match_key="Bus", fixed_cents=300, confirm=True))
        parsed = self.parse()
        request = self.confirmed(self.request("import", **parsed))
        receipt = self.commit(request)
        self.assertEqual(receipt["controls"]["expense_cents"], 500)
        self.assertTrue(self.write(request)["replayed"])
        self.assertEqual(self.query()["total"], 3)
        self.assertFalse((self.root / "reports").exists())
        report = self.cli("query", "--view", "summary", "--start", "2032-11-01", "--end", "2032-12-01",
                          "--report", "summary.json")
        self.assertEqual(report["data"]["totals"]["expense"], 4500)
        self.assertEqual(json.loads((self.root / "reports/summary.json").read_text()), report)
        self.assertEqual(self.query("transactions", "--end", "2032-11-01")["total"], 0)
        self.assertEqual(self.sql("SELECT fixed_cents FROM merchant_rules"), [{"fixed_cents": 300}])
        self.reject(self.request("record", purchase("1"), purchase(None)), "invalid_amount")
        self.assertEqual(self.query()["total"], 3)
        target = self.root / "restored.sqlite"
        self.assertFalse((self.root / "backups").exists())
        name = self.cli("backup")["backup"]
        self.cli("restore", "--stdin", db=target, stdin=(self.root / "backups" / name).read_bytes())
        self.assertEqual(self.query(db=target), self.query())
        self.assertTrue(self.write(request, db=target)["replayed"])
        for old in ("proposal", "extension", "metadata-migrate", "schema", "history", "record",
                    "bill", "report", "request", "context", "import-tsv", "checkup", "group", "month-check"):
            with self.subTest(command=old):
                self.cli(old, code=2)
        self.assertEqual(self.query("summary"), report["data"])

    def test_packaging_rejects_filtered_required_runtime_resource(self):
        root = self.source()
        for resource in ("scripts/ledger_core/schema.sql", "scripts/ledger_server.py",
                         "scripts/ledger_core/adapters/commands.py", "assets/openui/workbench.*"):
            with self.subTest(path=resource):
                (root / ".skillignore").write_text("\n" + resource + "\n")
                with self.assertRaisesRegex(ValidationError, "filtered"):
                    validate(root)

    def test_only_runtime_files_and_referenced_workbench_assets_are_portable(self):
        root = self.source()
        for rel in ("book.sqlite", "book.sqlite-wal", "book.db-shm", "reports/result.json",
                    "data/profile.md", "references/local.md", "scripts/ledger_core/private.py",
                    "scripts/ledger_core/adapters/runtime_cli.py", "scripts/ledger_audit.py",
                    "scripts/migrate.py", "migration.zip", "migration/manifest.json", "backup.json",
                    "assets/openui/renderer.js", "assets/openui/test.sqlite3"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("PRIVATE_SENTINEL")
        archive, included = package(root, self.root / "dist")
        self.assertEqual(set(included), REQUIRED)
        with zipfile.ZipFile(archive) as bundle:
            for path in bundle.namelist():
                self.assertNotIn(b"PRIVATE_SENTINEL", bundle.read(path))
            prefix = "lazy-ledger/assets/openui/"
            manifest = json.loads(bundle.read(prefix + "build.json"))
            self.assertEqual(set(manifest["sha256"]), {"workbench.js", "workbench.css"})
            for name, digest in manifest["sha256"].items():
                self.assertEqual(hashlib.sha256(bundle.read(prefix + name)).hexdigest(), digest)
        with self.assertRaises(ValidationError):
            package(root, self.root / "dist")

    def test_missing_schema_and_linked_inputs_fail_before_packaging(self):
        root = self.source()
        alias = self.root / "alias"
        alias.symlink_to(root, target_is_directory=True)
        with self.assertRaisesRegex(ValidationError, "link"):
            validate(alias)
        schema = root / "scripts/ledger_core/schema.sql"
        outside = self.root / "other.sql"
        schema.rename(outside)
        with self.assertRaisesRegex(ValidationError, "schema.sql"):
            validate(root)
        schema.symlink_to(outside)
        with self.assertRaisesRegex(ValidationError, "link"):
            validate(root)
        schema.unlink()
        os.link(outside, schema)
        with self.assertRaisesRegex(ValidationError, "unsafe"):
            validate(root)
        schema.unlink()
        outside.rename(schema)
        (root / "assets").rename(self.root / "assets")
        (root / "assets").symlink_to(self.root / "assets", target_is_directory=True)
        with self.assertRaisesRegex(ValidationError, "link"):
            package(root, self.root / "dist")
        self.assertFalse((self.root / "dist").exists())

    def test_stale_workbench_and_nonportable_guidance_are_rejected(self):
        root = self.source()
        guide = root / "SKILL.md"
        guide.write_text(guide.read_text() + "\n[old](references/private.md#section)")
        with self.assertRaisesRegex(ValidationError, "missing references"):
            validate(root)
        shutil.copy2(ROOT / "SKILL.md", guide)
        (root / "assets/openui/workbench.js").write_text("changed")
        with self.assertRaisesRegex(ValidationError, "workbench.js"):
            validate(root)
