"""Explicit SQLite selection, transaction pagination and read-only lookup."""
from sqlite_entry_case import LedgerCase, ScratchCase, account, purchase


class WrapperTest(ScratchCase):
    def test_only_an_explicit_db_selects_the_book(self):
        nested = self.root / "scripts"
        nested.mkdir()
        self.cli("init", "--book-id", "demo", code=2, db=False, cwd=nested)
        other = self.root / "other.sqlite"
        self.env["LAZY_LEDGER_FILE"] = str(other)
        self.cli("init", "--book-id", "demo", code=2, db=False)
        self.assertEqual(list(self.root.rglob("*")), [nested])

        self.initialize()
        self.save("account", account())
        self.assertEqual(self.query("accounts")["rows"][0]["id"], "H")
        self.cli("query", "--view", "summary", "--ledger", str(other), code=2)
        self.assertTrue(self.db.exists())
        self.assertFalse(other.exists())


class TransactionQueryTest(LedgerCase):
    def test_pagination_preserves_order_and_total(self):
        self.record(*(purchase(str(i + 9), occurred_at=f"2032-11-{i:02d}") for i in range(1, 26)))
        full = self.query()
        self.assertEqual(full["total"], 25)
        self.assertEqual([r["day"] for r in full["rows"]], [f"2032-11-{i:02d}" for i in range(25, 0, -1)])
        for limit, offset in ((25, 0), (5, 0), (20, 5), (5, 25)):
            with self.subTest(limit=limit, offset=offset):
                page = self.query("transactions", "--limit", str(limit), "--offset", str(offset))
                self.assertEqual(page["total"], 25)
                self.assertEqual(page["rows"], full["rows"][offset:offset + limit])

    def test_period_is_half_open(self):
        self.record(purchase(), purchase("5", occurred_at="2032-11-02"), purchase("7", occurred_at="2032-11-03"))
        page = self.query("transactions", "--start", "2032-11-02", "--end", "2032-11-03")
        self.assertEqual([r["day"] for r in page["rows"]], ["2032-11-02"])

    def test_lookup_is_read_only_and_only_record_requires_amount(self):
        self.record(purchase(merchant="Cafe"), purchase("5", merchant="Metro", occurred_at="2032-11-02"))
        for where in ("merchant='Cafe'", "cents=317 AND day='2032-11-01'"):
            self.assertEqual(self.sql("SELECT merchant FROM transactions WHERE " + where), [{"merchant": "Cafe"}])
        before = self.db.read_bytes()
        self.sql("DELETE FROM transactions", code=2)
        self.assertEqual(self.db.read_bytes(), before)
        item = purchase(merchant="Missing")
        del item["amount"]
        self.reject(self.request("record", item), "invalid_amount")
        self.assertEqual(self.query()["total"], 2)
