"""The portable wrapper accepts explicit SQLite commands only.

Text parsing and ranking, history, screenshots, audit and browser launch aliases
retired. Pagination and lookup are now typed rows/total and read-only SQL.
"""
import os

from sqlite_entry_case import ScratchCase, account, purchase


class WrapperTest(ScratchCase):
    def test_wrapper_is_executable(self):
        self.assertTrue(os.access(self.scripts / "ledger", os.X_OK))

    def test_explicit_db_belongs_to_the_selected_command(self):
        self.initialize()
        self.save("account", account())
        self.assertEqual(self.query("accounts")["rows"][0]["id"], "H")
        self.cli("account", "list", "--json", code=2)

    def test_habit_and_bill_subcommands_are_retired(self):
        for command, option in (("habit", "memory"), ("bill", "show")):
            self.cli(command, option, code=2)
        self.assertFalse(self.db.exists())

    def test_audit_does_not_forward_to_an_external_script(self):
        self.cli("audit", "--json", code=2, db=False)
        self.assertFalse(self.db.exists())

    def test_screenshot_alias_is_retired(self):
        self.cli("shot", "--help", code=2, db=False)

    def test_open_alias_cannot_launch_a_browser(self):
        self.cli("open", "--help", code=2, db=False)
        self.cli("serve", "--open", code=2)

    def test_cwd_provides_no_default(self):
        nested = self.root / "scripts"
        nested.mkdir()
        self.cli("init", "--book-id", "demo", code=2, db=False, cwd=nested)
        self.assertEqual(list(self.root.rglob("*")), [nested])

    def test_environment_provides_no_default(self):
        self.env["LAZY_LEDGER_FILE"] = str(self.db)
        self.cli("init", "--book-id", "demo", code=2, db=False)
        self.assertFalse(self.db.exists())

    def test_explicit_db_is_not_overridden(self):
        other = self.root / "other.sqlite"
        self.env["LAZY_LEDGER_FILE"] = str(other)
        self.initialize()
        self.cli("query", "--view", "summary", "--ledger", str(other), code=2)
        self.assertTrue(self.db.exists())
        self.assertFalse(other.exists())


class ListTruncationTest(ScratchCase):
    def seed(self, count):
        self.initialize()
        self.record(*(purchase(str(i + 10), occurred_at=f"2032-11-{i + 1:02d}") for i in range(count)))

    def test_default_has_no_silent_truncation(self):
        self.seed(25)
        page = self.query()
        self.assertEqual((page["total"], len(page["rows"])), (25, 25))

    def test_limit_covers_everything(self):
        self.seed(5)
        page = self.query("transactions", "--limit", "5")
        self.assertEqual(page["total"], len(page["rows"]))

    def test_explicit_limit_is_reflected_in_total(self):
        self.seed(25)
        page = self.query("transactions", "--limit", "20")
        self.assertEqual((page["total"], len(page["rows"])), (25, 20))

    def test_period_is_half_open(self):
        self.seed(3)
        page = self.query("transactions", "--start", "2032-11-02", "--end", "2032-11-03")
        self.assertEqual([r["day"] for r in page["rows"]], ["2032-11-02"])

    def test_reader_can_detect_more_pages(self):
        self.seed(8)
        pages = [self.query("transactions", "--limit", "2", "--offset", str(i)) for i in range(0, 8, 2)]
        self.assertEqual({p["total"] for p in pages}, {8})
        self.assertEqual(len({r["id"] for p in pages for r in p["rows"]}), 8)

    def test_page_after_last_retains_total(self):
        self.seed(3)
        page = self.query("transactions", "--offset", "3")
        self.assertEqual((page["total"], page["rows"]), (3, []))

    def test_recent_five_report_full_total(self):
        self.seed(10)
        page = self.query("transactions", "--limit", "5")
        self.assertEqual(page["total"], 10)
        self.assertEqual([r["day"] for r in page["rows"]], [f"2032-11-{i:02d}" for i in range(10, 5, -1)])


class FindWithoutAmountTest(ScratchCase):
    def setUp(self):
        super().setUp()
        self.initialize()
        self.record(purchase(merchant="Cafe"), purchase("5", merchant="Metro", occurred_at="2032-11-02"))

    def test_find_matches_merchant_without_amount(self):
        self.assertEqual(self.sql("SELECT merchant FROM transactions WHERE merchant='Cafe'"), [{"merchant": "Cafe"}])

    def test_find_combines_amount_and_date(self):
        self.assertEqual(self.sql("SELECT merchant FROM transactions WHERE cents=317 AND day='2032-11-01'"),
                         [{"merchant": "Cafe"}])
        self.sql("DELETE FROM transactions", code=2)
        self.assertEqual(self.query()["total"], 2)

    def test_record_still_requires_an_amount(self):
        item = purchase(merchant="Missing")
        del item["amount"]
        self.reject(self.request("record", item), "invalid_amount")
