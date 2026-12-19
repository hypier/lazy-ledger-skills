"""End-to-end synthetic writes and reads using the real SQLite components."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
import sqlite3
import sys
import threading

from test_sqlite_core import LedgerCase, sample
from ledger_core import backup, db, match, query, write


class Statements(LedgerCase):
    def parse(self, csv, provider="normalized", **options):
        path = self.root / "statement.csv"
        path.write_text(csv, encoding="utf-8")
        return match.parse_statement(path, provider=provider, options=options)

    def test_normalized_zone_same_file_replay_weak_decisions_and_tombstone(self):
        header = "occurred_at,type,amount,merchant,source_tz\n"
        csv = header + "2032-10-31T16:01:03,expense,3.17,shop,UTC\n"
        parsed = self.parse(csv, account_id="H")
        original = deepcopy(parsed)
        request = self.confirmed("first", "import", **parsed)
        row = write.write(request, False, conn=self.conn)["rows"][0]
        self.assertEqual((row["day"], row["at_us"], row["precision"]), ("2032-11-01", 1982851263000000, 0))
        self.assertEqual(row["refs"], [dict(namespace="row/" + parsed["file_hash"], ref="2")])
        self.assertEqual(parsed, original)
        replay = self.save("same-file", "import", **parsed)
        self.assertEqual(replay["dispositions"][0]["status"], "existing")
        self.assertEqual(replay["balance_delta"]["H"], 0)
        similar = self.parse(csv + "\n", account_id="H")
        self.assertEqual(self.code(self.preview("weak", "import", **similar)), "likely_duplicate")
        self.save("delete", "delete", tx_id=row["id"])
        tomb = self.preview("blocked", "import", **parsed)
        self.assertEqual(self.code(tomb), "deleted_match")
        self.assertEqual(tomb["conflicts"][0]["blocking_op_ids"], ["delete"])
        self.assertEqual(self.code(self.preview("weak", "import", **similar)), "likely_duplicate")
        parsed = deepcopy(parsed)
        parsed["items"][0]["skip"] = True
        self.assertEqual(self.save("skip", "import", **parsed)["dispositions"][0]["status"], "skipped")
        self.assertEqual(self.view("transactions")["total"], 0)
        self.assertTrue(write.write(request, False, conn=self.conn)["replayed"])
        self.undo("delete")
        similar["items"][0]["distinct_from"] = [row["id"]]
        self.save("distinct", "import", **similar)
        self.assertEqual(self.view("summary")["totals"]["expense"], 634)
        self.roundtrip()

    def test_authoritative_same_second_controls_cancel_and_undo_batch(self):
        csv = ("共3笔\n支出：2笔，6.34元\n交易时间,交易单号,当前状态,收/支,金额\n"
               "2032-11-01 00:01:03,0001,支付成功,支出,3.17\n"
               "2032-11-01 00:01:03,0002,支付成功,支出,3.17\n"
               "2032-11-01 00:01:03,0003,交易关闭,支出,1.23\n")
        parsed = self.parse(csv, "wechat", account_id="H")
        for field in ("count", "expense_cents"):
            other = deepcopy(parsed)
            other["controls"][field] -= 1
            self.assertEqual(self.code(self.preview("bad", "import", **other)), "control_mismatch")
        result = self.save("batch", "import", **parsed)
        self.assertEqual(result["controls"]["expense_cents"], 634)
        self.assertEqual([r["status"] for r in result["dispositions"]], ["new", "new", "cancelled"])
        first, second = result["rows"]
        self.assertNotEqual(first["id"], second["id"])
        changed = self.parse(csv.replace("0001", "0002"), "wechat", account_id="K")
        self.assertEqual(self.code(self.preview("same-ref", "import", **changed)), "source_conflict")
        self.save("drop", "delete", tx_id=first["id"])
        self.assertEqual(self.code(self.preview("again", "import", **parsed)), "deleted_match")
        self.assertEqual(self.code(self.preview("early", "undo", target_op_id="batch")), "undo_conflict")
        self.undo("drop")
        self.assertEqual(self.view("summary")["counts"]["expense"], 2)
        self.undo("batch")
        self.assertEqual(self.view("transactions")["total"], 0)
        self.roundtrip()

    def test_bank_controls_keep_repayment_out_of_household_spending(self):
        parsed = self.parse("共2笔\n支出：2笔，4.17元\n"
                            "交易日期,摘要,支出金额,收入金额,流水号,account_id,to_account_id\n"
                            "2032-11-01,信用卡还款,3.17,,001,H,K\n"
                            "2032-11-02,信用卡还款手续费,1.00,,002,H,\n", "bank", issuer="I")
        receipt = self.save("import", "import", **parsed)
        self.assertEqual(receipt["controls"]["expense_cents"], 417)
        self.assertEqual(receipt["balance_delta"], {"H": -417, "K": 317})
        self.assertEqual(receipt["stats_delta"]["expense"], 100)
        self.assertEqual(self.view("summary")["totals"], dict(income=0, expense=100, refund=0, net=-100))

    def test_card_and_platform_both_orders_link_then_undo(self):
        bank = self.parse("入账时间,交易说明,入账金额,交易性质,交易号\n2032-11-02 05:00:00,shop,3.17,消费,0001\n",
                          "credit", account_id="H", issuer="I")
        platform = self.parse("交易时间,交易单号,收/支,金额\n2032-10-31T16:01:03.125000Z,0002,支出,3.17\n", "wechat")
        for n, (a, b) in enumerate(((bank, platform), (platform, bank))):
            one, two = f"first-{n}", f"second-{n}"
            original = self.save(one, "import", **a)["rows"][0]
            self.assertEqual(self.code(self.preview(two, "import", **b)), "likely_duplicate")
            pair = deepcopy(b)
            pair["items"][0]["link_to"] = original["id"]
            linked = self.save(two, "import", **pair)
            self.assertEqual(linked["dispositions"][0]["status"], "link")
            self.assertEqual(linked["stats_delta"]["expense"], 0)
            row, = self.view("transactions")["rows"]
            self.assertEqual((row["id"], row["channel"], row["account_id"]), (original["id"], "wechat", "H"))
            self.assertEqual((row["day"], row["at_us"], row["precision"]), ("2032-11-01", 1982851263125000, 6))
            self.assertEqual(self.view("accounts")["totals"]["owned"], -317)
            self.assertEqual(row["allocations"], original["allocations"])
            for suffix, packet in (("a", a), ("b", b)):
                again = self.preview(f"again-{n}-{suffix}", "import", **packet)
                self.assertEqual(again["dispositions"][0]["status"], "existing", again)
            self.assertEqual(self.code(self.preview("early", "undo", target_op_id=one)), "undo_conflict")
            self.assertEqual(self.undo(two)["rows"][0], original)
            self.undo(one)
        self.roundtrip()

    def test_precision_upgrade_reversal_and_edit(self):
        day = "2032-11-01"
        tx = self.save("day", items=[sample()])["rows"][0]
        self.assertIsNone(tx["at_us"])
        for suffix, precision in (("T00:01", -1), ("T00:01:03", 0), ("T00:01:03.125", 3),
                                  ("T00:01:03.125000", 6)):
            row = sample(occurred_at=day + suffix, date_only=False)
            result = self.save("upgrade" + suffix, items=[row])
            self.assertEqual(result["rows"][0]["precision"], precision)
            self.assertEqual(result["rows"][0]["id"], tx["id"])
            self.assertEqual(self.preview("again", items=[sample()])["rows"][0]["precision"], precision)
        self.save("note", "edit", [dict(tx_id=tx["id"], note="retained")])
        coarse = self.undo("upgradeT00:01:03.125000")["rows"][0]
        self.assertEqual((coarse["precision"], coarse["note"]), (3, "retained"))
        self.assertEqual(self.code(self.preview("mismatch", items=[sample(occurred_at="2032-02-31")])), "invalid_time")
        self.assertEqual(self.code(self.preview("missing", items=[sample("next", link_to="missing")])), "tx_not_found")
        self.assertEqual(self.view("transactions")["total"], 1)

    def test_weak_derived_locator_does_not_force_identity(self):
        csv = ("occurred_at,type,amount,source_transaction_id\n"
               "2032-11-01,expense,3.17,locator\n2032-11-01,expense,3.17,locator\n")
        parsed = self.parse(csv, account_id="H")
        weak = self.preview("batch", "import", **parsed)
        self.assertEqual(self.code(weak), "likely_duplicate")
        parsed["items"][1]["distinct_from"] = weak["conflicts"][0]["candidates"]
        result = self.save("batch", "import", **parsed)
        self.assertEqual(result["balance_delta"]["H"], -634)
        replay = self.preview("again", "import", **parsed)
        self.assertEqual([d["status"] for d in replay["dispositions"]], ["existing", "existing"])


def part(kind, cents, parent=None, **fields):
    result = dict(kind=kind, part=kind, cents=cents, **fields)
    if parent:
        result.update(parent_tx=parent[0], parent_part=parent[1])
    return result


def movement(name, kind, day, *parts, **fields):
    cents = sum(a["cents"] for a in parts)
    return sample(name, kind=kind, occurred_at="2032-" + day, amount=f"{cents // 100}.{cents % 100:02}",
                  allocations=list(parts), **{"excluded_from_totals": True, "work_source": "org", **fields})


class Funding(LedgerCase):
    def book(self, op, item):
        preview = self.preview(op, items=[item])
        self.assertEqual(preview["conflicts"], [])
        saved = self.save(op, items=[item])
        for key in ("rows", "balance_delta", "allocation_delta", "stats_delta", "result_hash"):
            self.assertEqual(saved[key], preview[key])
        return saved["rows"][0]["id"]

    def reject(self, op, item, expected, action="record"):
        rev = db.revision(self.conn)
        self.assertEqual(self.code(self.preview(op, action, [item])), expected)
        req = self.request(op, action, [item], mode="confirm", result_hash="bad", confirm=True)
        self.assertEqual(self.code(write.write(req, False, conn=self.conn)), expected)
        self.assertEqual(db.revision(self.conn), rev)

    def test_direct_custody_and_refund_reuse_history(self):
        incoming = self.book("receive", movement("receive", "income", "11-01", part("custody", 50000)))
        paid = self.book("pay", movement("pay", "expense", "11-02", part("pay", 20000, (incoming, "custody"))))
        rf = movement("refund", "refund", "12-02", part("pay_refund", 10000, (paid, "pay")), original_id=paid)
        self.book("refund", rf)
        self.assertEqual(self.view("work_funds", end="2032-12-01")["totals"]["custody_open"], 30000)
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 40000)
        self.reject("over-refund", movement("excess", "refund", "12-03", part("pay_refund", 10001, (paid, "pay")),
                                            original_id=paid), "refund_exceeded")
        close = movement("return", "expense", "12-04", part("return", 40000, (incoming, "custody")))
        self.reject("too-early", dict(close, occurred_at="2032-12-01"), "settlement_exceeded")
        self.reject("wrong-card", dict(close, account_id="K"), "route_mismatch")
        self.reject("wrong-source", dict(close, work_source="other"), "route_mismatch")
        self.book("close", close)
        work = self.view("work_funds")
        self.assertEqual((work["household_balance"], work["owned"], work["totals"]["custody_open"]), (0, 0, 0))
        self.assertEqual(self.view("summary")["totals"], dict(income=0, expense=0, refund=0, net=0))
        early = self.preview("reverse", "undo", target_op_id="refund")
        self.assertEqual(self.code(early), "undo_conflict")
        self.assertEqual(early["conflicts"][0]["blocking_op_ids"], ["close"])
        self.roundtrip()
        for op, expected in (("close", 40000), ("refund", 30000), ("pay", 50000), ("receive", 0)):
            self.undo(op)
            self.assertEqual(self.view("work_funds")["totals"]["custody_open"], expected)

    def test_work_account_split_and_return(self):
        self.direct("work", "account", [dict(id="W", name="work", role="work", type="bank")])
        self.direct("people", "settings", [dict(members={"M1": "one", "M2": "two"})])
        source = movement("transfer", "transfer", "11-01", part("earned", 400, member_id="M1"),
                          part("custody", 500), account_id="W", to_account_id="H")
        preview = self.preview("split", items=[source])
        self.assertEqual(preview["balance_delta"], {"W": -900, "H": 900})
        self.assertEqual(preview["allocation_delta"], {"earned": 400, "custody": 500})
        stats = preview["stats_delta"]
        self.assertEqual((stats["owned"], stats["income"], stats["custody_open"]), (400, 400, 500))
        self.assertEqual(stats["members"]["M1"]["income"], 400)
        root = self.book("split", source)
        self.reject("role", dict(tx_id=root, work_source="other", allocations=[part("custody", 899)]),
                    "invalid_allocation", "split")
        self.book("pay", movement("pay", "expense", "11-03", part("pay", 200, (root, "custody"))))
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 300)
        self.reject("edit", dict(tx_id=root, amount="10.00"), "settlement_exists", "edit")
        close = movement("close", "transfer", "12-01", part("return", 300, (root, "custody")), to_account_id="W")
        self.reject("wrong", dict(close, to_account_id="K"), "route_mismatch")
        self.book("close", close)
        work = self.view("work_funds")
        self.assertEqual((work["income"], work["owned"], work["totals"]["custody_open"]), (400, 400, 0))
        self.assertEqual(self.view("accounts")["totals"]["owned"], 400)
        self.roundtrip()

    def test_mixed_partial_refunds_preserve_cash_month_and_personal_budget(self):
        self.direct("people", "settings", [dict(members={"M1": "one"}, categories={"meal": "food"})])
        self.direct("limit", "budget", [dict(category="food", cents=300)])
        root = self.book("in", movement("in", "income", "11-01", part("custody", 500)))
        buy = movement("buy", "expense", "11-02", part("pay", 400, (root, "custody")),
                       part("expense", 120, member_id="M1"), excluded_from_totals=False, category="meal")
        paid = self.book("buy", buy)
        self.book("return", movement("return", "expense", "11-03", part("return", 100, (root, "custody"))))
        period = dict(start="2032-11-01", end="2032-12-01")
        november = self.view("summary", **period)
        self.assertEqual(november["budgets"]["2032-11"], {"": 120, "meal": 120, "food": 120})
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 0)
        partial = movement("r1", "refund", "12-01", part("pay_refund", 120, (paid, "pay")),
                           part("refund", 50, (paid, "expense"), member_id="M1"), original_id=paid,
                           excluded_from_totals=False)
        trial = self.preview("r1", items=[partial])
        self.assertEqual(trial["balance_delta"]["H"], 170)
        self.assertEqual(trial["stats_delta"]["members"]["M1"]["refund"], 50)
        self.assertEqual((trial["stats_delta"]["owned"], trial["stats_delta"]["custody_open"]), (50, 120))
        self.book("r1", partial)
        self.reject("extra", movement("extra", "refund", "12-02",
                                     part("refund", 71, (paid, "expense"), member_id="M1"),
                                     original_id=paid, excluded_from_totals=False), "refund_exceeded")
        self.book("r2", movement("r2", "refund", "12-02", part("pay_refund", 80, (paid, "pay")), original_id=paid))
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 200)
        self.book("final", movement("final", "expense", "12-03", part("return", 200, (root, "custody"))))
        self.assertEqual(self.view("summary", **period), november)
        self.assertEqual(self.view("budget", **period)["rows"][0]["spent"], 120)
        self.assertEqual(self.view("accounts")["totals"]["owned"], -70)
        self.assertEqual(self.view("summary")["totals"], dict(income=0, expense=120, refund=50, net=-70))
        self.assertEqual(self.view("summary", start="2032-12-01")["totals"]["refund"], 50)
        self.roundtrip()

    def test_same_day_evidence_required_and_reuse_time(self):
        root = self.book("in", movement("in", "income", "11-01", part("custody", 100), day_order=1))
        pay = movement("pay", "expense", "11-01", part("pay", 100, (root, "custody")))
        self.reject("missing", pay, "invalid_order")
        self.reject("equal", dict(pay, day_order=1), "invalid_order")
        paid = self.book("pay", dict(pay, day_order=2))
        self.book("refund", movement("refund", "refund", "11-01", part("pay_refund", 100, (paid, "pay")),
                                     original_id=paid, day_order=4))
        repay = movement("reuse", "expense", "11-01", part("return", 100, (root, "custody")))
        self.reject("before", dict(repay, day_order=3), "settlement_exceeded")
        self.book("reuse", dict(repay, day_order=5))
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 0)
        self.roundtrip()

    def test_concurrent_payments_serialize_and_recheck_remaining_capacity(self):
        root = self.book("in", movement("in", "income", "11-01", part("custody", 500)))
        requests = [self.confirmed(name, items=[
            movement(name, "expense", "11-02", part("pay", 400, (root, "custody")))
        ]) for name in ("a", "b")]
        barrier = threading.Barrier(2)

        def commit(req):
            with closing(db.connect(self.path)) as conn:
                barrier.wait(timeout=5)
                return write.write(req, False, conn=conn)

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(commit, requests))
        self.assertEqual([self.code(r) for r in results if not r["saved"]], ["stale_revision"])
        loser = next(req for req, r in zip(requests, results) if not r["saved"])
        self.reject(loser["op_id"], loser["items"][0], "settlement_exceeded")
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 100)
        self.assertEqual(self.view("transactions")["total"], 2)
        self.roundtrip()

    def test_readonly_sql_on_dedicated_connection(self):
        self.book("expense", sample())
        with closing(db.connect(self.path, readonly=True)) as ro:
            self.assertEqual(ro.execute("PRAGMA query_only").fetchone()[0], 1)
            sql = "SELECT sum(cents) AS gross FROM transactions WHERE kind=?"
            self.assertEqual(query.read_sql(ro, sql, ("expense",)), [dict(gross=317)])
            for statement in ("UPDATE meta SET book_id='other'", "PRAGMA query_only=0", "ATTACH ':memory:' AS ext",
                              "SELECT 1; SELECT 2", "SELECT * FROM sqlite_schema", "SELECT * FROM pragma_database_list",
                              "SELECT load_extension('x')", "WITH x AS (SELECT 1) DELETE FROM transactions"):
                with self.subTest(statement=statement), self.assertRaisesRegex(ValueError, "read_only"):
                    query.read_sql(ro, statement)
            self.assertEqual(ro.total_changes, 0)
            if sys.version_info < (3, 11):
                with self.assertRaisesRegex(sqlite3.DatabaseError, "not authorized"):
                    ro.execute("PRAGMA query_only=OFF")
            else:
                ro.execute("PRAGMA query_only=OFF")
                with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                    ro.execute("DELETE FROM transactions")
        # Python 3.9 keeps a restrictive idle authorizer after read_sql.
        # Exercise the URI protection alone on a fresh connection.
        with closing(db.connect(self.path, readonly=True)) as ro:
            ro.execute("PRAGMA query_only=OFF")
            self.assertEqual(ro.execute("PRAGMA query_only").fetchone()[0], 0)
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("DELETE FROM transactions")
        self.assertEqual(self.view("transactions")["total"], 1)

    def test_edit_and_undo_must_revalidate_full_chain(self):
        tx = self.book("purchase", sample("buy", account_id=None, occurred_at="2032-11-02"))
        self.reject("invalid", dict(tx_id=tx, work_source="org"), "route_mismatch", "edit")
        self.save("funding-account", "link", [dict(tx_id=tx, account_id="H")])
        root = self.book("in", movement("in", "income", "11-01", part("custody", 317)))
        self.save("settle", "settle", [dict(tx_id=tx, work_source="org", excluded_from_totals=True,
                                             allocations=[part("pay", 317, (root, "custody"))])])
        self.assertEqual(self.code(self.preview("invalid-undo", "undo", target_op_id="funding-account")),
                         "route_mismatch")
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 0)
        self.undo("settle")
        self.assertIsNone(self.undo("funding-account")["rows"][0]["account_id"])
        self.roundtrip()

    def test_load_and_restore_reject_invalid_routes_even_with_valid_digest(self):
        root = self.book("in", movement("in", "income", "11-01", part("custody", 500)))
        self.book("pay", movement("pay", "expense", "11-02", part("pay", 200, (root, "custody"))))
        package = json.loads(backup.backup(self.conn, self.backups).read_bytes())
        tables = {t: package["tables"][t] for t in db.BUSINESS}
        loaded = self.root / "offline.db"
        write.load_initial(loaded, tables, receipt={"source_count": 2})
        with closing(db.connect(loaded, readonly=True)) as other:
            out = backup.backup(other, self.backups)
        payload = json.loads(out.read_bytes())
        for tx in payload["tables"]["transactions"]:
            if tx["kind"] == "expense":
                tx["account_id"] = "K"
        payload.pop("sha256")
        out.write_text(db.canonical(dict(payload, sha256=db.digest(payload))))
        target = self.root / "wrong.db"
        with self.assertRaisesRegex(ValueError, "backup_invalid"):
            backup.restore(out, target)
        with self.assertRaisesRegex(ValueError, "route_mismatch"):
            write.load_initial(target, {t: payload["tables"][t] for t in db.BUSINESS}, receipt={})
        self.assertFalse(target.exists())
        self.assertEqual(self.view("work_funds")["totals"]["custody_open"], 300)

    def test_recognition_and_category_changes_are_in_preview_and_undo(self):
        item = movement("loss", "expense", "11-01", part("expense", 80, recognized_on="2032-12-02"),
                        part("neutral", 20), work_source=None, category="loss", excluded_from_totals=False)
        self.book("loss", item)
        self.assertEqual(self.view("summary", end="2032-12-01")["totals"]["expense"], 0)
        self.assertEqual(self.view("summary", start="2032-12-01")["totals"]["expense"], 80)
        self.assertEqual(self.view("accounts", end="2032-12-01")["totals"]["owned"], -100)
        result = self.save("categories", "settings", [dict(categories={"loss": "misc"})])
        self.assertEqual(result["stats_delta"]["budgets"]["2032-12"]["misc"], 80)
        self.assertEqual(self.view("summary")["budgets"]["2032-12"]["misc"], 80)
        self.assertEqual(self.undo("categories")["stats_delta"]["budgets"]["2032-12"]["misc"], -80)
        self.roundtrip()
