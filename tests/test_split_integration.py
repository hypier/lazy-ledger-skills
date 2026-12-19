"""V5 public entry points on disposable, versioned synthetic books, loopback only."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from threading import Thread
import unittest

from test_round3_api import Fixture
from test_work_funds_writes import incoming, link, outgoing
import ledger_server
from ledger_core.services import business, generative_ui, reports
from ledger_core.storage import repository


class SplitIntegration(Fixture):
    def cli(self, *args, **kwargs):
        return super().cli(*args, "--ledger", str(self.book), **kwargs)

    def setUp(self):
        super().setUp()
        self.cli("account", "add", "--id", "work", "--type", "bank", "--name", "工行工作卡",
                 "--opening", "50000", "--role", "work")
        handler = ledger_server.make_handler(self.book)
        handler.log_message = lambda *args: None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def http(self, method, path, body=None, *, status=200, token=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            headers = {"Content-Type": "application/json"}
            if token:
                headers["X-Ledger-Version"] = token
            connection.request(method, "/api/" + path, None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            payload = json.load(response)
            self.assertEqual(response.status, status, payload)
            return payload
        finally:
            connection.close()

    def snapshot(self):
        return {p: p.read_bytes() for p in self.book.parent.rglob("*") if p.is_file() and p.suffix != ".lock"}

    def preview(self, action, **params):
        before = self.snapshot()
        guard = self.guard("unused")
        guard.pop("operation_id")
        result = self.http("POST", "record/preview", dict(target=action, **guard, **params))
        self.assertEqual((result["saved"], result["revision"], result["write_token"]),
                         (False, guard["expected_revision"], guard["context_token"]))
        self.assertEqual(before, self.snapshot())
        return result

    def test_conversation_one_record_cross_month_and_guards(self):
        text = "5 万里面 3 万是收入，2 万是走账"
        before = self.snapshot()
        draft = json.loads(self.cli("request", stdin=json.dumps(dict(action="preview", text=text))))
        self.assertTrue(draft["needs_confirmation"])
        self.assertEqual(json.loads(self.cli("parse", "--text", text)), draft["rows"][0])
        self.assertNotIn("Traceback", self.cli("parse", "--text", "5万里面3万是收入，1万是走账", code=1))
        row, = draft["rows"]
        self.assertEqual((row["amount"], [s["amount"] for s in row["splits"]]), (50000, [30000, 20000]))
        self.assertNotIn("member_id", row["splits"][0])
        with self.assertRaises(business.RequestError):
            self.execute("record", text=text, operation_id="unsafe")
        self.assertEqual(before, self.snapshot())
        item = incoming(splits=row["splits"])
        preview = self.preview("record", items=[item], original=text)
        self.assertEqual(preview["batch_totals"]["income"], 30000)
        self.assertNotIn("id", preview["rows"][0])
        request = dict(action="record", items=[item], original=text, **self.guard("one"))
        result = json.loads(self.cli("request", stdin=json.dumps(request)))
        saved, = result["added"]
        self.assertEqual(saved["splits"], row["splits"])
        self.assertEqual(result["revision"], preview["revision"] + 1)
        self.assertEqual({a["id"]: a["balance"] for a in result["balances"]}, {"work": 0, "acc_bank": 50000})
        self.assertTrue(json.loads(self.cli("request", stdin=json.dumps(request)))["replayed"])
        stale = dict(items=[item], context_token=preview["write_token"], expected_revision=preview["revision"])
        for path, fields in [("record/preview", stale), ("record", dict(stale, operation_id="stale"))]:
            self.assertEqual(self.http("POST", path, fields, status=409)["error"], "stale_revision")
        for op, amount, date, kind in [("jan", 8000, "2026-01-30T18:33:22", "expense"),
                                         ("feb", 12000, "2026-02-01T00:00:05", "transfer")]:
            payment = dict(account="acc_bank", amount=amount, type=kind, occurred_at=date,
                           custody_settlements=[link(saved["id"], amount, "custody")])
            if kind == "transfer":
                payment["to_account"] = "work"
            self.preview("record", items=[payment])
            receipt = self.http("POST", "record", dict(items=[payment], **self.guard(op)))
            self.assertEqual(receipt["added"][0]["occurred_at"][:19], date)
            self.assertEqual(receipt["batch_totals"]["expense"], 0)
        for date, balance, pending in [("2026-01-28", 50000, 20000), ("2026-01-31", 42000, 12000),
                                       ("2026-02-01", 30000, 0)]:
            view = self.http("GET", "work-funds?as_of=" + date)
            self.assertEqual((view["household_balance"], view["pending"], view["available"]), (balance, pending, 30000))
            self.assertEqual(view["by_income_member"], [dict(member_id=None, amount=30000)])
        self.assertEqual(len(view["custody"][0]["settlements"]), 2)
        self.assertEqual(len(self.execute("transactions")["rows"]), 3)
        self.assertEqual(json.loads(self.cli("work-funds", "--as-of", date)), view)
        self.assertEqual(self.http("GET", "accounts")["totals"], dict(assets=30000, liabilities=0, net_assets=30000))

    def test_unassigned_split_request_cli_and_http(self):
        parts = [dict(id="a", kind="income", amount=10000), dict(id="b", kind="income", amount=20000),
                 incoming()["splits"][1]]
        item = incoming(splits=[dict(parts[0], member_id=" 未分配　"), *parts[1:]])
        self.assertEqual(self.preview("record", items=[item])["rows"][0]["splits"], parts)
        request = json.dumps(dict(action="record", items=[item], **self.guard("one")))
        saved, = json.loads(self.cli("request", stdin=request))["added"]
        self.assertEqual(saved["splits"], parts)
        self.assertTrue(json.loads(self.cli("request", stdin=request))["replayed"])
        identity = saved["id"]
        named = [dict(parts[0], member_id="未分配子女"), *parts[1:]]
        self.http("PATCH", "transactions/" + identity, dict(splits=named, **self.guard("name")))
        self.assertEqual(self.execute("summary", member="未分配子女", basis="income")["amount"], 10000)
        edit = [dict(parts[0], member_id="未分配"), *parts[1:]]
        self.assertEqual(self.preview("update", id=identity, splits=edit)["rows"][0]["splits"], parts)
        guard = self.guard("omit")
        receipt = json.loads(self.cli("update", "--id", identity, "--splits", json.dumps(edit),
                                      "--operation-id", "omit", "--expected-revision", str(guard["expected_revision"]),
                                      "--context-token", guard["context_token"]))
        self.assertEqual(receipt["splits"], parts)
        self.assertEqual(json.loads(self.cli("work-funds"))["by_income_member"], [dict(member_id=None, amount=30000)])
        self.assertEqual(repository.load(self.book)["transactions"][0]["splits"], parts)
        before = self.snapshot()
        for index, member in [(0, None), (0, False), (0, " "), (0, " 本人 "), (2, "未分配")]:
            bad = list(parts)
            bad[index] = dict(bad[index], member_id=member)
            with self.subTest(index=index, member=member):
                for action in ["preview", "update"]:
                    params = self.guard("bad")
                    if action == "preview":
                        params.pop("operation_id")
                        params["target"] = "update"
                    with self.assertRaises(business.RequestError):
                        self.execute(action, id=identity, splits=bad, **params)
        self.assertEqual(before, self.snapshot())

    def test_unassigned_split_legacy_read_and_undo_preserve_storage(self):
        original = self.record("before", incoming())["added"][0]
        parts = [dict(id="a", kind="income", amount=10000), dict(id="b", kind="income", amount=20000),
                 original["splits"][1]]
        # Simulate a book written by V5 before the placeholder was reserved.
        legacy = [dict(parts[0], member_id="未分配"), *parts[1:]]
        ledger = repository.load(self.book)
        ledger["transactions"][0]["splits"] = legacy
        repository.save(self.book, ledger)
        before = self.snapshot()
        view = self.http("GET", "view?month=2026-01")
        funds = view["work_funds"]
        self.assertEqual(funds["by_income_member"], [dict(member_id=None, amount=30000)])
        self.assertEqual((funds["household_balance"], funds["pending"], funds["available"]), (50000, 20000, 30000))
        self.assertEqual(view["by_income_member"], {"未分配": 30000})
        self.assertEqual(view["transactions"]["rows"][0]["splits"], parts)
        for basis in ["income", "work"]:
            summary = self.execute("summary", month="2026-01", member="未分配", basis=basis)
            row, = summary["transactions"]["rows"]
            self.assertEqual((summary["count"], row["id"], row["income_effect"]), (1, original["id"], 30000))
        self.assertEqual(before, self.snapshot())
        self.execute("update", id=original["id"], note="只改备注", **self.guard("note"))
        self.assertEqual(repository.load(self.book)["transactions"][0]["splits"], legacy)
        result = self.http("PATCH", "transactions/" + original["id"], dict(splits=legacy, **self.guard("edit")))
        self.assertEqual(result["updated"]["splits"], parts)
        self.execute("undo", target_operation_id="edit", apply=True, **self.guard("undo"))
        self.assertEqual(repository.load(self.book)["transactions"][0]["splits"], legacy)

    def test_import_edit_one_source_legacy_reimport_and_member_drill(self):
        csv = ("occurred_at,type,amount,account,to_account,source_transaction_id\n"
               "2026-01-28T15:24:17,transfer,50000,work,acc_bank,ICBC-42\n")
        params = dict(content=csv, provider="bank", expected_count=1, expected_total=50000)
        plan = self.execute("import", **self.guard("plan"), **params)
        self.execute("import", **self.guard("import"), **params, preview_token=plan["preview_token"], apply=True)
        before = self.http("GET", "view?month=2026-01")
        original, = before["transactions"]["rows"]
        self.assertNotIn("splits", original)
        self.assertEqual(before["totals"]["income"], 0)
        identity = original["id"]
        parts = [dict(id="self", kind="income", amount=20000, member_id="本人"),
                 dict(id="child", kind="income", amount=10000, member_id="宝宝"), incoming()["splits"][1]]
        draft, = self.preview("update", id=identity, splits=parts)["rows"]
        request = dict(splits=parts, **self.guard("split"))
        receipt = self.http("PATCH", "transactions/" + identity, request)
        for row in (draft, receipt["updated"]):
            for key in ("id", "amount", "account_id", "to_account_id", "occurred_at", "sources"):
                self.assertEqual(row[key], original[key])
            self.assertEqual(row["sources"][0]["ref"], "ICBC-42")
            self.assertEqual(row["splits"], parts)
        again = self.execute("import", **self.guard("again"), **params)
        self.assertEqual((again["changed"], again["dispositions"][0]["state"]), (0, "existing"))
        for member, amount in [("本人", 20000), ("宝宝", 10000)]:
            row, = self.execute("workbench", month="2026-01", basis="work", member=member)["transactions"]["rows"]
            self.assertEqual((row["id"], row["income_effect"]), (identity, amount))
        self.assertEqual(self.execute("workbench", month="2026-01", member="未分配")["transactions"]["total"], 0)

    def test_cents_append_rows_only_report_replay_and_undo(self):
        parts = [dict(id=name, kind="custody", amount=value) for name, value in
                 [("first", 12000), ("next", "0.10"), ("last", "0.25")]]
        row, = self.record("incoming", incoming(amount="12000.35", splits=parts))["added"]
        old = [link(row["id"], 12000, "first"), link(row["id"], 0.1, "next")]
        paid, = self.record("real", outgoing(row["id"], 12000.33, date="2026-02-01", custody_settlements=old))["added"]
        path = "view?month=2026-02&rows_month=2026-02&id=" + paid["id"]

        def read():
            full = self.http("GET", path)
            page = self.http("GET", path, token=full["write_token"])
            self.assertTrue(page["rows_only"])
            self.assertEqual(page["transactions"], full["transactions"])
            return page["transactions"]["rows"][0], full["work_funds"]["household_balance"]
        first, balance = read()
        self.assertEqual((first["custody_settled"], first["custody_remaining"]), (12000.10, .23))
        facts = self.execute("bill", month="2026-02")["facts"]
        self.assertEqual(facts["weekly_expense"][0]["amount"], .23)
        report = reports.build(self.book, start="2026-02-01", end="2026-02-28")
        data = generative_ui.project(report, refs=["expense_transactions", "transactions"])["datasets"]
        self.assertEqual(data["expense_transactions"][0]["amount"], "0.23")
        self.assertEqual(data["transactions"][0]["amount"], "12000.33")
        for invalid in (link(row["id"], .24, "last"), link(row["id"], .01, "next"), link("missing", .1)):
            with self.assertRaises(business.RequestError):
                self.execute("update", **self.guard("invalid"), id=paid["id"], custody_settlements=[invalid])
        delta = [link(row["id"], .23, "last")]
        draft, = self.preview("update", id=paid["id"], custody_settlements=delta)["rows"]
        self.assertEqual(draft["custody_settlements"], old + delta)
        request = dict(custody_settlements=delta, **self.guard("append"))
        result = self.http("PATCH", "transactions/" + paid["id"], request)
        self.assertEqual(result["updated"]["id"], paid["id"])
        self.assertTrue(self.http("PATCH", "transactions/" + paid["id"], request)["replayed"])
        final, after = read()
        self.assertEqual((after, final["custody_remaining"], final["custody_settlements"]), (balance, 0, old + delta))
        self.assertEqual(self.execute("bill", month="2026-02")["facts"]["totals"]["expense"], 0)
        self.execute("undo", **self.guard("undo"), target_operation_id="append", apply=True)
        self.assertEqual(read(), (first, balance))

    def test_cli_updates_keep_the_original_cash_and_retry_identity(self):
        item = incoming()
        parts = item.pop("splits")
        old, = self.record("old-transfer", item)["added"]
        payment, = self.record("old-payment", dict(date="2026-02-02", type="expense",
                                                    account="acc_bank", amount=8000))["added"]
        for identity, key, values in [(old["id"], "splits", parts),
                                      (payment["id"], "custody_settlements", [link(old["id"], 8000)])]:
            guards = self.guard(key)
            args = ("update", "--id", identity, "--" + key.replace("_", "-"), json.dumps(values),
                    "--operation-id", key, "--expected-revision", str(guards["expected_revision"]),
                    "--context-token", guards["context_token"])
            receipt = json.loads(self.cli(*args))
            self.assertEqual(receipt[key], values)
            state = self.snapshot()
            self.assertEqual(json.loads(self.cli(*args)), receipt)
            self.assertEqual(self.snapshot(), state)
        result = self.execute("work_funds")
        self.assertEqual((result["household_balance"], result["pending"], result["available"]), (42000, 12000, 30000))

    def test_human_receipt_does_not_describe_a_split_as_an_ordinary_transfer(self):
        context = json.loads(self.cli("context", "--task", "record"))
        self.assertEqual(next(a for a in context["accounts"] if a["id"] == "work")["role"], "work")

        def record(operation, item):
            guard = self.guard(operation)
            return self.cli("record", "--items", json.dumps([item]), "--original", "合成原文",
                            "--operation-id", operation, "--expected-revision", str(guard["expected_revision"]),
                            "--context-token", guard["context_token"])
        receipt = record("receipt", incoming())
        self.assertIn("工作所得（未分配） ¥30,000.00", receipt)
        self.assertIn("代管待转 ¥20,000.00", receipt)
        self.assertNotIn("不计入收支", receipt)
        identity = self.execute("transactions")["rows"][0]["id"]
        paid = record("out", outgoing(identity, 8000))
        self.assertIn("核销代管 ¥8,000.00", paid)
        self.assertIn("计入支出 ¥0.00", paid)

    def test_cli_role_preview_and_invalid_changes(self):
        self.preview("update_account", id="acc_bank", role="work")
        guard = self.guard("flags")
        item = incoming()
        receipt = json.loads(self.cli("record", "--items", json.dumps([item]), "--original", "一笔拆分",
                                      "--operation-id", "flags", "--expected-revision", str(guard["expected_revision"]),
                                      "--context-token", guard["context_token"], "--json"))
        self.assertEqual(receipt["after"]["income"], 30000)
        saved, = receipt["added"]
        report = reports.build(self.book, start="2026-01-01", end="2026-01-31")
        data = generative_ui.project(report, refs=["income_transactions"])["datasets"]
        self.assertEqual(data["income_transactions"][0]["amount"], "30000.00")
        before = self.snapshot()
        for target, fields in [("update_account", dict(id="work", role=None)),
                               ("update_account", dict(id="work", role="household")),
                               ("update", dict(id=saved["id"], splits=None)),
                               ("update", dict(id=saved["id"], custody_settlements=None)),
                               ("record", dict(items=[incoming(splits=None)])),
                               ("record", dict(items=[outgoing(saved["id"], 20001)])),
                               ("record", dict(items=[outgoing(saved["id"], 50, advance="open")])),
                               ("record", dict(items=[outgoing(saved["id"], 1, account="acc_cash")])),
                               ("record", dict(items=[outgoing(saved["id"], 1, date="2026-01-28T11:59:59")]))]:
            guards = self.guard("invalid")
            with self.assertRaises(business.RequestError):
                self.execute(target, **guards, **fields)
            guards.pop("operation_id")
            with self.assertRaises(business.RequestError):
                self.execute("preview", target=target, **guards, **fields)
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
