"""Economic events through the SQLite write and read boundaries.

The client still interprets language. It must supply confirmed routes, split
references and accounting decisions. Legacy advances are tested through the
offline synthetic converter, since there is no online advance workflow.
"""

from contextlib import closing
import json
import sys
import unittest
from pathlib import Path

from sqlite_entry_case import LedgerCase, ScratchCase, account, purchase
import test_sqlite_migration_fixture as legacy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ledger_core import db
from ledger_core.domain import model
from ledger_core.services import analysis, common, inspections, interpretation
from tools import migrate_v2
from tools.v2_source import Rejected


ZERO = dict(expense=0, income=0, refund=0, net=0)


class EventClassificationTest(LedgerCase):
    """Reimbursement arriving is income, not an expense."""

    def test_reimbursement_phrases_are_income(self):
        for text in ("报销回来300", "报销了500", "报销打款200", "报销到账150"):
            with self.subTest(text=text):
                event = interpretation.classify_event_detailed(text)
                tx_type = event["type"]
                category = event["category"]
                self.assertEqual(tx_type, "income", text)
                self.assertEqual(category, "收入", text)

    def test_reimbursement_does_not_inflate_expenses(self):
        event = interpretation.parse_text_transaction("报销回来300", ledger=model.empty_ledger())
        tx, = self.record(purchase(str(event["amount"]), kind=event["type"], category=event["category"]))
        self.assertEqual((tx["kind"], tx["category"]), ("income", "收入"))
        totals = self.query("summary", "--start", "2032-11-01", "--end", "2032-12-01")["totals"]
        self.assertEqual(totals, dict(income=30000, expense=0, refund=0, net=30000))

    def test_advance_language_is_not_income_and_is_flagged(self):
        for text in ("垫付800", "借给小王200", "代付500"):
            with self.subTest(text=text):
                event = interpretation.classify_event_detailed(text)
                tx_type = event["type"]
                flags = event["flags"]
                # Cash leaves the account, but the money is owed back.
                self.assertEqual(tx_type, "expense", text)
                self.assertTrue(flags.get("advance"), text)

    def test_red_packet_direction_depends_on_the_verb(self):
        # Receiving red packets was previously always recorded as an expense.
        for text in ("收到红包200", "收红包88", "抢到红包50"):
            with self.subTest(text=text):
                event = interpretation.classify_event_detailed(text)
                tx_type = event["type"]
                category = event["category"]
                self.assertEqual(tx_type, "income", text)
                self.assertEqual(category, "红包", text)
        for text in ("发红包200", "给妈妈发红包500"):
            with self.subTest(text=text):
                event = interpretation.classify_event_detailed(text)
                tx_type = event["type"]
                category = event["category"]
                self.assertEqual(tx_type, "expense", text)
                self.assertEqual(category, "红包", text)


class RepaymentDetectionTest(unittest.TestCase):
    def test_credit_repayment_phrases_are_transfers(self):
        for text in ("还花呗", "还白条", "信用卡还款", "还信用卡2000"):
            with self.subTest(text=text):
                self.assertEqual(interpretation.infer_type(text), "transfer", text)


