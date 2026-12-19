"""Portable recovery moved from remote Git to private, standalone JSON archives."""

import json
import stat
import unittest

from sqlite_entry_case import LedgerCase, purchase
from ledger_core import db


class RemoteRestoreTest(LedgerCase):
    def setUp(self):
        super().setUp()
        self.initial_files = {file.name.removeprefix(self.db.name) for file in self.root.iterdir()}
        self.assertTrue(self.initial_files <= {"", "-wal"})
        self.record(purchase("12"))
        (self.root / "extension-permissions-local.json").write_text('{"token":"local-only"}')
        (self.root / "source-attachment").write_text("private-attachment")
        self.destination = self.root / "new"
        self.destination.mkdir(mode=0o700)
        self.target = self.destination / "restored.sqlite"

    def restore(self, raw, error=None):
        result = self.cli("restore", "--stdin", stdin=raw, db=self.target, code=2 if error else 0)
        if error:
            self.assertEqual(result["conflicts"][0]["code"], error)
        else:
            self.assertTrue(result["restored"])

    def test_preview_and_new_device_recovery_do_not_upload_or_inherit_permissions(self):
        raw = self.snapshot()
        preview = json.loads(raw)
        self.assertFalse(self.target.exists())
        self.assertEqual(preview["book_id"], "demo")
        self.assertNotIn(b"local-only", raw)
        self.assertNotIn(b"private-attachment", raw)
        self.restore(raw)
        self.assertEqual(set(self.destination.iterdir()),
                         {self.destination / (self.target.name + suffix) for suffix in self.initial_files})
        self.assertEqual(self.sql("SELECT book_id FROM meta", db=self.target), [{"book_id": "demo"}])
        self.assertEqual(self.query(db=self.target)["rows"][0]["cents"], 1200)
        self.restore(raw, "unsafe_path")
        self.assertEqual(self.query(db=self.target), self.query())

    def test_restore_after_install_interrupt_finishes_from_journal(self):
        # Restore now stages and publishes atomically. A failure after rows are loaded
        # must leave no destination or stale journal and permit a clean retry.
        raw = self.snapshot()
        damaged = json.loads(raw)
        damaged["tables"]["transactions"][0]["cents"] = 1199
        self.restore(self.reseal(damaged), "backup_invalid")
        self.assertEqual(list(self.destination.iterdir()), [])
        self.restore(raw)
        self.assertEqual(self.query(db=self.target)["rows"][0]["cents"], 1200)
        self.assertFalse((self.destination / "pending.json").exists())

    @staticmethod
    def reseal(payload):
        payload.pop("sha256")
        return db.canonical(dict(payload, sha256=db.digest(payload))).encode()

    def test_remote_identity_and_preview_change_are_rejected(self):
        raw = self.snapshot()
        for key, value in (("book_id", "other"), ("revision", 9)):
            with self.subTest(key=key):
                modified = dict(json.loads(raw), **{key: value})
                self.restore(self.reseal(modified), "backup_invalid")
                self.assertFalse(self.target.exists())
        self.restore(raw.replace(b"Example", b"Altered"), "backup_invalid")
        self.assertFalse(self.target.exists())

    def test_remote_extra_files_are_rejected_before_checkout(self):
        payload = json.loads(self.snapshot())
        payload["tables"]["unrelated"] = [{"file": "../outside"}]
        payload["counts"]["unrelated"] = 1
        self.restore(self.reseal(payload), "backup_invalid")
        self.assertEqual(list(self.destination.iterdir()), [])
        self.assertFalse((self.root / "outside").exists())

    def test_private_provider_creation_is_explicit_and_visibility_verified(self):
        directory = self.root / "backups"
        self.assertFalse(directory.exists())
        raw = self.snapshot()
        archive, = directory.iterdir()
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(archive.stat().st_mode), 0o600)
        self.destination.chmod(0o755)
        self.restore(raw, "unsafe_path")
        self.assertFalse(self.target.exists())
        self.destination.chmod(0o700)
        self.restore(raw)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
