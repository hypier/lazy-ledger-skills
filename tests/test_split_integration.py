"""One cash movement per split across SQLite CLI, HTTP and projections.

Natural-language parsing and human receipts belong to the client. The portable
evidence is the reviewed per-part result, settlement chain and frozen query.
"""
import json

from sqlite_entry_case import account, purchase
from test_round3_api import Fixture


def parts(member=None):
    return [dict(part="income", kind="earned", cents=3000, member_id=member),
            dict(part="held", kind="custody", cents=2000)]


def incoming(**changes):
    return purchase("50", kind="transfer", account_id="W", to_account_id="H",
                    work_source="org", excluded_from_totals=True, allocations=parts()) | changes


def settlement(identity, cents=800):
    return dict(part="p", kind="pay", cents=cents, parent_tx=identity, parent_part="held")


def outgoing(identity):
    return purchase("8", occurred_at="2032-12-01", account_id="H", work_source="org",
                    excluded_from_totals=True, allocations=[settlement(identity)])


class SplitIntegration(Fixture):
    def setUp(self):
        super().setUp()
        self.save("account", account("W", role="work"), account())
        self.save("settings", {"members": {"m": "Fixture"}})

    def test_one_record_cross_month_and_guards(self):
        confirmed, saved = self.http_save(self.request("record", incoming()))
        identity = saved["rows"][0]["id"]
        self.assertTrue(self.write(confirmed)["replayed"])
        self.assertEqual(self.query()["total"], 1)
        stale = self.request("record", outgoing(identity), expected_revision=0)
        conflict = self.http("POST", "write", stale, 400)
        self.assertFalse(conflict["saved"])
        self.assertEqual(conflict["conflicts"], [{"code": "stale_revision"}])
        paid, = self.record(outgoing(identity))
        refund = purchase("1", kind="refund", occurred_at="2033-01-01", original_id=paid["id"],
                          account_id="H", work_source="org", excluded_from_totals=True,
                          allocations=[dict(kind="pay_refund", part="r", cents=100,
                                            parent_tx=paid["id"], parent_part="p")])
        self.http_save(self.request("record", refund))
        for end, balance, held in (("2032-12-01", 5000, 2000), ("2033-01-01", 4200, 1200),
                                   ("2033-02-01", 4300, 1300)):
            view = self.http("GET", "query?view=work_funds&end=" + end)["data"]
            self.assertEqual(view, self.query("work_funds", "--end", end))
            self.assertEqual((view["household_balance"], view["totals"]["custody_open"], view["owned"]),
                             (balance, held, 3000))
        self.assertEqual([r["kind"] for r in view["rows"][0]["links"]], ["pay", "pay_refund"])
        self.assertEqual(self.query("summary")["totals"]["expense"], 0)
        self.reject(self.request("delete", tx_id=paid["id"]), "refund_exists")

    def test_unassigned_split_request_cli_and_http(self):
        row, = self.record(incoming())
        self.assertEqual(self.query("work_funds")["by_income_member"], {"unassigned": 3000})
        self.http_save(self.request("split", dict(tx_id=row["id"], allocations=parts("m"))))
        self.assertEqual(self.query("summary", "--member-id", "m")["totals"]["income"], 3000)
        self.save("split", dict(tx_id=row["id"], allocations=parts()))
        self.assertEqual(self.query("work_funds")["by_income_member"], {"unassigned": 3000})
        for member in ("unassigned", "missing", "untagged"):
            self.reject(self.request("split", dict(tx_id=row["id"], allocations=parts(member))))

    def test_unassigned_split_read_and_undo_preserve_storage(self):
        row, = self.record(incoming())
        before = self.snapshot()
        original = self.query()
        self.assertEqual(self.query("transactions", "--member-id", "unassigned"), original)
        self.assertEqual(self.snapshot(), before)
        _, updated = self.http_save(self.request("split", dict(tx_id=row["id"], allocations=parts("m"))))
        self.save("undo", target_op_id=updated["op_id"])
        self.assertEqual(self.query(), original)

    def test_import_edit_one_source_reimport_and_member_drill(self):
        item = incoming(row=4, refs=[dict(namespace="bank/demo", ref="demo-42")])
        fields = dict(file_hash="a" * 64, controls={"count": 1, "transfer_cents": 5000})
        original, = self.save("import", item, **fields)["rows"]
        split = dict(tx_id=original["id"], allocations=parts("m"))
        _, receipt = self.http_save(self.request("split", split))
        for key in ("id", "cents", "account_id", "to_account_id", "refs"):
            self.assertEqual(original[key], receipt["rows"][0][key])
        again = self.save("import", item, **fields)
        self.assertEqual(again["dispositions"][0]["status"], "existing")
        self.assertEqual(self.query("transactions", "--member-id", "m")["total"], 1)
        self.assertEqual(self.query("transactions", "--member-id", "unassigned")["total"], 0)

    def test_cents_correction_frozen_report_replay_and_undo(self):
        row, = self.record(incoming())
        paid, = self.record(purchase("8.23", occurred_at="2032-12-01", account_id="H", work_source="org",
                                      allocations=[settlement(row["id"]), dict(part="e", kind="expense", cents=23)]))
        before = self.query("work_funds")
        self.assertEqual(before["totals"]["custody_open"], 1200)
        (self.root / "reports").mkdir(mode=0o700)
        frozen = self.cli("query", "--view", "summary", "--report", "before.json")
        self.assertEqual(frozen["data"]["totals"]["expense"], 23)
        patch = dict(tx_id=paid["id"], allocations=[settlement(row["id"], 823)], excluded_from_totals=True)
        self.reject(self.request("settle", patch), "confirmation_required")
        patch.update(previous_allocations=paid["allocations"], evidence="fixture receipt")
        confirmed, saved = self.http_save(self.request("settle", patch))
        self.assertTrue(self.write(confirmed)["replayed"])
        after = self.query("work_funds")
        self.assertEqual(after["household_balance"], before["household_balance"])
        self.assertEqual(after["totals"]["custody_open"], 1177)
        self.assertEqual(self.query("summary")["totals"]["expense"], 0)
        self.assertEqual(json.loads((self.root / "reports/before.json").read_text()), frozen)
        self.save("undo", target_op_id=saved["op_id"])
        self.assertEqual(self.query("work_funds"), before)

    def test_cli_updates_keep_the_original_cash_and_retry_identity(self):
        row, = self.record(incoming())
        paid, = self.record(purchase("8", occurred_at="2032-12-01", account_id="H"))
        patch = dict(tx_id=paid["id"], work_source="org", excluded_from_totals=True,
                     allocations=[settlement(row["id"])])
        req = self.confirmed(self.request("settle", patch))
        receipt = self.commit(req)
        self.assertEqual(receipt["balance_delta"], {"H": 0, "W": 0})
        self.assertEqual(receipt["rows"][0]["id"], paid["id"])
        before = self.snapshot()
        self.assertTrue(self.write(req)["replayed"])
        self.assertEqual(before, self.snapshot())
        result = self.query("work_funds")
        self.assertEqual((result["household_balance"], result["totals"]["custody_open"], result["owned"]),
                         (4200, 1200, 3000))

    def test_receipt_distinguishes_a_split_from_an_ordinary_transfer(self):
        receipt = self.save("record", incoming())
        self.assertEqual(receipt["allocation_delta"], {"earned": 3000, "custody": 2000})
        self.assertEqual(receipt["stats_delta"]["income"], 3000)
        paid = self.save("record", outgoing(receipt["rows"][0]["id"]))
        self.assertEqual(paid["allocation_delta"], {"pay": 800, "custody": 0, "earned": 0})
        self.assertEqual(paid["stats_delta"]["expense"], 0)

    def test_cli_role_preview_and_invalid_changes(self):
        preview = self.write(self.request("record", incoming()))
        self.assertEqual(preview["stats_delta"]["income"], 3000)
        self.assertEqual(self.query()["total"], 0)
        self.reject(self.request("record", incoming(account_id="H", to_account_id="W")), "route_mismatch")
        self.reject(self.request("record", incoming(amount="51")), "invalid_allocation")
        self.record(incoming())
        self.reject(self.request("account", dict(id="W", role="household")), "dependency_exists")
        self.assertEqual(self.query("work_funds")["income"], 3000)