class TransferDetectionTest(LedgerCase):
    def test_common_transfer_phrases(self):
        for text in ("还信用卡2000", "微信提现500", "从微信转100到支付宝", "从银行卡转500到微信"):
            with self.subTest(text=text):
                self.assertEqual(interpretation.infer_type(text), "transfer", text)

    def test_route_tolerates_amount_between_accounts(self):
        self.assertEqual(
            common.infer_transfer_route("从微信转100到支付宝"),
            ("微信", "支付宝"),
        )

    def test_paying_a_person_is_not_an_own_account_transfer(self):
        # Money to a person is spending, not movement between the user's accounts.
        for text in ("转账给妈妈500", "微信转给小王100"):
            with self.subTest(text=text):
                self.assertEqual(interpretation.infer_type(text), "expense", text)

    def test_withdrawal_resolves_both_accounts(self):
        self.assertEqual(common.infer_transfer_route("微信提现500"), ("微信", "银行卡"))
        self.assertEqual(common.infer_transfer_route("支付宝提现1000"), ("支付宝", "银行卡"))
        # An explicit destination must not be mistaken for the source.
        self.assertEqual(common.infer_transfer_route("微信提现到银行卡"), ("微信", "银行卡"))
        self.assertEqual(common.infer_transfer_route("提现到银行卡500"), (None, "银行卡"))

    def test_withdrawal_records_as_transfer(self):
        self.save("account", account("wallet", name="微信零钱", type="wallet"), account("bank", name="银行卡"))
        before = self.snapshot()
        withdrawal = purchase("500", kind="transfer", account_id="wallet")
        self.reject(self.request("record", withdrawal), "route_mismatch")
        self.assertEqual(self.snapshot(), before)
        tx, = self.record(dict(withdrawal, to_account_id="bank"))
        self.assertEqual((tx["kind"], tx["account_id"], tx["to_account_id"]), ("transfer", "wallet", "bank"))
        self.assertEqual(tx["allocations"][0]["kind"], "neutral")
        self.assertEqual({a["id"]: a["balance"] for a in self.query("accounts")["rows"]},
                         {"wallet": -50000, "bank": 50000})
        self.assertEqual(self.query("summary")["totals"], ZERO)


class CategoryTypeConsistencyTest(LedgerCase):
    def test_doctor_flags_income_category_on_expense(self):
        # The historical diagnostic still checks the label. The new writer
        # enforces the economic direction independently of a free-text label.
        old = model.empty_ledger()
        old["transactions"].append(dict(id="bad", type="expense", amount=50, currency="CNY", category="收入",
                                        occurred_at="2032-11-01", source="text", created_at="2032-11-01",
                                        updated_at="2032-11-01"))
        report = inspections.doctor_report(old)
        self.assertFalse(report["ok"])
        self.assertIn("category_type_mismatch", [i["code"] for i in report["issues"]])
        bad = purchase("50", category="收入", allocations=[dict(part="one", kind="income", cents=5000)])
        self.reject(self.request("record", bad), "invalid_allocation")
        self.assertEqual(self.query()["total"], 0)
        self.assertEqual(self.query("summary")["totals"], ZERO)

    def test_clean_ledger_stays_ok(self):
        old = model.empty_ledger()
        old["transactions"] = [legacy.tx("coffee", "expense", 38, "11-01", None, merchant="Cafe", category="餐饮",
                                         currency="CNY", created_at="2032-11-01", updated_at="2032-11-01")]
        self.assertTrue(inspections.doctor_report(old)["ok"])
        self.save("account", account())
        self.record(purchase("38", merchant="Cafe", account_id="H", category="餐饮"))
        with closing(db.connect(self.db, readonly=True)) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.query("summary")["totals"], dict(income=0, expense=3800, refund=0, net=-3800))
        self.assertEqual(self.query("accounts")["totals"]["net_assets"], -3800)


