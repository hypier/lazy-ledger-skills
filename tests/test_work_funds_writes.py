"""Work allocations against disposable V5 books only, without HTTP or Git history."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from ledger_core.services import business, mutations, proposals
from ledger_core.domain import merge, validation
from ledger_core.domain.model import empty_ledger
from ledger_core.storage import change_history, repository, transaction


def incoming(**changes):
    return dict(dict(type="transfer", date="2026-01-28", account="work", to_account="acc_bank",
                     amount=50000, splits=[dict(id="pay", kind="income", amount=30000),
                                           dict(id="held", kind="custody", amount=20000)]), **changes)


def link(identity, amount, split_id="held"):
    return dict(incoming_id=identity, split_id=split_id, amount=amount)


def outgoing(identity, amount, **changes):
    return dict(dict(type="expense", date="2026-01-30", account="acc_bank", amount=amount,
                     custody_settlements=[link(identity, amount)]), **changes)


class WorkFundsWrites(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = Path(folder.name) / "synthetic.json"
        env = patch.dict(os.environ, HOME=folder.name, LAZY_LEDGER_HOME=folder.name,
                         LAZY_LEDGER_FILE=str(self.book), LAZY_PYTHON=sys.executable,
                         GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
                         GIT_CEILING_DIRECTORIES=folder.name)
        env.start()
        self.addCleanup(env.stop)
        subprocess.run([str(SCRIPTS / "ledger"), "init", "--ledger", str(self.book), "--git-mode", "off"],
                       cwd=folder.name, check=True, capture_output=True)
        change_history.split(self.book)
        ledger = repository.load(self.book)
        account = mutations.add_account(ledger, SimpleNamespace(
            id="work", name="工行工作卡", type="bank", role="work", opening=50000, default=False))
        self.assertEqual(account.get("role"), "work")
        repository.save(self.book, ledger)

    def state(self):
        return {p.relative_to(self.book.parent): p.read_bytes() for p in self.book.parent.rglob("*")
                if p.is_file() and not p.name.endswith(".lock")}

    def request(self, operation, **params):
        ledger = repository.load(self.book, current_only=True)
        return dict(operation_id=operation, expected_revision=ledger["revision"],
                    context_token=repository.write_token(ledger), **params)

    def execute(self, action, operation, **params):
        return business.execute(self.book, action, self.request(operation, **params), require_context=True)

    def record(self, operation, *items):
        return self.execute("record", operation, items=list(items))

    def rows(self):
        return {row["id"]: row for row in repository.load(self.book)["transactions"]}

    def test_one_cash_movement_replay_and_cross_month_settlement(self):
        request = self.request("in", items=[incoming()])
        with patch.object(transaction, "commit", wraps=transaction.commit) as commit:
            result = business.execute(self.book, "record", request)
            self.assertEqual(commit.call_count, 1)
        self.assertEqual({a["id"]: a["balance"] for a in result["balances"]}, {"work": 0, "acc_bank": 50000})
        identity = result["added"][0]["id"]
        self.assertEqual(list(self.rows()), [identity])
        self.assertEqual(self.rows()[identity]["splits"], incoming()["splits"])
        first = self.record("first", outgoing(identity, 8000))
        self.assertEqual(first["balances"][0]["balance"], 42000)
        last = self.record("last", outgoing(identity, "12000.00", date="2026-02-10"))
        self.assertEqual(last["balances"][0]["balance"], 30000)
        rows = self.rows()
        self.assertEqual(len(rows), 3)
        self.assertNotIn("custody_settlements", rows[identity])
        row = rows[last["added"][0]["id"]]
        self.assertEqual(row["occurred_at"][:10], "2026-02-10")
        self.assertEqual(row["custody_settlements"], [link(identity, 12000)])
        before = self.state()
        self.assertTrue(business.execute(self.book, "record", request)["replayed"])
        with self.assertRaisesRegex(business.RequestError, "operation_id_conflict"):
            business.execute(self.book, "record", dict(request, items=[incoming(amount=1)]))
        self.assertEqual(before, self.state())

    def preview(self, *items):
        ledger = repository.load(self.book, read_only=True, current_only=True)
        ledger.preview_only = ledger.strict_accounts = True
        args = business._transaction_args(self.request("preview", items=list(items), ledger=str(self.book)))
        return mutations.add_to_ledger(args, ledger, request_hash="preview", compact=True)

    def proposal(self, *operations, **extra):
        request = dict(reason="Synthetic correction", operations=list(operations), **extra)
        return proposals.prepare(self.book, request, persist=False)

    def test_preview_commit_cent_precision_and_explicit_members_only(self):
        parts = [dict(id="pay", kind="income", amount="0.10", member_id="本人"),
                 dict(id="baby", kind="income", amount="0.20", member_id="宝宝"),
                 dict(id="unknown", kind="income", amount="0.01"),
                 dict(id="held", kind="custody", amount="0.10")]
        event = incoming(amount="0.41", splits=parts)
        before = self.state()
        preview = self.preview(event)
        self.assertFalse(preview["saved"])
        self.assertEqual(before, self.state())
        receipt = self.record("actual", event)
        row = self.rows()[receipt["added"][0]["id"]]
        self.assertEqual(preview["added"][0]["splits"], row["splits"])
        self.assertEqual([part["amount"] for part in row["splits"]], [0.1, 0.2, 0.01, 0.1])
        self.assertEqual([p.get("member_id") for p in row["splits"]], ["本人", "宝宝", None, None])
        self.assertNotIn("x_member", row)
        self.assertEqual(event["splits"][0]["amount"], "0.10")
        self.record("first", outgoing(row["id"], "0.03"))
        self.record("last", outgoing(row["id"], "0.07", date="2026-02-01"))
        with self.assertRaises(business.RequestError):
            self.record("excess", outgoing(row["id"], "0.01"))

    def test_invalid_split_or_partial_batch_is_never_persisted(self):
        pay, held = incoming()["splits"]
        bad = [incoming(splits=parts) for parts in ([], None, {}, [None], [pay], [pay, dict(held, id="pay")],
               [pay, dict(held, member_id="宝宝")], [dict(pay, member_id=" "), held], [pay, dict(held, id="")],
               [dict(pay, kind="other"), held], [dict(pay, extra=1), held], [pay, dict(held, amount=20000.01)])]
        bad += [incoming(splits=[pay, dict(held, amount=value)])
                for value in ("20000.001", "NaN", "Infinity", 0, -1, True, None, [], "bad")]
        bad += [incoming(amount="49999.999"), incoming(account="acc_cash"),
                incoming(account="acc_bank", to_account="work"), incoming(type="income")]
        before = self.state()
        for row in bad:
            with self.subTest(row=row), self.assertRaises((ValueError, SystemExit)):
                self.preview(row)
            with self.subTest(row=row), self.assertRaises(business.RequestError):
                self.record("batch", dict(type="expense", amount=50, account="acc_cash"), row)
        with self.assertRaises(business.RequestError):
            self.execute("record", "partial", save_clear=True, original="合成",
                         items=[incoming(), dict(type="expense", note="午餐", amount=None)])
        self.assertEqual(before, self.state())

    def test_wrong_links_rejected_at_both_ends(self):
        identity = self.record("in", incoming())["added"][0]["id"]
        old = self.record("old", outgoing(identity, 8000))["added"][0]["id"]
        bad = [outgoing(identity, 12000.01), outgoing(identity, 1, date="2026-01-27"),
               outgoing(identity, 1, type="income"), outgoing(identity, 1, advance="open"),
               outgoing(identity, 1, account="acc_cash"), outgoing(identity, 1, account="work"),
               outgoing(identity, 1, type="transfer", to_account="acc_cash")]
        bad += [outgoing(identity, 2000, custody_settlements=parts) for parts in (
            [link(identity, 2000.01)], [link(identity, 1), link(identity, 1)], [link(identity, 1, "pay")],
            [link(identity, 1, "missing")], [link("missing", 1)], [link(old, 1)],
            [link(identity, -1)], [link(identity, 0)], [link(identity, True)], [link(identity, "1.001")],
            [dict(link(identity, 1), outgoing_id=old)], [dict(link(identity, 1), occurred_at="2026-02-01")],
            [], None, "bad", [None])]
        before = self.state()
        for row in bad:
            with self.subTest(row=row), self.assertRaises(business.RequestError):
                self.record("bad", row)
        self.assertEqual(before, self.state())
        final = outgoing(identity, 12000, date="2026-02-01", type="transfer", to_account="work")
        result = self.record("return", final)
        self.assertEqual({a["id"]: a["balance"] for a in result["balances"]}, {"work": 12000, "acc_bank": 30000})

    def test_same_cash_movement_requires_review_even_without_a_note(self):
        identity = self.record("in", incoming())["added"][0]["id"]
        original = self.record("original", dict(type="expense", date="2026-01-30", account="acc_bank",
                                                amount=8000))["added"][0]
        before = self.state()
        for row, existing in ((incoming(), identity), (outgoing(identity, 8000), original["id"])):
            with self.assertRaisesRegex(business.RequestError, "likely_duplicate") as duplicate:
                self.record("duplicate", row)
            self.assertEqual(duplicate.exception.payload["candidates"][0]["id"], existing)
        self.assertEqual(before, self.state())

    def test_concurrent_settlements_and_journal_recovery(self):
        identity = self.record("in", incoming())["added"][0]["id"]
        request = self.request("first", items=[outgoing(identity, 15000)])

        def attempt(name):
            try:
                return business.execute(self.book, "record", dict(request, operation_id=name))
            except business.RequestError as exc:
                return exc.payload["error"]

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, ("first", "second")))
        self.assertEqual(results.count("stale_revision"), 1)
        self.assertEqual(len(self.rows()), 2)
        final = self.request("last", items=[outgoing(identity, 5000, date="2026-02-10")])
        with patch.object(transaction, "write_text_secure", side_effect=OSError("interrupted install")):
            with self.assertRaises(business.RequestError):
                business.execute(self.book, "record", final)
        result = business.execute(self.book, "record", final)
        self.assertTrue(result["replayed"])
        rows = self.rows()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[result["added"][0]["id"]]["custody_settlements"], [link(identity, 5000)])
        self.assertEqual(sum(p["amount"] for r in rows.values() for p in r.get("custody_settlements", [])), 20000)

    def test_existing_outflow_partial_allocation_and_undo_keeps_cash(self):
        one = self.record("one", incoming())["added"][0]["id"]
        two = self.record("two", incoming(date="2026-01-29"))["added"][0]["id"]
        expense = dict(type="expense", date="2026-02-05", account="acc_bank", amount=105)
        out = self.record("out", expense)["added"][0]["id"]
        original = self.rows()[out]
        first = link(one, 60)
        second = link(two, 40)
        op = dict(action="update", id=out, set={"custody_settlements": [first]})
        plan = self.proposal(op)
        result = proposals.commit(self.book, plan, receipt_details=True)
        self.assertTrue(proposals.commit(self.book, plan, receipt_details=True)["replayed"])
        self.assertEqual(result["transactions"][0]["custody_settlements"], [first])
        self.assertEqual(result["balances"][0]["balance"], 99895)
        self.assertEqual(len(self.rows()), 3)
        ledger = repository.load(self.book)
        args = business._transaction_args(dict(id=out, custody_settlements=[second]))
        updated = mutations.update_transaction(ledger, args)
        self.assertEqual(updated["custody_settlements"], [first, second])
        with self.assertRaises(ValueError):
            mutations.update_transaction(repository.load(self.book), business._transaction_args(
                dict(id=out, custody_settlements=[first])))
        with self.assertRaises(ValueError):
            self.proposal(dict(op, set={"custody_settlements": [first, link(two, 46)]}))
        with self.assertRaises(ValueError):
            self.proposal(dict(op, set={"custody_settlements": [second]}), undo_of="one")
        before = self.state()
        undo = dict(target_operation_id=result["operation_id"])
        self.assertFalse(self.execute("undo", "preview", **undo)["saved"])
        self.assertEqual(before, self.state())
        self.execute("undo", "undo", apply=True, **undo)
        self.assertEqual(self.rows()[out], original)
        self.assertEqual(len(self.rows()), 3)

    def test_linked_cash_is_protected_until_exact_undo(self):
        identity = self.record("receipt", incoming())["added"][0]["id"]
        out = self.record("paid", outgoing(identity, 8000))["added"][0]["id"]
        before = self.state()
        changed = [dict(id="pay", kind="income", amount=29000), dict(id="held", kind="custody", amount=21000)]
        with self.assertRaises(ValueError):
            self.proposal(dict(action="update", id=identity, set={"splits": changed}))
        with self.assertRaises(ValueError):
            self.proposal(dict(action="delete", id=out), dict(action="delete", id=identity))
        for key in (identity, out):
            with self.assertRaises(business.RequestError):
                self.execute("delete", "delete", id=key, confirm=True)
            for fields in (dict(amount=55000), dict(date="2026-01-29"), dict(excluded_from_totals=True)):
                with self.subTest(key=key, fields=fields), self.assertRaises(business.RequestError):
                    self.execute("update", "edit", id=key, **fields)
        with self.assertRaises(business.RequestError):
            self.execute("undo", "bad", target_operation_id="receipt", apply=True)
        with self.assertRaises(business.RequestError):
            self.execute("update_account", "archive", id="acc_bank", archive=True)
        with self.assertRaises(ValueError):
            self.proposal(dict(action="update", id="work", collection="accounts", set=dict(role="household")))
        self.assertEqual(before, self.state())
        self.execute("undo", "undo-out", target_operation_id="paid", apply=True)
        self.assertEqual(list(self.rows()), [identity])
        with self.assertRaises(business.RequestError):
            self.execute("undo", "twice", target_operation_id="paid", apply=True)
        self.execute("undo", "undo-in", target_operation_id="receipt", apply=True)
        self.assertEqual(self.rows(), {})

    def test_import_then_split_same_id_and_reimport(self):
        content = ("occurred_at,type,amount,account,to_account,source_transaction_id\n"
                   "2026-01-28,transfer,50000,work,acc_bank,bank-42\n")
        params = dict(content=content, provider="bank", expected_count=1, expected_total=50000)
        preview = self.execute("import", "preview", **params)
        self.assertTrue(preview["ready"])
        self.execute("import", "commit", **params, preview_token=preview["preview_token"], apply=True)
        identity, = self.rows()
        before = self.rows()[identity]
        parts = [dict(id="self", kind="income", amount=20000, member_id="本人"),
                 dict(id="child", kind="income", amount=10000, member_id="宝宝"), incoming()["splits"][1]]
        args = business._transaction_args(dict(id=identity, splits=parts))
        updated = mutations.update_transaction(repository.load(self.book), args)
        self.assertEqual(updated["splits"], parts)
        plan = self.proposal(dict(action="update", id=identity, set={"splits": parts}))
        proposals.commit(self.book, plan)
        current = self.rows()[identity]
        for key in ("amount", "type", "account_id", "to_account_id", "occurred_at", "source", "sources"):
            self.assertEqual(before[key], current[key])
        self.assertEqual(current["sources"][0]["transaction_id"], "bank-42")
        duplicate = self.execute("import", "reimport", **params)
        self.assertEqual((duplicate["changed"], duplicate["dispositions"][0]["state"]), (0, "existing"))
        self.assertEqual(len(self.rows()), 1)
        for edit in (dict(sources=[]), dict(occurred_at="2026-03-01"), dict(to_account_id="acc_cash")):
            with self.assertRaises(ValueError):
                self.proposal(dict(action="update", id=identity, set=edit))
        with self.assertRaises(ValueError):
            self.proposal(dict(action="add", after=dict(current, id="copy")))
        with self.assertRaises(ValueError):
            self.proposal(dict(action="add", after=dict(id="legacy", type="transfer", bank_statement_ref="bank-42",
                                                        amount=50000, occurred_at="2026-01-28",
                                                        account_id="work", to_account_id="acc_bank")))

    def test_edit_unsettled_split_and_block_undo_while_linked(self):
        identity = self.record("in", incoming())["added"][0]["id"]
        original = self.rows()[identity]
        parts = incoming()["splits"]
        parts[0]["member_id"] = "本人"
        operation = dict(action="update", id=identity, set=dict(splits=parts))
        edit = proposals.commit(self.book, self.proposal(operation))
        self.assertEqual(self.rows()[identity]["splits"], parts)
        self.record("paid", outgoing(identity, 1))
        before = self.state()
        with self.assertRaises(business.RequestError):
            self.execute("undo", "earlier", target_operation_id=edit["operation_id"], apply=True)
        with self.assertRaises(ValueError):
            mutations.update_transaction(repository.load(self.book), business._transaction_args(
                dict(id=identity, splits=original["splits"])))
        self.assertEqual(before, self.state())
        self.execute("undo", "unlink", target_operation_id="paid", apply=True)
        self.execute("undo", "revert", target_operation_id=edit["operation_id"], apply=True)
        self.assertEqual(self.rows()[identity], original)

    def test_direct_storage_rejects_invalid_state_before_history_is_written(self):
        identity = self.record("in", incoming())["added"][0]["id"]
        out = self.record("out", outgoing(identity, 5))["added"][0]["id"]
        before = self.state()
        for key, fields in [(out, {"custody_settlements": []}), (out, {"amount": 6}),
                            (identity, {"splits": [dict(id="held", kind="custody", amount=50000)]})]:
            ledger = repository.load(self.book, current_only=True)
            next(r for r in ledger["transactions"] if r["id"] == key).update(fields)
            with self.assertRaises(ValueError):
                repository.save(self.book, ledger)
        ledger = repository.load(self.book)
        next(a for a in ledger["accounts"] if a["id"] == "work").pop("role")
        with self.assertRaises(ValueError):
            repository.save(self.book, ledger)
        self.assertEqual(before, self.state())

    def test_old_rows_stay_unchanged_and_household_transfers_keep_their_nature(self):
        old = empty_ledger()
        old["schema_version"] = 1
        old["accounts"][0]["name"] = "工作银行卡"
        old["transactions"] = [dict(id="old", amount=10, type="transfer", occurred_at="2026-01-10",
                                    x_member="本人", account_id="acc_cash", to_account_id="acc_bank")]
        snapshot = deepcopy(old)
        validation.validate(old)
        self.assertEqual(snapshot, old)
        row = self.record("plain", dict(type="transfer", account="acc_cash", to_account="acc_bank", amount=123))
        self.assertEqual(row["batch_totals"]["income"], 0)
        self.assertNotIn("splits", next(iter(self.rows().values())))
        with self.assertRaises(ValueError):
            self.proposal(dict(action="update", id="work", collection="accounts", set=dict(role="other")))

    def test_explicit_role_edit_cannot_reclassify_a_split_route(self):
        ledger = repository.load(self.book)
        def role(identity, value):
            return mutations.update_account(ledger, SimpleNamespace(
                id=identity, name=None, type=None, opening=None, archive=False, unarchive=False,
                default=False, role=value))

        self.assertEqual(role("work", "household")["role"], "household")
        repository.save(self.book, ledger)
        with self.assertRaises(business.RequestError):
            self.record("named-work", incoming())
        ledger = repository.load(self.book)
        role("work", "work")
        repository.save(self.book, ledger)
        self.record("in", incoming())
        for account, value in (("acc_bank", "work"), ("work", "household")):
            ledger = repository.load(self.book)
            with self.assertRaises(ValueError):
                role(account, value)

    def test_merged_source_alias_updates_link_not_split_identity(self):
        identity = self.record("in", incoming())["added"][0]["id"]
        out = self.record("out", outgoing(identity, 123))["added"][0]["id"]
        rows = self.rows()
        rows[identity]["sources"] = [dict(provider="bank", transaction_id="same")]
        other = dict(rows[identity], id="canonical")
        books = [{"ledger": {"transactions": txs}} for txs in ([other], [other], list(rows.values()))]
        merged = merge.align_source_identities(books)[-1]["ledger"]
        payment = next(row for row in merged["transactions"] if row["id"] == out)
        self.assertEqual(payment["custody_settlements"], [link("canonical", 123)])
