"""Business boundary, CLI and real loopback routes. Only isolated, synthetic books."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ledger_server
from ledger_core.adapters.runtime_cli import context
from ledger_core.services import business, history, inspections, profile, runtime
from ledger_core.storage import change_history, repository, transaction


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = Path(folder.name) / "test.json"
        self.env = dict(os.environ, LAZY_LEDGER_FILE=str(self.book), LAZY_LEDGER_HOME=folder.name,
                        LAZY_PYTHON=sys.executable, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CEILING_DIRECTORIES=folder.name, GIT_ALLOW_PROTOCOL="file")
        self.cli("init", "--git-mode", "off")
        self.cli("history", "split-local")
        self.assertEqual(Path(context(self.book, "record")["profile_path"]), profile.profile_path(self.book).resolve())

    def cli(self, *args, stdin=None, code=0):
        proc = subprocess.run([str(SCRIPTS / "ledger"), *args], env=self.env, cwd=self.book.parent,
                              text=True, capture_output=True, input=stdin, timeout=20)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return proc.stderr if code else proc.stdout

    def guard(self, name):
        view = context(self.book, "record")
        return dict(expected_revision=view["revision"], context_token=view["write_token"], operation_id=name)

    def execute(self, action, **params):
        return business.execute(self.book, action, params)

    def record(self, name, *items):
        return self.execute("record", operation_id=name, items=list(items))

    def state(self):
        return (self.book.read_bytes(), profile.profile_path(self.book).read_bytes(),
                (profile.runtime_dir(self.book) / "runtime.json").read_bytes(),
                sorted(change_history.directory(self.book).glob("*.json")),
                sorted(transaction.snapshot_dir(self.book).glob("*.json")))


class BusinessTest(Fixture):
    def test_one_load_minimal_receipt_and_old_read_path(self):
        row = dict(note="打车", method="现金", date="昨天", category="交通", amount="2.675")
        with (patch.object(repository, "load", wraps=repository.load) as load,
              patch.object(profile, "read", wraps=profile.read) as rules,
              patch.object(runtime, "read", wraps=runtime.read) as manifest,
              patch.object(inspections, "build_review_queue", side_effect=AssertionError("full scan")),
              patch.object(change_history, "hydrate", side_effect=AssertionError("history"))):
            receipt = self.record("ride", row)
            self.assertEqual((load.call_count, rules.call_count, manifest.call_count), (1, 1, 1))
        self.assertEqual(set(receipt), {"operation_id", "revision", "added", "count", "batch_totals", "history", "balances"})
        added, = receipt["added"]
        self.assertEqual(added["occurred_at"][:10], (date.today() - timedelta(days=1)).isoformat())
        self.assertEqual((added["account_id"], added["amount"]), ("acc_cash", 2.68))
        self.assertEqual(receipt["balances"][0]["balance"], -2.68)
        self.assertNotIn("field_evidence", added)
        current = repository.load(self.book)
        self.assertIn("field_evidence", current["transactions"][0])
        self.assertEqual(current["changes"][-1]["evidence"]["input"]["items"], [row])
        self.assertIn("usage_profile", current["preferences"])
        self.assertEqual(json.loads(self.cli("summary", "--json", "--month", added["occurred_at"][:7]))["totals"]["expense"], 2.68)

    def test_cli_stdin_retry_duplicate_and_read_only_errors(self):
        request = dict(action="record", operation_id="a", items=[dict(amount=8, type="expense", note="茶")])
        result = json.loads(self.cli("request", stdin=json.dumps(request)))
        saved = self.state()
        retry = json.loads(self.cli("request", "--input", json.dumps(request)))
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["added"], result["added"])
        for bad, code in ((dict(request, operation_id="b"), "likely_duplicate"),
                          (dict(request, items=[]), "operation_id_conflict"),
                          (dict(request, remember=True, operation_id="c"), "unsupported_fields"),
                          (dict(action="transactions", sql="SELECT *"), "unsupported_fields"),
                          (dict(action="transactions", ledger="other.json"), "unsupported_fields"),
                          (dict(action="sql"), "unsupported_request")):
            error = self.cli("request", stdin=json.dumps(bad), code=2)
            self.assertEqual(json.loads(error)["error"], code)
        self.assertEqual(saved, self.state())

    def test_concurrent_guard_stale_profile_and_request_replay(self):
        guard = self.guard("first")
        def attempt(op):
            try:
                return self.execute("record", **{**guard, "operation_id": op}, text="午饭18")
            except business.RequestError as exc:
                return exc.payload["error"]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, ("a", "b")))
        self.assertIn("stale_revision", results)
        receipt, = [r for r in results if isinstance(r, dict)]
        self.assertTrue(attempt(receipt["operation_id"])["replayed"])
        guard = self.guard("other")
        path = profile.profile_path(self.book)
        path.write_text(path.read_text() + "\nchanged")
        self.assertEqual(attempt("other"), "stale_revision")
        self.assertEqual(len(repository.load(self.book)["transactions"]), 1)

    def test_single_commit_mixed_batch_and_atomic_failures(self):
        rows = [dict(type="expense", amount=38, note="咖啡"), dict(type="income", amount=80, note="奖金"),
                dict(type="transfer", account="acc_bank", to_account="acc_credit", amount=50, note="还信用卡")]
        before = self.state()
        for bad in (dict(rows[-1], to_account="acc_bank"), dict(type="income", amount=50, note="信用卡还款"),
                    dict(type="expense", amount=True), dict(type="expense", amount=4, account="unknown"),
                    rows[0], dict(type="transfer", amount=5), dict(note="尾号 1234 打车", amount=6)):
            with self.assertRaises(business.RequestError):
                self.record("mixed", *rows[:2], bad)
            self.assertEqual(self.state(), before)
        with patch.object(transaction, "commit", wraps=transaction.commit) as commit:
            result = self.record("mixed", *rows)
            self.assertEqual(commit.call_count, 1)
        self.assertEqual(result["batch_totals"], dict(expense=38, income=80, net=42, transfer=50, refund=0))
        self.assertEqual({a["id"] for a in result["balances"]}, {"acc_bank", "acc_credit"})
        self.assertEqual(len(repository.load(self.book)["changes"][-1]["changes"]), 3)

    def test_partial_and_resume_keep_line_identity_and_undo_skip(self):
        rows = [dict(type="expense", amount=20, note="早餐"), dict(type="expense", amount=None, note="咖啡"),
                dict(type="income", amount=None, note="稿费")]
        with self.assertRaises(business.RequestError):
            self.execute("record", items=rows, original="合计30元", save_clear=True, operation_id="first")
        result = self.execute("record", items=rows, original="早餐20，咖啡和稿费忘了金额", save_clear=True,
                              operation_id="first")
        self.assertEqual(result["saved_lines"], [1])
        args = dict(**self.guard("second"), resume_operation="first", answers=[{"line": 2, "amount": 9}],
                    corrections=[{"line": 1, "amount": 15}])
        resumed = self.execute("resume", **args)
        self.assertEqual(resumed["batch_totals"]["expense"], 24)
        self.assertEqual(resumed["pending"][0]["line"], 3)
        self.assertTrue(self.execute("resume", **args)["replayed"])
        self.execute("resume", **self.guard("skip"), resume_operation="first", answers=[dict(line=3, skip=True)])
        self.execute("undo", **self.guard("reopen"), target_operation_id="skip", apply=True)
        self.assertEqual(context(self.book, "record")["pending_entries"][0]["pending"][0]["line"], 3)

    def test_confirmed_rules_apply_only_when_lacking_explicit_facts(self):
        params = dict(**self.guard("coffee"), phrase="咖啡", amount=18, category="餐饮", account="acc_bank")
        with self.assertRaisesRegex(business.RequestError, "confirmation_required"):
            self.execute("set_rule", **params)
        self.assertEqual(self.execute("rules")["rules"], [])
        self.execute("set_rule", **params, confirm=True)
        doc = profile.profile_path(self.book).read_bytes()
        row, = self.record("a", dict(note="咖啡"))["added"]
        self.assertEqual((row["amount"], row["account_id"], row["category"]), (18, "acc_bank", "餐饮"))
        explicit, = self.record("b", dict(note="咖啡", account="acc_cash", amount=23, category="咖啡茶饮"))["added"]
        self.assertEqual((explicit["amount"], explicit["account_id"], explicit["category"]), (23, "acc_cash", "咖啡茶饮"))
        self.assertEqual(doc, profile.profile_path(self.book).read_bytes())
        by_id = {tx["id"]: tx for tx in repository.load(self.book)["transactions"]}
        self.assertEqual(by_id[explicit["id"]]["field_evidence"]["amount"]["kind"], "interpreted")
        self.assertEqual(by_id[row["id"]]["field_evidence"]["amount"]["kind"], "confirmed_rule")

    def test_ambiguous_method_does_not_charge_first_account_or_default(self):
        self.execute("add_account", **self.guard("account"), name="储蓄", type="bank", default=True)
        before = self.state()
        with self.assertRaisesRegex(business.RequestError, "account_confirmation_required"):
            self.record("a", dict(type="expense", amount=30, method="bank"))
        self.assertEqual(self.state(), before)
        self.execute("set_budget", **self.guard("budget"), category="交通", amount="2.675")
        self.assertEqual(repository.load(self.book)["budgets"][0]["amount"], 2.68)

    def test_conflicting_confirmed_rules_and_implicit_transfer_are_reviewed(self):
        for phrase, account in (("咖啡", "acc_cash"), ("早餐", "acc_bank")):
            self.execute("set_rule", **self.guard(phrase), phrase=phrase, account=account, confirm=True)
        before = self.state()
        with self.assertRaisesRegex(business.RequestError, "rule_confirmation_required"):
            self.record("mixed", dict(type="expense", amount=28, note="早餐咖啡"))
        with self.assertRaisesRegex(business.RequestError, "transfer_accounts_required"):
            self.execute("record", operation_id="withdraw", text="微信提现500")
        with self.assertRaisesRegex(business.RequestError, "transfer_confirmation_required"):
            self.record("repay", dict(note="信用卡还款", amount=28, category="收入"))
        self.assertEqual(before, self.state())

    def test_external_mutation_after_rule_selection_aborts_before_commit(self):
        before = self.book.read_bytes()
        original = profile.updated_document
        def change(ledger, path):
            doc = profile.profile_path(path)
            doc.write_text(doc.read_text() + "\nChanged concurrently")
            return original(ledger, path)
        with patch.object(profile, "updated_document", side_effect=change):
            with self.assertRaisesRegex(business.RequestError, "stale_revision"):
                self.record("stale", dict(type="expense", amount=5))
        self.assertEqual(before, self.book.read_bytes())
        self.assertFalse(history.pending(self.book))

    def test_import_ambiguous_cross_source_link_preserves_evidence(self):
        wechat = ("交易时间,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号\n"
                  "2026-10-01,饭馆,午饭,支出,28,,支付成功,wx1\n")
        bank = "交易日期,摘要,支出金额,收入金额,余额,流水号\n2026-10-02,微信支付-饭馆,28,,72,b1\n"
        params = dict(**self.guard("wechat"), content=wechat)
        preview = self.execute("import", **params)
        self.execute("import", **params, preview_token=preview["preview_token"], apply=True)
        identity = preview["dispositions"][0]["id"]
        params = dict(**self.guard("bank"), content=bank, account="银行卡")
        before = self.state()
        self.assertFalse(self.execute("import", **params)["ready"])
        self.assertEqual(before, self.state())
        params["links"] = {"2": identity}
        plan = self.execute("import", **params)
        self.execute("import", **params, apply=True, preview_token=plan["preview_token"])
        row, = repository.load(self.book)["transactions"]
        self.assertEqual(row["account_id"], "acc_bank")
        self.assertEqual([s["transaction_id"] for s in row["sources"]], ["wx1", "b1"])

    def test_failed_synchronous_snapshot_retries_without_duplicate(self):
        self.cli("history", "configure", "--mode", "local")
        args = dict(operation_id="sync", background_history=False, items=[dict(type="expense", amount=15)])
        with patch.object(history, "git", side_effect=OSError("offline")):
            receipt = self.execute("record", **args)
        self.assertEqual(receipt["history"]["state"], "pending")
        self.assertTrue(self.execute("record", **args)["replayed"])
        self.cli("history", "save")
        self.assertFalse(history.pending(self.book))
        self.assertEqual(json.loads(history.git(self.book, "show", "HEAD:ledger.json").stdout), change_history.read(self.book))
        self.assertEqual(len(repository.load(self.book)["transactions"]), 1)

    def test_linked_settlement_requires_coordinated_edit(self):
        result = self.record("linked", dict(note="垫付", type="expense", amount=90, advance="open", date="昨天"),
                             dict(type="income", note="报销到账", amount=90, date="今天"))
        self.assertEqual(len(result["advance_settlements"]), 1)
        before = self.state()
        for action, data in (("update", {"amount": 7}), ("delete", {"confirm": True})):
            with self.assertRaises(business.RequestError):
                self.execute(action, **self.guard("bad"), id=result["added"][0]["id"], **data)
            self.assertEqual(self.state(), before)
        self.execute("undo", **self.guard("revert"), target_operation_id="linked", apply=True)
        self.assertEqual(repository.load(self.book)["transactions"], [])

    def test_source_preview_reconciliation_import_and_duplicate(self):
        text = "occurred_at\ttype\tamount\tmerchant\tsource_transaction_id\n2026-11-01\texpense\t15\t商家\tAB123\n"
        params = dict(**self.guard("file"), content=text, expected_count=1, expected_total=15)
        before = self.state()
        bad = self.execute("import", **{**params, "expected_count": 2})
        self.assertFalse(bad["ready"])
        self.assertTrue(bad["mismatches"])
        preview = self.execute("import", **params)
        self.assertTrue(preview["ready"])
        self.assertEqual(before, self.state())
        with self.assertRaisesRegex(business.RequestError, "stale_import_preview"):
            self.execute("import", **params, apply=True, preview_token="wrong")
        applied = dict(**params, apply=True, preview_token=preview["preview_token"])
        result = self.execute("import", **applied)
        self.assertTrue(result["saved"])
        self.assertEqual(result["dispositions"], preview["dispositions"])
        self.assertTrue(self.execute("import", **applied)["replayed"])
        duplicate = dict(**self.guard("again"), content=text)
        plan = self.execute("import", **duplicate)
        self.assertEqual(plan["dispositions"][0]["state"], "existing")
        self.assertFalse(self.execute("import", **duplicate, apply=True, preview_token=plan["preview_token"])["saved"])
        self.assertEqual(len(repository.load(self.book)["transactions"]), 1)

    def test_crash_after_journal_and_worker_failure_survive_restart_in_order(self):
        self.cli("history", "configure", "--mode", "local")
        with patch.object(transaction, "write_text_secure", side_effect=OSError("power loss")):
            with self.assertRaises(business.RequestError):
                self.record("first", dict(type="expense", amount=9))
        ctx = json.loads(self.cli("context", "--task", "record"))
        self.assertTrue(ctx["git"]["snapshot_pending"])
        self.assertTrue(self.record("first", dict(type="expense", amount=9))["replayed"])
        initial = change_history.read(self.book)
        with patch.object(history, "start_worker", side_effect=OSError("launch failed")):
            receipt = self.record("second", dict(type="income", amount=10))
        self.assertEqual(receipt["history"]["state"], "pending")
        self.assertTrue(self.execute("rules")["snapshot_pending"])
        self.cli("history", "save")
        self.assertFalse(history.pending(self.book))
        self.assertEqual(json.loads(history.git(self.book, "show", "HEAD^:ledger.json").stdout), initial)
        self.assertEqual(json.loads(history.git(self.book, "show", "HEAD:ledger.json").stdout), change_history.read(self.book))
        self.assertEqual(history.git(self.book, "remote").stdout, "")


class RoutesTest(Fixture):
    def setUp(self):
        super().setUp()
        handler = ledger_server.make_handler(self.book)
        handler.log_message = lambda *args: None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, status=200, origin=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            headers = {"Content-Type": "application/json"}
            if origin:
                headers["Origin"] = origin
            connection.request(method, "/api/" + path, None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            payload = json.load(response)
            self.assertEqual(response.status, status, payload)
            return payload
        finally:
            connection.close()

    def test_no_unguarded_routes_and_budget_retry_is_bound_to_profile(self):
        initial = self.state()
        for route in ["budgets", "workbench/budgets", "workbench/transactions", "transactions", "accounts",
                      "categories", "rules", "habits", "bills", "record"]:
            self.request("POST", route, {"amount": 1, "expected_revision": 0}, status=400)
        for route in ["accounts/a", "transactions/a", "workbench/transactions/a", "categories/a", "habits/a"]:
            self.request("PATCH", route, {"name": "test"}, status=400)
        for route in ["budgets/a", "rules/a", "habits/a"]:
            self.request("DELETE", route, {"confirm": True}, status=400)
        self.assertEqual(self.state(), initial)
        params = {**self.guard("budget"), "amount": "300", "month": "2025-06"}
        doc = profile.profile_path(self.book)
        doc.write_text(doc.read_text() + "\nconfirmed note\n")
        before = self.state()
        self.request("POST", "budgets", params, status=409)
        self.request("POST", "workbench/budgets", params, status=409)
        self.assertEqual(self.state(), before)
        params.update(self.guard("budget"))
        with patch.object(business, "execute", wraps=business.execute) as execute:
            receipt = self.request("POST", "budgets", params)
            self.assertEqual(execute.call_count, 1)
            self.assertEqual(execute.call_args.args[1], "set_budget")
        self.assertEqual(receipt["revision"], params["expected_revision"] + 1)
        saved = self.state()
        self.assertTrue(self.request("POST", "workbench/budgets", params)["replayed"])
        self.request("POST", "budgets", {**params, "amount": "301"}, status=409)
        route = "budgets/" + receipt["budget"]["id"]
        remove = self.guard("remove-budget")
        self.request("DELETE", route, remove, status=400)
        self.assertEqual(self.state(), saved)
        self.assertTrue(self.request("DELETE", route, {**remove, "confirm": True})["saved"])

    def test_old_and_new_views_use_checkup_without_sync(self):
        import ledger_tool
        import io
        from contextlib import redirect_stdout
        before = self.state()
        with patch.object(history, "flush_auto_sync", side_effect=AssertionError("read must not sync")):
            for action, route in [("workbench", "view"), ("checkup", "checkup"),
                                  ("group", "group"), ("month_check", "month-check")]:
                path = route + "?month=2025-06&details=1"
                with patch.object(business, "execute", wraps=business.execute) as execute:
                    new = (self.request("POST", route, {"month": "2025-06", "details": True}) if action == "group"
                           else self.request("GET", path))
                    alias = "workbench?month=2025-06&details=1" if route == "view" else "workbench/" + path
                    self.assertEqual(new, self.request("GET", alias))
                    self.assertEqual([c.args[1] for c in execute.call_args_list], [action, action])
            deep = self.request("GET", "checkup?deep=1")
            for command, expected in [(["checkup", "--deep"], deep), (["doctor", "--json"], deep["integrity"])]:
                out = io.StringIO()
                with redirect_stdout(out), patch.object(business, "execute", wraps=business.execute) as run:
                    ledger_tool.main([*command, "--ledger", str(self.book)])
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[1], "checkup")
                self.assertEqual(json.loads(out.getvalue()), expected)
        self.assertEqual(self.state(), before)

    def test_cancelled_page_read_closes_the_connection(self):
        handler = Mock()
        handler.close_connection = False
        handler.wfile.write.side_effect = BrokenPipeError()
        ledger_server._send(handler, 200, {"read_only": True})
        self.assertTrue(handler.close_connection)

    def test_both_delete_routes_fail_closed_and_undo_replays(self):
        self.cli("history", "configure", "--mode", "local")
        result = self.request("POST", "record", dict(**self.guard("purchase"), text="咖啡18", background_history=False))
        txid = result["added"][0]["id"]
        delete = {**self.guard("remove"), "confirm": True, "background_history": False}
        before = self.state()
        head = history.git(self.book, "rev-parse", "HEAD").stdout
        for prefix in ("workbench/transactions/", "transactions/"):
            route = prefix + txid
            for body, status in [(None, 400), ({}, 400), (self.guard("no-confirm"), 400),
                                 (dict(delete, confirm=1), 400), (dict(delete, expected_revision=0), 409),
                                 (dict(delete, context_token="wrong"), 409), (dict(delete, operation_id=""), 400)]:
                self.request("DELETE", route, body, status)
            self.request("DELETE", route, delete, 403, "http://localhost:1")
            self.request("DELETE", prefix + "wrong", delete, 400)
            self.assertEqual(before, self.state())
            self.assertEqual(head, history.git(self.book, "rev-parse", "HEAD").stdout)
        removed = self.request("DELETE", "workbench/transactions/" + txid, delete)
        self.assertEqual((removed["operation_id"], removed["revision"]), ("remove", result["revision"] + 1))
        self.assertEqual(removed["deleted"]["id"], txid)
        self.assertTrue(self.request("DELETE", "transactions/" + txid, delete)["replayed"])
        undo = dict(**self.guard("restore"), target_operation_id="remove", background_history=False)
        before = self.state()
        self.assertFalse(self.request("POST", "undo", undo)["saved"])
        self.request("POST", "undo", dict(undo, apply=1), 400)
        undo["apply"] = True
        self.request("POST", "undo", dict(undo, target_operation_id="bad"), 400)
        self.request("POST", "undo", dict(undo, target_operation_id="purchase"), 400)
        self.request("POST", "undo", dict(undo, context_token="bad"), 409)
        self.request("POST", "undo", dict(undo, expected_revision=0), 409)
        self.assertEqual(before, self.state())
        restored = self.request("POST", "undo", undo)
        self.assertEqual((restored["operation_id"], restored["target_operation_id"]), ("restore", "remove"))
        self.assertTrue(self.request("POST", "undo", undo)["replayed"])
        self.request("POST", "undo", {**undo, **self.guard("other")}, 400)
        ledger = repository.load(self.book)
        self.assertEqual(ledger["revision"], removed["revision"] + 1)
        self.assertEqual([row["id"] for row in ledger["transactions"]], [txid])
        self.assertEqual(ledger["changes"][-1]["undo_of"], "remove")

    def test_record_resume_and_patch_share_version_guards(self):
        request = dict(**self.guard("one"), text="午饭18，咖啡忘了多少钱", save_clear=True)
        self.request("POST", "record", {}, 400)
        self.request("POST", "record", dict(request, context_token="bad"), 409)
        self.request("POST", "record", request, 403, "https://example.com")
        first = self.request("POST", "record", request)
        self.assertEqual(first["saved_lines"], [1])
        resume = dict(**self.guard("two"), resume_operation="one", answers=[dict(line=2, amount=6)])
        self.assertEqual(self.request("POST", "record/resume", resume)["batch_totals"]["expense"], 24)
        route = "transactions/" + first["added"][0]["id"]
        patch_request = dict(**self.guard("edit"), amount=12)
        self.request("PATCH", route, dict(patch_request, expected_revision=0), 409)
        self.request("PATCH", route, dict(patch_request, context_token="bad"), 409)
        edited = self.request("PATCH", route, patch_request)
        self.assertEqual(edited["updated"]["amount"], 12)
        self.assertTrue(self.request("PATCH", route, patch_request)["replayed"])
        self.request("POST", "undo", dict(**self.guard("wrong"), target_operation_id="one", apply=True), 400)
        self.assertEqual(self.request("GET", "workbench")["revision"], edited["revision"])

    def test_import_and_rule_permissions(self):
        rule = dict(**self.guard("rule"), phrase="茶", category="餐饮")
        self.request("POST", "rules", rule, 400)
        self.request("POST", "rules", dict(rule, confirm=True))
        self.assertEqual(self.request("GET", "rules")["rules"][0]["phrase"], "茶")
        request = dict(**self.guard("import"), content="occurred_at\tamount\ttype\n2026-11-01\t5\texpense\n")
        self.request("POST", "import", dict(request, filename="/no/file/access"), 400)
        plan = self.request("POST", "import", request)
        self.assertTrue(plan["ready"])
        saved = self.request("POST", "import", dict(request, apply=True, preview_token=plan["preview_token"]))
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["count"], 1)

    def test_read_contract_and_legacy_summary(self):
        calls = []
        def execute_read(action, params, *, ledger, profile):
            self.assertTrue(ledger.read_only)
            self.assertIs(profile, ledger.profile)
            calls.append((action, params))
            return {"action": action, "yoy": {"income_change_pct": None}}
        module = SimpleNamespace(execute_read=execute_read)
        before = self.state()
        query = dict(period="last_month", category="交通", keyword="打车")
        with patch.dict(sys.modules, {"ledger_core.services.round3_reads": module}):
            self.request("GET", "transactions?" + urlencode(query))
            self.request("GET", "accounts")
            result = self.request("GET", "summary?month=2025-11&compare=1&yoy=1")
            self.assertIsNone(result["yoy"]["income_change_pct"])
            self.assertEqual(result["write_token"], self.guard("test")["context_token"])
            self.request("GET", "month-check?month=2025-11")
            self.request("GET", "checkup?deep=1")
            self.request("POST", "group", {"query": "交通"})
            self.request("GET", "accounts", status=403, origin="http://localhost:1")
            self.request("GET", "transactions?sql=anything", status=400)
            self.assertIn("insights", self.request("GET", "summary?month=2025-11&compare=1"))
        self.assertEqual(calls, [("transactions", query), ("accounts", {}),
                                 ("summary", {"month": "2025-11", "compare": "1", "yoy": "1"}),
                                 ("month_check", {"month": "2025-11"}), ("checkup", {"deep": "1"}),
                                 ("group", {"query": "交通"})])
        self.assertEqual(before, self.state())

    def test_live_read_guards_and_filtered_summary_use_one_load_without_writes(self):
        self.record("one", dict(date="2025-11-03", amount=7, type="expense", category="交通", note="打车"))
        before = self.state()
        for field in ("ledger", "ledger_path", "path", "filename"):
            self.assertEqual(self.request("GET", "transactions?" + field + "=other.json", status=400),
                             {"error": "unsupported_fields"})
        query = "?" + urlencode(dict(period="2025-11", category="交通", keyword="打车"))
        token = self.guard("read")["context_token"]
        for route in ("transactions" + query, "summary" + query, "checkup?month=2025-11"):
            with patch.object(repository, "load", wraps=repository.load) as load:
                result = self.request("GET", route)
                self.assertEqual(load.call_count, 1)
            self.assertEqual(result["write_token"], token)
            self.assertTrue(result["read_only"])
            if route.startswith("summary"):
                self.assertEqual((result["count"], result["amount"]), (1, 7))
                self.assertNotIn("insights", result)
                self.assertNotIn("accounts", result)
        self.assertEqual(before, self.state())

    def test_real_accounts_and_yoy(self):
        self.execute("update_account", **self.guard("start"), id="acc_bank", opening=1000)
        self.record("sample",
                    dict(date="2024-11-15", type="income", amount=300, account="acc_bank"),
                    dict(date="2024-11-16", type="expense", amount=100, account="acc_bank"),
                    dict(date="2025-11-15", type="income", amount=330, account="acc_bank"),
                    dict(date="2025-11-16", type="expense", amount=120, account="acc_credit"),
                    dict(date="2025-11-18", type="transfer", amount=20, account="acc_bank", to_account="acc_credit"))
        accounts = self.request("GET", "accounts")
        self.assertEqual(accounts["totals"], dict(assets=1510, liabilities=100, net_assets=1410))
        balances = {a["id"]: a["balance"] for a in accounts["accounts"]}
        self.assertEqual((balances["acc_bank"], balances["acc_credit"]), (1510, -100))
        self.assertIn("acc_credit", accounts["unknown_openings"])
        result = self.request("GET", "summary?month=2025-11&compare=1&yoy=1")
        self.assertEqual(result["totals"], dict(income=330, expense=120, refund=0, net=210, transfer=20))
        self.assertEqual(result["comparison"]["previous_period"]["month"], "2025-10")
        yoy = result["yoy"]
        self.assertEqual(yoy["period"]["month"], "2024-11")
        self.assertEqual((yoy["income"], yoy["expense"], yoy["income_change_pct"], yoy["expense_change_pct"]),
                         (300, 100, 10, 20))
        self.assertIsNone(self.request("GET", "summary?month=2024-11&yoy=1")["yoy"]["expense_change_pct"])
        legacy = self.request("GET", "summary?month=2025-11&compare=1")
        for field in ("previous_totals", "previous_label", "previous_count"):
            self.assertEqual(legacy["comparison"][field], result["comparison"][field])
        with patch("ledger_core.services.round3_reads.local_today", return_value=datetime(2025, 11, 19)):
            partial = self.request("GET", "summary?month=2025-11&compare=1&yoy=1")
            self.assertEqual(partial["comparison"]["period"]["end"], "2025-11-19")
            self.assertEqual(partial["comparison"]["previous_period"]["end"], "2025-10-19")
            self.assertEqual(partial["yoy"]["current_period"]["end"], "2025-11-19")
            self.assertEqual(partial["yoy"]["period"]["end"], "2024-11-19")
        self.record("zero", dict(date="2024-10-01", type="income", amount=2),
                    dict(date="2025-10-10", type="expense", amount=5, note="打车", category="交通"))
        with patch("ledger_core.services.round3_reads.local_today", return_value=datetime(2025, 11, 19)):
            zero = self.request("GET", "summary?month=2025-10&yoy=1")
            self.assertIsNone(zero["yoy"]["expense_change_pct"])
            query = urlencode(dict(period="last_month", category="交通", keyword="打车"))
            self.assertEqual(self.request("GET", "transactions?" + query)["total"], 1)
            self.assertEqual(self.request("GET", "checkup?month=2025-10")["period"]["month"], "2025-10")
            self.assertIn("totals", self.request("GET", "month-check?month=2025-10"))
            self.assertIn("confirmed", self.request("POST", "group", {"month": "2025-10", "query": "打车"}))