class RefundLinkTest(LedgerCase):
    def setUp(self):
        super().setUp()
        self.save("account", account())
        self.coffee = purchase("38", merchant="Cafe", account_id="H")
        self.refund = dict(self.coffee, kind="refund", occurred_at="2032-11-03")

    def linked(self, expense):
        return dict(self.refund, original_id=expense["id"],
                    allocations=[dict(kind="refund", part="credit", cents=3800, parent_tx=expense["id"],
                                      parent_part=expense["allocations"][0]["part"])])

    def unmatched(self):
        return self.sql("SELECT id FROM transactions WHERE kind='refund' AND original_id IS NULL")

    def test_confident_refund_is_linked_to_its_expense(self):
        expense, = self.record(self.coffee)
        candidate = legacy.tx(expense["id"], "expense", 38, "11-01", merchant="Cafe")
        suggested = analysis.match_refund_to_expense(legacy.tx("r", "refund", 38, "11-03", merchant="Cafe"),
                                                      [candidate])
        self.assertEqual(suggested["id"], expense["id"])
        self.reject(self.request("record", dict(self.refund, original_id=expense["id"])), "invalid_reference")
        receipt = self.save("record", self.linked(expense))
        refund, = self.query("transactions", "--start", "2032-11-03")["rows"]
        self.assertEqual(refund["original_id"], expense["id"])
        part, = refund["allocations"]
        self.assertEqual((part["kind"], part["parent_tx"], part["parent_part"]),
                         ("refund", expense["id"], expense["allocations"][0]["part"]))
        self.assertEqual(receipt["stats_delta"]["refund"], 3800)
        self.assertEqual(self.query("summary")["totals"], dict(income=0, expense=3800, refund=3800, net=0))

    def test_linked_refund_is_no_longer_reported_unmatched(self):
        expense, = self.record(self.coffee)
        self.record(self.linked(expense))
        self.assertEqual(self.unmatched(), [])
        self.assertEqual(self.query("summary")["counts"]["refund"], 1)
        self.reject(self.request("delete", tx_id=expense["id"]), "refund_exists")

    def test_orphan_refund_is_still_surfaced(self):
        refund, = self.record(self.refund)
        self.assertEqual(self.unmatched(), [{"id": refund["id"]}])
        self.assertEqual(self.query("summary")["totals"], dict(income=0, expense=0, refund=3800, net=3800))
        self.assertEqual(self.query("accounts")["totals"]["net_assets"], 3800)

    def test_ambiguous_refunds_are_not_linked(self):
        first, second = self.record(self.coffee, dict(self.coffee, occurred_at="2032-11-02"))
        candidates = [legacy.tx(row["id"], "expense", 38, day, merchant="Cafe")
                      for row, day in ((first, "11-01"), (second, "11-02"))]
        self.assertIsNone(analysis.match_refund_to_expense(legacy.tx("r", "refund", 38, "11-03"), candidates))
        refund, = self.record(self.refund)
        self.assertEqual(self.unmatched(), [{"id": refund["id"]}])
        self.assertIsNone(refund["allocations"][0]["parent_tx"])
        self.assertEqual(self.query("summary")["totals"]["net"], -3800)


def settled(amount):
    return [legacy.tx("advance", "expense", amount, "11-01", advance="settled",
                      advance_settlements=[dict(transaction_id="repaid", amount=amount)]),
            legacy.tx("repaid", "income", amount, "12-01", relation="reimbursement",
                      related_transaction_id="advance")]


class HistoricalEvents(ScratchCase):
    """Each destination starts absent. Convert the actual frozen package format."""
    def convert(self, rows, filename="history.json"):
        pkg = legacy.package()
        pkg["ledger"].update(imports=[], identity_aliases={}, transactions=rows)
        pkg["confirmed"].update(rows={}, merge={}, changes=["archive:retired", "role:" + legacy.W])
        path = self.root / filename
        digest = legacy.seal(path, pkg)
        result = migrate_v2.migrate(path, digest, self.db)
        self.assertEqual(result["revision"], 1)
        self.revision = 1
        return result


