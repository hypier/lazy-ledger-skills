"""Work receipts, corrections and settlement limits on explicit SQLite books."""
from copy import deepcopy
from pathlib import Path
import sys

from sqlite_entry_case import LedgerCase, account, purchase
import test_sqlite_migration_fixture as legacy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ledger_core.domain import merge
from tools import migrate_v2


def incoming(**changes):
    return dict(kind="transfer", occurred_at="2026-01-28", date_only=True,
                account_id="work", to_account_id="acc_bank", amount="50000",
                work_source="org", excluded_from_totals=True,
                allocations=[dict(part="pay", kind="earned", cents=3000000),
                             dict(part="held", kind="custody", cents=2000000)]) | changes


def link(identity, cents, split_id="held", part="p"):
    return dict(part=part, kind="pay", parent_tx=identity, parent_part=split_id, cents=cents)


def outgoing(identity, cents, **changes):
    return dict(kind="expense", occurred_at="2026-01-30", date_only=True, account_id="acc_bank",
                amount=f"{cents // 100}.{cents % 100:02}", work_source="org",
                excluded_from_totals=True, allocations=[link(identity, cents)]) | changes


class WorkFundsWrites(LedgerCase):
    def setUp(self):
        super().setUp()
        self.save("account", account("work", name="工作卡", role="work", opening_cents=5000000),
                  account("acc_bank"), account("acc_cash", type="cash"))
        self.save("settings", {"members": {"M1": "本人", "M2": "宝宝"}})

    def rows(self):
        return {r["id"]: r for r in self.query()["rows"]}

    def balances(self):
        return {a["id"]: a["balance"] for a in self.query("accounts")["rows"]}

    def test_one_cash_movement_replay_and_cross_month_settlement(self):
        request = self.confirmed(self.request("record", incoming()))
        result = self.commit(request)
        self.assertEqual(self.sql("SELECT count(*) AS n FROM operations WHERE action='record'"), [{"n": 1}])
        self.assertEqual(self.balances(), {"work": 0, "acc_bank": 5000000, "acc_cash": 0})
        identity = result["rows"][0]["id"]
        self.assertEqual(list(self.rows()), [identity])
        self.assertEqual({p["part"]: (p["kind"], p["cents"]) for p in self.rows()[identity]["allocations"]},
                         {"pay": ("earned", 3000000), "held": ("custody", 2000000)})
        self.record(outgoing(identity, 800000))
        self.assertEqual(self.balances()["acc_bank"], 4200000)
        last, = self.record(outgoing(identity, 1200000, occurred_at="2026-02-10"))
        self.assertEqual(self.balances()["acc_bank"], 3000000)
        rows = self.rows()
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(a["parent_tx"] is None for a in rows[identity]["allocations"]))
        row = rows[last["id"]]
        self.assertEqual(row["day"], "2026-02-10")
        payment, = row["allocations"]
        self.assertEqual((payment["parent_tx"], payment["parent_part"], payment["cents"]),
                         (identity, "held", 1200000))
        for end, pending in (("2026-02-01", 1200000), ("2026-03-01", 0)):
            funds = self.query("work_funds", "--end", end)
            self.assertEqual((funds["totals"]["custody_open"], funds["owned"]), (pending, 3000000))
        before = self.snapshot()
        self.assertTrue(self.write(request)["replayed"])
        self.reject(dict(request, items=[incoming(amount="1")]), "op_id_conflict")
        self.assertEqual(before, self.snapshot())

    def test_preview_commit_cent_precision_and_explicit_members_only(self):
        parts = [dict(part="pay", kind="earned", cents=10, member_id="M1"),
                 dict(part="baby", kind="earned", cents=20, member_id="M2"),
                 dict(part="unknown", kind="earned", cents=1),
                 dict(part="held", kind="custody", cents=10)]
        event = incoming(amount="0.41", allocations=parts)
        original = deepcopy(event)
        before = self.snapshot()
        req = self.request("record", event)
        preview = self.write(req)
        self.assertFalse(preview["saved"])
        self.assertEqual(before, self.snapshot())
        receipt = self.commit(dict(req, dry_run=False, mode="confirm", confirm=True, result_hash=preview["result_hash"]))
        row = self.rows()[receipt["rows"][0]["id"]]
        self.assertEqual(preview["rows"][0]["allocations"], row["allocations"])
        self.assertEqual({p["part"]: (p["cents"], p["member_id"]) for p in row["allocations"]},
                         {"pay": (10, "M1"), "baby": (20, "M2"), "unknown": (1, None), "held": (10, None)})
        self.assertNotIn("x_member", row)
        self.assertEqual(event, original)
        self.assertEqual(self.query("work_funds")["by_income_member"], {"M1": 10, "M2": 20, "unassigned": 1})
        self.record(outgoing(row["id"], 3))
        self.record(outgoing(row["id"], 7, occurred_at="2026-02-01"))
        self.reject(self.request("record", outgoing(row["id"], 1)), "settlement_exceeded")

    def test_invalid_split_or_partial_batch_is_never_persisted(self):
        pay, held = incoming()["allocations"]
        bad = [incoming(allocations=parts) for parts in ([], None, {}, [None], [pay], [pay, dict(held, part="pay")],
               [pay, dict(held, member_id="M2")], [dict(pay, member_id=" "), held], [pay, dict(held, part="")],
               [dict(pay, kind="other"), held], [dict(pay, extra=1), held], [pay, dict(held, cents=2000001)])]
        bad += [incoming(allocations=[pay, dict(held, cents=value)])
                for value in ("20000.001", "NaN", "Infinity", 0, -1, True, None, [], "bad")]
        bad += [incoming(amount="49999.999"), incoming(account_id="acc_cash"),
                incoming(account_id="acc_bank", to_account_id="work"), incoming(kind="income")]
        before = self.snapshot()
        for row in bad:
            with self.subTest(row=row):
                self.reject(self.request("record", row))
                batch = self.request("record", purchase("50", account_id="acc_cash"), row)
                self.reject(batch)
                self.cli("write", "--stdin", "--direct", stdin=dict(batch, mode="direct", dry_run=False), code=2)
        self.reject(self.request("record", incoming(), purchase(None)), "invalid_amount")
        self.reject(self.request("record", incoming(), purchase(None), save_clear=True), "invalid_request")
        self.assertEqual(before, self.snapshot())

    def test_wrong_links_rejected_at_both_ends(self):
        identity = self.record(incoming())[0]["id"]
        old = self.record(outgoing(identity, 800000))[0]["id"]
        bad = [outgoing(identity, 1200001), outgoing(identity, 100, occurred_at="2026-01-27"),
               outgoing(identity, 100, kind="income"), outgoing(identity, 100, advance="open"),
               outgoing(identity, 100, account_id="acc_cash"), outgoing(identity, 100, account_id="work"),
               outgoing(identity, 100, kind="transfer", to_account_id="acc_cash")]
        bad += [outgoing(identity, 200000, allocations=parts) for parts in (
            [link(identity, 200001)], [link(identity, 100000), link(identity, 100000, part="p2")],
            [link(identity, 200000, "pay")], [link(identity, 200000, "missing")],
            [link("missing", 200000)], [link(old, 200000, "p")], [link(identity, -1)], [link(identity, 0)],
            [link(identity, True)], [link(identity, "1.001")], [dict(link(identity, 200000), outgoing_id=old)],
            [dict(link(identity, 200000), occurred_at="2026-02-01")], [], None, "bad", [None])]
        before = self.snapshot()
        for row in bad:
            with self.subTest(row=row):
                self.reject(self.request("record", row))
        self.assertEqual(before, self.snapshot())
        self.record(outgoing(identity, 1200000, occurred_at="2026-02-01", kind="transfer", to_account_id="work",
                             allocations=[dict(link(identity, 1200000), kind="return")]))
        self.assertEqual(self.balances(), {"work": 1200000, "acc_bank": 3000000, "acc_cash": 0})

    def test_same_cash_movement_requires_review_even_without_a_note(self):
        identity = self.record(incoming())[0]["id"]
        original, = self.record(dict(kind="expense", occurred_at="2026-01-30", date_only=True,
                                     account_id="acc_bank", amount="8000"))
        before = self.snapshot()
        for row, existing in ((incoming(), identity), (outgoing(identity, 800000), original["id"])):
            duplicate = self.reject(self.request("record", row), "likely_duplicate")
            self.assertEqual(duplicate["candidates"], [existing])
        self.assertEqual(before, self.snapshot())

    def test_existing_outflow_partial_allocation_and_undo_keeps_cash(self):
        one = self.record(incoming())[0]["id"]
        two = self.record(incoming(occurred_at="2026-01-29"))[0]["id"]
        out = self.record(purchase("105", account_id="acc_bank", occurred_at="2026-02-05"))[0]["id"]
        original = self.rows()[out]
        first, second = link(one, 6000), link(two, 4000, part="p2")
        residual = dict(part="self", kind="expense", cents=4500)
        patch = dict(tx_id=out, work_source="org", allocations=[first, residual])
        req = self.confirmed(self.request("settle", patch))
        result = self.commit(req)
        self.assertTrue(self.write(req)["replayed"])
        self.assertEqual(result["balance_delta"]["acc_bank"], 0)
        self.assertEqual([(a["parent_tx"], a["parent_part"], a["cents"]) for a in self.rows()[out]["allocations"]],
                         [(one, "held", 6000), (None, None, 4500)])
        self.assertEqual(self.balances()["acc_bank"], 9989500)
        self.assertEqual(self.query("summary")["totals"]["expense"], 4500)
        self.assertEqual(len(self.rows()), 3)
        correction = dict(patch, previous_allocations=self.rows()[out]["allocations"], evidence="itemized receipt",
                          allocations=[first, second, dict(residual, cents=500)])
        self.reject(self.request("settle", patch), "confirmation_required")
        self.reject(self.request("settle", dict(correction, allocations=[first, dict(second, cents=4600)])),
                    "invalid_allocation")
        self.reject(self.request("settle", correction, undo_of="one"), "invalid_request")
        updated = self.save("settle", correction)
        self.assertEqual([(a["parent_tx"], a["cents"]) for a in self.rows()[out]["allocations"]],
                         [(one, 6000), (two, 4000), (None, 500)])
        self.assertEqual(self.query("summary")["totals"]["expense"], 500)
        self.assertEqual(self.balances()["acc_bank"], 9989500)
        self.save("undo", target_op_id=updated["op_id"])
        self.assertEqual(self.rows()[out]["allocations"], correction["previous_allocations"])
        before = self.snapshot()
        undo = self.confirmed(self.request("undo", target_op_id=result["op_id"]))
        self.assertEqual(before, self.snapshot())
        self.commit(undo)
        self.assertEqual(self.rows()[out], original)
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(self.query("summary")["totals"]["expense"], 10500)

    def test_linked_cash_is_protected_until_exact_undo(self):
        receipt = self.save("record", incoming())
        identity = receipt["rows"][0]["id"]
        payment = self.save("record", outgoing(identity, 800000))
        out = payment["rows"][0]["id"]
        before = self.snapshot()
        changed = [dict(part="pay", kind="earned", cents=2900000), dict(part="held", kind="custody", cents=2100000)]
        self.reject(self.request("split", dict(tx_id=identity, allocations=changed)), "settlement_exists")
        self.reject(self.request("delete", tx_id=out, items=[dict(tx_id=identity)]), "invalid_request")
        for key in (identity, out):
            self.reject(self.request("delete", tx_id=key), "settlement_exists")
            for fields in (dict(amount="55000"), dict(occurred_at="2026-01-29", date_only=True),
                           dict(excluded_from_totals=False)):
                with self.subTest(key=key, fields=fields):
                    self.reject(self.request("edit", dict(tx_id=key, **fields)), "settlement_exists")
        blocked = self.reject(self.request("undo", target_op_id=receipt["op_id"]), "settlement_exists")
        self.assertIn(payment["op_id"], blocked["blocking_op_ids"])
        with self.subTest(action="archive with outstanding custody"):
            self.reject(self.request("account", dict(id="acc_bank", archived=True)), "dependency_exists")
        self.reject(self.request("account", dict(id="work", role="household")), "dependency_exists")
        self.assertEqual(before, self.snapshot())
        self.save("undo", target_op_id=payment["op_id"])
        self.assertEqual(list(self.rows()), [identity])
        self.reject(self.request("undo", target_op_id=payment["op_id"]), "undo_conflict")
        self.save("undo", target_op_id=receipt["op_id"])
        self.assertEqual(self.rows(), {})

    def test_import_then_split_same_id_and_reimport(self):
        content = ("occurred_at,type,amount,account_id,to_account_id,source_transaction_id\n"
                   "2026-01-28,transfer,50000,work,acc_bank,bank-42\n")
        parsed = self.cli("parse", "--provider", "bank", "--issuer", "demo", "--format", "csv",
                          "--stdin", stdin=content.encode())
        item, = parsed["items"]
        self.assertEqual(item["refs"], [dict(namespace="bank/demo", ref="bank-42")])
        # An imported work receipt needs its confirmed allocation before it can post.
        fields = dict(file_hash=parsed["file_hash"], controls={"count": 1, "transfer_cents": 5000000})
        self.reject(self.request("import", item, **fields), "route_mismatch")
        item.update(work_source="org", allocations=incoming()["allocations"])
        identity = self.save("import", item, **fields)["rows"][0]["id"]
        before = self.rows()[identity]
        parts = [dict(part="self", kind="earned", cents=2000000, member_id="M1"),
                 dict(part="child", kind="earned", cents=1000000, member_id="M2"), incoming()["allocations"][1]]
        split = dict(tx_id=identity, allocations=parts)
        self.save("split", split)
        current = self.rows()[identity]
        for key in ("cents", "kind", "account_id", "to_account_id", "day", "at_us", "precision", "source", "refs"):
            self.assertEqual(before[key], current[key])
        self.assertIn(dict(namespace="bank/demo", ref="bank-42"), current["refs"])
        self.assertEqual(self.query("work_funds")["by_income_member"], {"M1": 2000000, "M2": 1000000})
        duplicate = self.save("import", item, **fields)
        self.assertEqual(duplicate["dispositions"][0]["status"], "existing")
        self.assertEqual(self.rows(), {identity: current})
        for edit in (dict(refs=[]), dict(occurred_at="2026-03-01"), dict(to_account_id="acc_cash")):
            self.reject(self.request("split", dict(split, **edit)), "invalid_request")
        self.reject(self.request("record", dict(current, id="copy")), "invalid_request")
        self.reject(self.request("record", incoming(bank_statement_ref="bank-42")), "invalid_request")
        self.reject(self.request("record", incoming(refs=item["refs"], to_account_id="acc_cash")), "source_conflict")
        self.assertEqual(self.rows(), {identity: current})

    def test_edit_unsettled_split_and_block_undo_while_linked(self):
        identity = self.record(incoming())[0]["id"]
        original = self.rows()[identity]
        parts = incoming()["allocations"]
        parts[0]["member_id"] = "M1"
        edit = self.save("split", dict(tx_id=identity, allocations=parts))
        self.assertEqual(self.query("work_funds")["by_income_member"], {"M1": 3000000})
        paid = self.save("record", outgoing(identity, 100))
        before = self.snapshot()
        with self.subTest(action="undo member split after payment"):
            self.reject(self.request("undo", target_op_id=edit["op_id"]), "settlement_exists")
        self.reject(self.request("split", dict(tx_id=identity, allocations=incoming()["allocations"])),
                    "settlement_exists")
        self.assertEqual(before, self.snapshot())
        self.save("undo", target_op_id=paid["op_id"])
        self.save("undo", target_op_id=edit["op_id"])
        self.assertEqual(self.rows()[identity], original)

    def test_direct_storage_rejects_invalid_state_before_history_is_written(self):
        identity = self.record(incoming())[0]["id"]
        out = self.record(outgoing(identity, 500))[0]["id"]
        before = self.snapshot()
        for action, item, code in [
            ("split", dict(tx_id=out, allocations=[]), "confirmation_required"),
            ("edit", dict(tx_id=out, amount="6"), "settlement_exists"),
            ("split", dict(tx_id=identity, allocations=[dict(part="held", kind="custody", cents=5000000)]),
             "settlement_exists"),
            ("account", dict(id="work", role=None), "invalid_request"),
        ]:
            with self.subTest(action=action, item=item):
                req = self.request(action, item, mode="direct", dry_run=False)
                conflict, = self.cli("write", "--stdin", "--direct", stdin=req, code=2)["conflicts"]
                self.assertEqual(conflict["code"], code)
        self.assertEqual(before, self.snapshot())

    def test_household_transfers_are_neutral(self):
        self.save("account", dict(id="acc_cash", name="工作银行卡"))
        receipt = self.save("record", purchase("123", kind="transfer", account_id="acc_cash",
                                               to_account_id="acc_bank"))
        self.assertEqual(receipt["stats_delta"]["income"], 0)
        self.assertEqual(receipt["allocation_delta"], {"neutral": 12300})
        self.assertEqual(self.query("work_funds")["total"], 0)
        self.assertEqual(self.balances(), {"work": 5000000, "acc_cash": -12300, "acc_bank": 12300})
        self.reject(self.request("account", dict(id="work", role="other")), "invalid_request")

    def test_explicit_role_edit_cannot_reclassify_a_split_route(self):
        self.save("account", dict(id="work", role="household"))
        self.assertEqual(self.query("accounts", "--account-id", "work")["rows"][0]["role"], "household")
        self.reject(self.request("record", incoming()), "route_mismatch")
        self.save("account", dict(id="work", role="work"))
        self.record(incoming())
        for identity, role in (("acc_bank", "work"), ("work", "household")):
            self.reject(self.request("account", dict(id=identity, role=role)), "dependency_exists")

    def test_merged_source_alias_updates_link_not_split_identity(self):
        pkg = legacy.package()
        receipt = legacy.tx("canonical", "transfer", 50000, "11-02", legacy.W, to_account_id="H",
                            bank_statement_ref="same", splits=[dict(id="pay", kind="income", amount=30000),
                                                               dict(id="held", kind="custody", amount=20000)])
        payment = legacy.tx("out", "expense", 123, "11-03",
                            custody_settlements=[legacy.settlement("original", 123, "held")])
        books = [{"ledger": {"transactions": rows}} for rows in
                 ([receipt], [receipt], [dict(receipt, id="original"), payment])]
        merged = merge.align_source_identities(books)[-1]["ledger"]
        self.assertEqual(merged["identity_aliases"], {"original": "canonical"})
        self.assertEqual(merged["transactions"][1]["custody_settlements"],
                         [legacy.settlement("canonical", 123, "held")])
        # A historical payment may still point at the superseded ID.
        pkg["ledger"].update(transactions=[receipt, payment], imports=[], identity_aliases=merged["identity_aliases"])
        pkg["confirmed"].update(merge={}, issuer_domains={"canonical": {"bank": "demo"}},
                                rows={k: {"work_source": legacy.W} for k in ("canonical", "out")},
                                changes=["archive:retired", "role:" + legacy.W])
        source, target = self.root / "alias.json", self.root / "converted.sqlite"
        migrate_v2.migrate(source, legacy.seal(source, pkg), target)
        rows = {r["id"]: r for r in self.query(db=target)["rows"]}
        self.assertEqual(set(rows), {"canonical", "out"})
        self.assertEqual(rows["canonical"]["refs"], [dict(namespace="bank/demo", ref="same")])
        part, = rows["out"]["allocations"]
        self.assertEqual((part["parent_tx"], part["parent_part"], part["cents"]), ("canonical", "held", 12300))
        work, = self.query("accounts", "--account-id", legacy.W, db=target)["rows"]
        self.assertEqual((work["role"], work["outflow"]), ("work", 5000000))
        funds = self.query("work_funds", db=target)
        self.assertEqual(funds["by_income_member"], {"unassigned": 3000000})
        self.assertEqual(funds["totals"]["custody_open"], 1987700)


