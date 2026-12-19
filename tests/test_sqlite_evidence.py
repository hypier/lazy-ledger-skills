"""Receipt fields used for matching must survive migration and restore with their types intact."""
import json

from test_sqlite_core import LedgerCase, sample
from ledger_core import backup, db, write


class Evidence(LedgerCase):
    def test_bad_deletion_evidence_is_rejected_before_publishing_a_book(self):
        self.save("active", items=[sample()])
        tables = {table: [db.decode(r) for r in self.conn.execute(f"SELECT * FROM {table}")]
                  for table in db.BUSINESS}
        target = self.root / "initial.db"
        old = dict(deleted_id="old", provider="bank", issuer="I", transaction_id="002",
                   file_hash="a" * 64, row=2)
        for value in ([dict(old, row=True)], [dict(old, file_hash="bad")], [dict(old, transaction_id="001")],
                      [old, dict(old, deleted_id="another")], {"row": 2}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "invalid_reference"):
                write.load_initial(target, tables, receipt=dict(historical_deletions=value))
            self.assertFalse(target.exists())

    def test_restore_rejects_invalid_or_unrelated_transfer_evidence(self):
        movement = sample(kind="transfer", to_account_id="K", row=2, source_type="expense")
        self.save("debit", "import", [movement], file_hash="b" * 64, controls={})
        source = backup.backup(self.conn, self.backups)
        target = self.root / "restored.db"
        payload = json.loads(source.read_bytes())
        del payload["sha256"]
        for side in (["bank/I", "001", "refund"], ["bank/I", "002", "expense"], ["bank/I", "001"]):
            payload["tables"]["operations"][-1]["receipt"]["transfer_sides"] = [side]
            source.write_text(db.canonical(dict(payload, sha256=db.digest(payload))))
            with self.subTest(side=side), self.assertRaisesRegex(ValueError, "backup_invalid"):
                backup.restore(source, target)
            self.assertFalse(target.exists())