class AdvanceStateTest(HistoricalEvents):
    def test_advance_marked_open_and_excluded_from_expense(self):
        # A later reimbursement supplies the evidence to convert. In November
        # the cash has already left but only the coffee belongs in expenses.
        rows = settled(800)
        rows.append(legacy.tx("coffee", "expense", 38, "11-03"))
        self.convert(rows)
        november = self.query("summary", "--end", "2032-12-01")
        self.assertEqual(november["totals"], dict(income=0, expense=3800, refund=0, net=-3800))
        self.assertEqual(november["counts"]["expense"], 1)
        home, = self.query("accounts", "--account-id", "H", "--end", "2032-12-01")["rows"]
        self.assertEqual((home["outflow"], home["inflow"]), (83800, 0))
        self.assertEqual(self.query("budget", "--start", "2032-11-01", "--end", "2032-12-01")["rows"][0]["spent"],
                         3800)

    def test_explicit_advance_flag(self):
        # An unresolved advance must block conversion rather than become spending.
        with self.assertRaises(Rejected) as error:
            self.convert([legacy.tx("monitor", "expense", 1200, "11-01", advance="open")])
        self.assertEqual(error.exception.args[1]["check"], "open_advance")
        self.assertFalse(self.db.exists())
        self.initialize()
        self.reject(self.request("record", purchase("1200", advance="open")), "invalid_request")
        self.assertEqual(self.query("summary")["totals"], ZERO)

    def test_advance_settles_when_reimbursement_arrives(self):
        rows = settled(800)
        advance = legacy.tx("advance", "expense", 800, "11-01", advance="open")
        repaid = legacy.tx("repaid", "income", 800, "12-01", note="报销回来800")
        self.assertEqual(analysis.match_income_to_advance(repaid, [advance])["id"], "advance")
        wrong = [rows[0], dict(rows[1], related_transaction_id="other"), legacy.tx("other", "expense", 800, "11-02")]
        with self.assertRaises(Rejected) as error:
            self.convert(wrong, "mismatched.json")
        self.assertEqual(error.exception.args[1]["check"], "advance_link")
        self.assertFalse(self.db.exists())
        self.convert(rows)
        actual = self.sql("SELECT t.id,t.kind,a.kind AS allocation,t.cents FROM transactions t "
                          "JOIN allocations a ON t.id=a.tx_id ORDER BY t.day")
        self.assertEqual(actual, [dict(id="advance", kind="expense", allocation="neutral", cents=80000),
                                  dict(id="repaid", kind="income", allocation="neutral", cents=80000)])
        self.assertEqual(self.query("summary")["totals"], ZERO)
        home, = self.query("accounts", "--account-id", "H")["rows"]
        self.assertEqual((home["inflow"], home["outflow"], home["balance"]), (80000, 80000, 10000))

    def test_ambiguous_reimbursement_does_not_settle(self):
        advances = [legacy.tx(k, "expense", 800, day, advance="open") for k, day in (("a", "11-01"), ("b", "11-02"))]
        income = legacy.tx("incoming", "income", 800, "11-03", note="报销回来800")
        self.assertIsNone(analysis.match_income_to_advance(income, advances))
        self.assertEqual(len(analysis.open_advances(advances)), 2)
        with self.assertRaises(Rejected) as error:
            self.convert([*advances, income])
        self.assertEqual(error.exception.args[1]["check"], "open_advance")
        self.assertFalse(self.db.exists())

    def test_writeoff_turns_advance_into_spending(self):
        self.convert([legacy.tx("loan", "expense", 200, "11-30", advance="written_off",
                                written_off_amount=200, writeoff_transaction_id="loss"),
                      legacy.tx("loss", "expense", 200, "12-02", None, balance_effect=False,
                                relation="writeoff", related_transaction_id="loan", category="loss")])
        self.assertEqual(self.query("summary", "--end", "2032-12-01")["totals"], ZERO)
        self.assertEqual(self.query("summary", "--start", "2032-12-01")["totals"]["expense"], 20000)
        row, = self.query()["rows"]
        self.assertEqual((row["id"], row["day"], row["allocations"][0]["recognized_on"]),
                         ("loan", "2032-11-30", "2032-12-02"))
        account_row, = self.query("accounts", "--account-id", "H", "--start", "2032-12-01")["rows"]
        self.assertEqual((account_row["outflow"], account_row["period_outflow"]), (20000, 0))

    def test_advance_list_hides_settled_by_default(self):
        rows = settled(500)
        self.assertEqual(analysis.open_advances(rows), [])
        self.convert(rows)
        self.assertEqual(self.query("summary")["count"], 0)
        self.assertEqual(self.query("work_funds")["totals"]["open_count"], 0)
        self.assertEqual(self.sql("SELECT id,cents FROM transactions WHERE kind='expense' AND excluded_from_totals=1"),
                         [{"id": "advance", "cents": 50000}])
        self.assertEqual(self.query()["total"], 2)


class NotMineAliasTest(LedgerCase):
    def test_not_mine_excludes_from_totals(self):
        self.save("account", account())
        row = purchase("600", account_id="H", excluded_from_totals=True)
        self.reject(self.request("record", row), "invalid_allocation")
        tx, = self.record(dict(row, allocations=[dict(part="closed", kind="neutral", cents=60000)]))
        self.assertTrue(tx["excluded_from_totals"])
        self.assertEqual(self.query("summary")["totals"], ZERO)
        self.assertEqual(self.query("accounts")["totals"]["net_assets"], -60000)