class CustodyGuardTest(LedgerCase):
    """Account configuration and undo must leave the original settlement route usable."""
    def setUp(self):
        super().setUp()
        self.save("account", account("W", role="work"), account(), account("K"))
        self.save("settings", dict(members={"M": "甲"}))
        self.earned = dict(part="E", kind="earned", cents=3000000)
        self.held = dict(part="C", kind="custody", cents=2000000)

    def receive(self, direct=False):
        route = dict(kind="income", account_id="H") if direct else dict(
            kind="transfer", account_id="W", to_account_id="H")
        row, = self.record(purchase("50000", work_source="org", excluded_from_totals=True,
                                    allocations=[self.earned, self.held], **route))
        return row["id"]

    def move(self, parent, kind="pay"):
        payment = kind == "pay"
        part = dict(part="P", kind=kind, cents=800000 if payment else 1200000,
                    parent_tx=parent, parent_part="C")
        return self.save("record", purchase("8000" if payment else "12000", account_id="H",
                                            occurred_at="2032-11-02" if payment else "2032-11-03",
                                            work_source="org", excluded_from_totals=True, allocations=[part]))

    def blocked(self, req, code="dependency_exists", blocker=None):
        before = self.snapshot()
        for mode in (req, dict(req, mode="confirm", dry_run=False, confirm=True, result_hash="0" * 64)):
            failure = self.reject(mode, code)
            if blocker:
                self.assertIn(blocker, failure["blocking_op_ids"])
            self.assertEqual(self.snapshot(), before)

    def test_pending_custody_keeps_receiver_and_original_work_route_active(self):
        root = self.receive()
        self.move(root)
        self.assertEqual(self.query("work_funds")["totals"]["custody_open"], 1200000)
        for key, role in (("H", "work"), ("W", "household")):
            self.blocked(self.request("account", dict(id=key, archived=True)))
            self.blocked(self.request("account", dict(id=key, role=role)))
        self.save("account", dict(id="K", archived=True))
        close = self.save("record", purchase("12000", kind="transfer", account_id="H", to_account_id="W",
                          occurred_at="2032-11-03", work_source="org", excluded_from_totals=True,
                          allocations=[dict(part="R", kind="return", cents=1200000, parent_tx=root, parent_part="C")]))
        archive = self.save("account", dict(id="W", archived=True), dict(id="H", archived=True))
        self.blocked(self.request("undo", target_op_id=close["op_id"]))
        self.save("undo", target_op_id=archive["op_id"])
        self.save("undo", target_op_id=close["op_id"])
        self.assertEqual(self.query("work_funds")["totals"]["custody_open"], 1200000)

    def test_direct_return_refund_and_undo_of_reactivation(self):
        self.save("account", dict(id="H", archived=True))
        activation = self.save("account", dict(id="H", archived=False))
        root = self.receive(direct=True)
        self.blocked(self.request("undo", target_op_id=activation["op_id"]))
        self.save("account", dict(id="W", archived=True))
        pay = self.move(root)["rows"][0]["id"]
        self.move(root, "return")
        self.assertEqual(self.query("work_funds")["totals"]["custody_open"], 0)
        refund, = self.record(purchase("100", kind="refund", account_id="H", original_id=pay,
                              occurred_at="2032-11-04", work_source="org", excluded_from_totals=True,
                              allocations=[dict(part="RF", kind="pay_refund", cents=10000,
                                                parent_tx=pay, parent_part="P")]))
        self.assertEqual(refund["original_id"], pay)
        self.assertEqual(self.query("work_funds")["totals"]["custody_open"], 10000)
        self.blocked(self.request("account", dict(id="H", archived=True)))

    def test_settled_receipt_blocks_even_earned_only_split_undo_but_not_link_undo(self):
        root = self.receive()
        split = self.save("split", dict(tx_id=root, allocations=[dict(self.earned, member_id="M"), self.held]))
        link = self.save("link", dict(tx_id=root, refs=[dict(namespace="bank/I", ref="proof")]))
        pay = self.move(root)
        self.blocked(self.request("split", dict(tx_id=root, allocations=[self.earned, self.held])),
                     "settlement_exists", pay["op_id"])
        self.blocked(self.request("undo", target_op_id=split["op_id"]), "settlement_exists", pay["op_id"])
        self.save("undo", target_op_id=link["op_id"])
        self.assertEqual(self.query("summary")["members"]["M"]["income"], 3000000)
        self.save("undo", target_op_id=pay["op_id"])
        self.save("undo", target_op_id=split["op_id"])
        self.assertEqual(self.query("summary")["members"]["unassigned"]["income"], 3000000)