class SemanticsSeparationTest(LedgerCase):
    def test_not_mine_is_not_an_open_advance(self):
        self.save("account", account())
        received, = self.record(purchase("600", kind="income", account_id="H", excluded_from_totals=True,
                                        work_source="org", allocations=[dict(part="c", kind="custody", cents=60000)]))
        row, = self.record(purchase("600", occurred_at="2032-11-02", account_id="H", work_source="org",
                                    excluded_from_totals=True, allocations=[
                                        dict(part="p", kind="pay", cents=60000,
                                             parent_tx=received["id"], parent_part="c")]))
        self.assertNotIn("advance", row)
        self.assertTrue(row["excluded_from_totals"])
        totals = self.query("work_funds")["totals"]
        self.assertEqual((totals["open_count"], totals["custody_open"], totals["pay"]), (0, 0, 60000))
        self.assertEqual(self.query("summary")["totals"], ZERO)

    def test_single_character_fragment_is_not_a_merchant(self):
        proposal = interpretation.parse_text_transaction("给公司垫付差旅1500", ledger=model.empty_ledger())
        self.assertNotEqual(proposal.get("merchant"), "给")
        self.assertEqual(proposal["advance"], "open")
        self.reject(self.request("record", purchase("1500", advance=proposal["advance"])), "invalid_request")
        self.assertEqual(self.query()["total"], 0)


class ReviewQueueTest(LedgerCase):
    def test_queue_persists_and_resolves(self):
        # Confidence stays with the client. A confirmed classification is
        # persisted on the original row, and subsequent reads see no pending row.
        old = model.empty_ledger()
        old["transactions"] = [legacy.tx("coffee", "expense", 38, "11-01", None, merchant="Cafe",
                                        category="餐饮", confidence=0.6)]
        flagged = [i for i in inspections.build_review_queue(old) if i["code"] == "low_confidence"]
        self.assertEqual([i["transaction_id"] for i in flagged], ["coffee"])
        pending = "餐饮（待分类）"
        tx, = self.record(purchase("38", merchant="Cafe", category=pending))
        for _ in range(2):
            result = self.query("transactions", "--category", pending)
            self.assertEqual([r["id"] for r in result["rows"]], [tx["id"]])
        req = self.confirmed(self.request("edit", dict(tx_id=tx["id"], category="餐饮")))
        self.assertEqual(self.query("transactions", "--category", pending)["total"], 1)
        self.commit(req)
        self.assertTrue(self.write(req)["replayed"])
        self.assertEqual(self.query("transactions", "--category", pending)["total"], 0)
        actual, = self.query()["rows"]
        self.assertEqual((actual["id"], actual["category"], actual["cents"]), (tx["id"], "餐饮", 3800))


class LedgerCompatTest(unittest.TestCase):
    """Older ledgers gain the new collections without losing data."""

    def test_normalize_adds_review_queue(self):
        ledger = model.empty_ledger()
        ledger.pop("review_queue", None)
        normalized = model.normalize_ledger(ledger)
        self.assertEqual(normalized["review_queue"], [])


class ReimbursementTenseTest(HistoricalEvents):
    """"公司报销" means money is coming; "打过来了" means it arrived.

    Treating the bare word 报销 as arrival booked a taxi fare the user had just
    paid as income, moving the period total in the opposite direction. Wrong
    direction is worse than a wrong label: it silently understates spending.
    """

    def test_expectation_is_an_advance_not_income(self):
        for text in ("打车26，公司报销", "公司报销的车费128", "这个月要报销400"):
            with self.subTest(text=text):
                event = interpretation.classify_event_detailed(text)
                tx_type = event["type"]
                flags = event["flags"]
                self.assertEqual(tx_type, "expense", text)
                self.assertTrue(flags.get("advance"), text)

    def test_arrival_language_is_income(self):
        for text in ("公司把26打过来了", "报销回来26", "报销到账300", "公司打给我26", "报销了500"):
            with self.subTest(text=text):
                event = interpretation.classify_event_detailed(text)
                tx_type = event["type"]
                category = event["category"]
                self.assertEqual(tx_type, "income", text)
                self.assertEqual(category, "收入", text)

    def test_advance_then_reimbursement_nets_to_zero(self):
        rows = settled(26)
        rows[0]["note"] = "打车26，公司报销"
        rows[1]["note"] = "报销回来26"
        for row in rows:
            self.assertEqual(interpretation.infer_type(row["note"]), row["type"])
        self.convert(rows)
        for month in ("2032-11-01", "2032-12-01"):
            self.assertEqual(self.query("summary", "--start", month)["totals"], ZERO)
        self.assertEqual(self.sql("SELECT kind,cents FROM transactions ORDER BY day"),
                         [dict(kind="expense", cents=2600), dict(kind="income", cents=2600)])
        self.assertEqual(self.query("work_funds")["totals"]["open_count"], 0)


class RecordCommandTest(HistoricalEvents):
    """The client explains evidence. SQLite returns a reviewed structured receipt."""

    def test_reply_states_what_was_written_and_why(self):
        text = "打车26，公司报销"
        decision = interpretation.classify_event_detailed(text)
        self.assertTrue(decision["flags"]["advance"])
        self.assertIn("报销", decision["reasons"][-1]["match"])
        # The historical fare was an advance. Only its later reimbursement
        # allows the pair to be converted without charging the household.
        rows = settled(26)
        rows[0]["note"] = text
        receipt = self.convert(rows)
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["counts"]["transactions"], 2)
        row, = self.query("transactions", "--end", "2032-12-01")["rows"]
        self.assertEqual((row["note"], row["kind"], row["cents"]), (text, "expense", 2600))
        self.assertEqual(row["allocations"][0]["kind"], "neutral")
        self.assertNotIn("REIMBURSE", json.dumps([receipt, row]))

    def test_reply_reports_the_settlement(self):
        self.initialize()
        self.save("account", account())
        root, = self.record(purchase("26", kind="income", account_id="H", work_source="org",
                                     excluded_from_totals=True, allocations=[dict(part="c", kind="custody", cents=2600)]))
        paid, = self.record(purchase("26", account_id="H", occurred_at="2032-11-02"))
        change = dict(tx_id=paid["id"], work_source="org", excluded_from_totals=True, allocations=[
            dict(part="p", kind="pay", cents=2600, parent_tx=root["id"], parent_part="c")])
        receipt = self.save("settle", change)
        self.assertEqual(receipt["dispositions"][0]["status"], "settle")
        self.assertEqual(receipt["balance_delta"], {"H": 0})
        self.assertEqual(receipt["stats_delta"]["custody_open"], -2600)
        self.assertEqual(receipt["stats_delta"]["expense"], -2600)
        self.assertEqual(self.query("summary")["totals"], ZERO)

    def test_record_and_add_agree_on_the_ledger(self):
        # The two supported write modes must preserve identical event details.
        self.initialize()
        other = self.root / "direct.sqlite"
        self.cli("init", "--book-id", "demo", db=other)
        req = self.request("record", purchase("38", merchant="Cafe", category="餐饮"))
        reviewed = self.commit(self.confirmed(req))
        direct = self.cli("write", "--stdin", "--direct", db=other,
                          stdin=dict(req, dry_run=False, mode="direct"))
        self.assertTrue(direct["saved"])
        self.assertEqual(reviewed["rows"], direct["rows"])
        self.assertEqual(reviewed["stats_delta"], direct["stats_delta"])
        self.assertEqual(self.query(), self.query(db=other))

    def test_json_flag_returns_the_payload(self):
        self.initialize()
        receipt = self.save("record", purchase("38", merchant="Cafe"))
        row, = receipt["rows"]
        part, = row["allocations"]
        self.assertEqual((row["kind"], part["kind"], part["cents"]), ("expense", "expense", 3800))
        self.assertIsNone(part["parent_tx"])
        self.assertIsNone(row["original_id"])
        self.assertEqual(receipt["stats_delta"]["expense"], 3800)
        self.assertEqual(self.query("summary")["totals"]["net"], -3800)


if __name__ == "__main__":
    unittest.main()
