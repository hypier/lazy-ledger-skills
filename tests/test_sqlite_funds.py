"""Synthetic Stage 0 fixtures, in integer cents. No installed runtime is loaded."""
import copy
import itertools
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from ledger_core import funds, query


def book():
    accounts = [dict(id=k, name=k, role=role, type="cash", opening_cents=0, opening_confirmed=1)
                for k, role in (("H", "household"), ("K", "household"), ("W", "work"), ("Z", "work"))]
    settings = {"members": {"M1": {}, "M2": {}},
                "categories": [{"name": "meal", "parent": "food"}, {"name": "food", "parent": "all"}]}
    meta = dict(singleton=1, book_id="demo", schema_version=1, currency="CNY", tz="Asia/Shanghai",
                settings=json.dumps(settings))
    return dict(accounts=accounts, transactions=[], allocations=[], source_refs=[], meta=[meta],
                budgets=[], balance_observations=[])


def part(kind, cents, member=None, parent=None, label=None, **extra):
    key, ref = parent if parent else (None, None)
    return dict(kind=kind, part=label or kind, cents=cents, member_id=member,
                parent_tx=key, parent_part=ref, **extra)


def add(data, key, kind, day, *parts, x=1, account="H", work="S", **extra):
    tx = dict(id=key, kind=kind, account_id=account, day="2032-" + day, precision=-2, source="demo",
              work_source=work, cents=sum(p["cents"] for p in parts), excluded_from_totals=x, **extra)
    data["transactions"].append(tx)
    data["allocations"].extend(dict(p, tx_id=key) for p in parts)
    return tx


def chain():
    data = book()
    add(data, "C", "income", "11-01", part("custody", 50000))
    add(data, "P", "expense", "11-03", part("pay", 20000, parent=("C", "custody")))
    add(data, "F", "refund", "12-02", part("pay_refund", 10000, parent=("P", "pay")), original_id="P")
    add(data, "R", "expense", "12-03", part("return", 40000, parent=("C", "custody")))
    return data


def mixed():
    data = book()
    add(data, "C", "income", "11-01", part("custody", 500))
    add(data, "P", "expense", "11-02", part("pay", 400, parent=("C", "custody")),
        part("expense", 120, "M2"), x=0, category="meal")
    add(data, "R", "expense", "11-04", part("return", 100, parent=("C", "custody")))
    add(data, "F", "refund", "12-01", part("pay_refund", 120, parent=("P", "pay")),
        part("refund", 50, "M2", ("P", "expense")), x=0, original_id="P")
    add(data, "G", "refund", "12-02", part("pay_refund", 80, parent=("P", "pay")), original_id="P")
    add(data, "T", "expense", "12-03", part("return", 200, parent=("C", "custody")))
    return data


def remove(data, key):
    data["transactions"] = [t for t in data["transactions"] if t["id"] != key]
    data["allocations"] = [p for p in data["allocations"] if p["tx_id"] != key]


class Validation(unittest.TestCase):
    def rejects(self, data, code=None):
        with self.assertRaises(ValueError) as caught:
            funds.validate(data)
        actual, details = caught.exception.args
        if code:
            self.assertEqual(actual, code)
        self.assertFalse(details.keys() - {"tx_id", "part"})

    def test_matrix_rejects_every_unlisted_set(self):
        expected = {
            ("income", 0): ["income", "income neutral"],
            ("income", 1): ["earned", "custody", "custody earned", "neutral", "earned neutral"],
            ("expense", 0): ["expense", "expense pay", "expense neutral"],
            ("expense", 1): ["pay", "neutral pay", "deduct", "deduct pay", "return", "neutral"],
            ("transfer", 1): ["earned", "custody", "custody earned", "return", "neutral"],
            ("refund", 0): ["refund", "pay_refund refund"],
            ("refund", 1): ["pay_refund", "earned", "neutral"],
        }
        kinds = sorted("income earned deduct expense refund custody pay return pay_refund neutral".split())
        data = book()
        tx = add(data, "X", "expense", "11-01", work=None)
        for kind, x in itertools.product(("income", "expense", "transfer", "refund"), (0, 1)):
            tx.update(kind=kind, excluded_from_totals=x)
            for n in range(len(kinds) + 1):
                for combo in itertools.combinations(kinds, n):
                    if " ".join(combo) in expected.get((kind, x), []):
                        continue
                    tx["cents"] = max(n, 1)
                    data["allocations"] = [dict(part(k, 1, "M1" if k == "deduct" else None), tx_id="X")
                                           for k in combo]
                    self.rejects(data, "invalid_allocation")

    def test_allowed_standalone_and_partial_neutral(self):
        data = book()
        for kind in ("income", "expense", "refund"):
            add(data, kind, kind, "11-01", part("neutral", 80), work=None)
            add(data, kind + "0", kind, "11-02", part(kind, 100), x=0, work=None)
        add(data, "loss", "expense", "11-02", part("expense", 14, recognized_on="2032-12-01"),
            part("neutral", 86), work=None, x=0)
        add(data, "from", "income", "11-03", part("earned", 300))
        add(data, "cash", "income", "11-03", part("earned", 25), part("custody", 75))
        add(data, "to", "expense", "11-04", part("pay", 50, parent=("cash", "custody")), part("neutral", 20))
        result = funds.effects(data)["stats"]
        self.assertEqual((result["income"], result["expense"], result["refund"], result["net"]),
                         (425, 114, 100, 411))
        self.assertEqual(result["budgets"], {"2032-11": {"": 100}, "2032-12": {"": 14}})
        self.assertEqual(result["members"]["unassigned"]["income"], 325)
        self.assertEqual(result["members"]["untagged"]["expense"], 114)

    def test_work_transfer_split_and_return_route(self):
        for earned in (0, 400, 900):
            data = book()
            parts = []
            if earned:
                parts.append(part("earned", earned, "M1"))
            if earned < 900:
                parts.append(part("custody", 900 - earned))
            add(data, "A", "transfer", "11-01", *parts, account="W", to_account_id="H")
            result = funds.effects(data)
            self.assertEqual(result["balances"], {"W": -900, "H": 900})
            s = result["stats"]
            self.assertEqual((s["income"], s["owned"], s["custody_open"]), (earned, earned, 900 - earned))
            if earned == 400:
                add(data, "P", "expense", "11-30", part("pay", 200, parent=("A", "custody")))
                r = add(data, "R", "transfer", "12-01", part("return", 300, parent=("A", "custody")),
                        to_account_id="W")
                self.assertEqual(funds.effects(data)["stats"]["owned"], 400)
                for changes in (dict(to_account_id="Z"), dict(account_id="K"), dict(work_source="T"),
                                dict(kind="expense", to_account_id=None)):
                    with self.subTest(changes=changes):
                        before = r.copy()
                        r.update(changes)
                        self.rejects(data, "route_mismatch")
                        r.update(before)
                data["accounts"][2]["role"] = "household"
                self.rejects(data, "route_mismatch")

    def test_deduct_and_reversal_keep_member_and_source(self):
        data = book()
        add(data, "C", "income", "11-01", part("custody", 50))
        add(data, "D", "expense", "11-02", part("deduct", 80, "M2"), part("pay", 50, parent=("C", "custody")))
        add(data, "F", "refund", "12-01", part("earned", 40, "M2", ("D", "deduct")), original_id="D")
        stats = funds.effects(data)["stats"]
        self.assertEqual((stats["income"], stats["members"]["M2"]["net"], stats["refund"]), (-40, -40, 0))
        for index in (1, 2):
            bad = copy.deepcopy(data)
            bad["transactions"][index]["work_source"] = None
            self.rejects(bad, "route_mismatch")
        for index, member in ((1, None), (3, "M1")):
            bad = copy.deepcopy(data)
            bad["allocations"][index]["member_id"] = member
            self.rejects(bad, "invalid_allocation")
        add(data, "G", "refund", "12-02", part("earned", 41, "M2", ("D", "deduct")), original_id="D")
        self.rejects(data, "refund_exceeded")

    def test_order_independent_historical_capacity_and_undo(self):
        data = chain()
        data["transactions"].reverse()
        data["allocations"].reverse()
        self.assertEqual(funds.effects(data)["balances"], {"H": 0})
        data["transactions"][0]["day"] = "2032-12-01"
        self.rejects(data, "settlement_exceeded")
        data = chain()
        remove(data, "F")
        self.rejects(data, "settlement_exceeded")
        remove(data, "R")
        self.assertEqual(funds.effects(data)["stats"]["custody_open"], 30000)
        data = mixed()
        remove(data, "G")
        self.rejects(data, "settlement_exceeded")
        remove(data, "T")
        self.assertEqual(funds.effects(data)["stats"]["custody_open"], 120)

    def test_individual_refund_and_outgoing_caps(self):
        for kind, cents, member, ref in (("pay_refund", 201, None, "pay"), ("refund", 71, "M2", "expense")):
            data = mixed()
            add(data, "X", "refund", "12-04", part(kind, cents, member, ("P", ref)),
                original_id="P", x=int(member is None))
            self.rejects(data, "refund_exceeded")
        data = mixed()
        data["transactions"][1]["cents"] -= 1
        self.rejects(data, "invalid_allocation")
        data = mixed()
        data["allocations"][1]["cents"] -= 1
        data["allocations"].append(dict(part("pay", 1, parent=("C", "custody"), label="p2"), tx_id="P"))
        self.rejects(data, "invalid_allocation")

    def test_reject_wrong_route_reference_member_and_cycles(self):
        for table, i, changes, code in (
            ("transactions", 0, dict(account_id="W"), "route_mismatch"),
            ("transactions", 1, dict(work_source="other"), "route_mismatch"),
            ("transactions", 2, dict(kind="transfer", to_account_id="W"), "route_mismatch"),
            ("transactions", 3, dict(account_id="K"), "route_mismatch"),
            ("transactions", 3, dict(original_id="C"), "invalid_reference"),
            ("transactions", 3, dict(original_id=None), "invalid_reference"),
            ("transactions", 3, dict(day="2032-10-01"), "invalid_order"),
            ("allocations", 0, dict(parent_tx="P", parent_part="pay"), "invalid_allocation"),
            ("allocations", 0, dict(member_id="M1"), "invalid_allocation"),
            ("allocations", 1, dict(parent_tx="F", parent_part="pay_refund"), "invalid_reference"),
            ("allocations", 4, dict(parent_part="expense"), "pay_not_found"),
            ("allocations", 4, dict(parent_tx=None, parent_part=None), "pay_not_found"),
            ("allocations", 5, dict(parent_part="pay"), "invalid_reference"),
            ("allocations", 5, dict(member_id="M1"), "invalid_allocation"),
            ("allocations", 5, dict(recognized_on="2032-12-10"), "invalid_allocation"),
        ):
            with self.subTest(changes=changes):
                data = mixed()
                data[table][i].update(changes)
                self.rejects(data, code)

    def test_only_one_same_day_order_can_reuse_the_refund(self):
        data = chain()
        for tx in data["transactions"]:
            tx["day"] = "2032-11-01"
        for sequence in itertools.permutations(range(1, 5)):
            with self.subTest(sequence=sequence):
                for tx, position in zip(data["transactions"], sequence):
                    tx["day_order"] = position
                if sequence == (1, 2, 3, 4):
                    self.assertIsNone(funds.validate(data))
                else:
                    self.rejects(data)

    def test_same_day_mixed_precision_and_confirmed_order(self):
        data = chain()
        c, p, f, r = data["transactions"]
        p["day"] = c["day"]
        self.rejects(data, "invalid_order")
        c.update(precision=-1, at_us=0)
        p.update(precision=0, at_us=59_000_000)
        self.rejects(data, "invalid_order")
        p.update(at_us=60_000_000)
        self.assertIsNone(funds.validate(data))
        c.update(day_order=2)
        p.update(day_order=1)
        self.rejects(data, "invalid_order")
        c.update(day_order=1)
        self.rejects(data, "invalid_order")
        p.update(day_order=2)
        f.update(day=r["day"], day_order=1)
        self.rejects(data, "invalid_order")
        r.update(day_order=1)
        self.rejects(data, "invalid_order")
        r.update(day_order=2)
        self.assertIsNone(funds.validate(data))
        f.update(day_order=3)
        self.rejects(data, "settlement_exceeded")
        f.update(precision=6, at_us=125000, day_order=1)
        r.update(precision=3, at_us=125000, day_order=None)
        self.rejects(data, "invalid_order")

    def test_personal_refund_of_mixed_payment_cannot_precede_custody_receipt(self):
        data = book()
        add(data, "C", "income", "11-01", part("custody", 50), at_us=3_000_000, day_order=1)
        data["transactions"][0]["precision"] = 0
        add(data, "P", "expense", "11-01", part("pay", 50, parent=("C", "custody")),
            part("expense", 20), x=0, day_order=2)
        f = add(data, "F", "refund", "11-01", part("refund", 20, parent=("P", "expense")),
                x=0, work=None, original_id="P", at_us=2_000_000, day_order=3)
        f["precision"] = 0
        self.rejects(data, "invalid_order")
        f["at_us"] = 4_000_000
        self.assertIsNone(funds.validate(data))

    def test_no_synthetic_or_missing_parts(self):
        for invalid in (None, True, 1.0, "1", 0, -1, 2**63):
            data = chain()
            data["transactions"][0]["cents"] = invalid
            self.rejects(data, "invalid_amount")
        data = chain()
        data["allocations"] = []
        self.rejects(data, "invalid_allocation")
        data = book()
        add(data, "A", "transfer", "11-01", part("neutral", 1), account="W", to_account_id="H", work=None)
        self.rejects(data, "route_mismatch")


class Queries(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "demo.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript((SCRIPTS / "ledger_core" / "schema.sql").read_text())
        self.ro = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        self.addCleanup(self.ro.close)
        self.ro.row_factory = sqlite3.Row
        self.ro.execute("PRAGMA query_only=ON")

    def revision(self, n):
        self.db.execute("""INSERT INTO operations(revision,op_id,request_hash,action,committed_us,changes,receipt)
                           VALUES(?,?,'hash','record',0,'[]','{}')""", (n, "op" + str(n)))

    def load(self, data):
        self.revision(1)
        self.revision(2)
        for table, rows in data.items():
            for row in rows:
                names, params = ",".join(row), ",".join("?" for _ in row)
                self.db.execute(f"INSERT INTO {table}({names}) VALUES({params})", tuple(row.values()))
        self.db.commit()

    def view(self, view, **f):
        output = query.query(self.ro, {"view": view, **f})
        self.assertEqual(output["revision"], 2)
        self.assertFalse(self.ro.in_transaction)
        return output["data"]

    def test_category_breakdown_partitions_flows_without_changing_budget_rollups(self):
        data = book()
        add(data, "L", "expense", "11-01", part("expense", 110, "M1", label="1"),
            part("expense", 90, "M1", label="2"), work=None, x=0, category="meal")
        add(data, "P", "expense", "11-02", part("expense", 51), work=None, x=0, category="food")
        add(data, "U", "expense", "11-03", part("expense", 23), work=None, x=0)
        add(data, "I", "transfer", "11-03", part("earned", 200, "M1"), part("custody", 400),
            account="W", to_account_id="H", category="salary")
        add(data, "D", "expense", "11-04", part("deduct", 60, "M1"), category="salary")
        self.load(data)
        s = self.view("summary")
        self.assertEqual(s["categories"]["expense"], {"meal": 200, "food": 51, "未分类": 23})
        self.assertEqual(s["categories"]["income"], {"salary": 140})
        self.assertEqual(s["category_counts"]["expense"]["meal"], 1)
        self.assertEqual(s["category_counts"]["income"]["salary"], 2)
        self.assertEqual(s["budgets"]["2032-11"]["food"], 251)
        for kind in ("income", "expense"):
            for category, cents in s["categories"][kind].items():
                rows = self.view("transactions", basis=kind, exact_category=category)["rows"]
                self.assertEqual(sum(r["report_cents"] for r in rows), cents)
                self.assertEqual(len(rows), s["category_counts"][kind][category])
        self.assertEqual(self.view("transactions", basis="expense", category="food")["total"], 2)

    def test_account_set_filters_before_paging_and_counts_each_transfer_once(self):
        data = book()
        add(data, "A", "transfer", "11-01", part("earned", 400), part("custody", 100),
            account="W", to_account_id="H")
        add(data, "B", "transfer", "11-02", part("neutral", 50), work=None, to_account_id="K")
        add(data, "C", "transfer", "11-03", part("earned", 200), part("custody", 20),
            account="W", to_account_id="K")
        add(data, "D", "expense", "11-04", part("expense", 30), account="K", work=None, x=0)
        add(data, "E", "income", "11-05", part("income", 900), account=None, work=None, x=0)
        self.load(data)
        group = ["H", "K"]
        page = self.view("transactions", account_ids=json.dumps(group), limit=1)
        self.assertEqual((page["total"], page["rows"][0]["id"]), (4, "D"))
        self.assertEqual(self.view("summary", account_ids=group)["totals"]["net"], 570)
        rows = self.view("transactions", account_ids=["H"], basis="income")["rows"]
        self.assertEqual([r["report_cents"] for r in rows], [400])
        self.assertEqual(self.view("work_funds", account_ids=["W", "H"]), self.view("work_funds", account_id="H"))
        self.assertEqual(self.view("summary", account_ids=[])["count"], 0)
        for bad in ({"account_ids": "H"}, {"account_ids": [None]}, {"account_ids": group, "account_id": "H"}):
            with self.assertRaisesRegex(ValueError, "invalid_request"):
                self.view("summary", **bad)

    def test_report_drilldown_matches_recognition_and_member_on_the_same_part(self):
        data = book()
        add(data, "A", "expense", "11-01", part("expense", 70, "M1", label="one"),
            part("expense", 20, "M2", label="two", recognized_on="2032-12-02"),
            part("expense", 10, "M2", label="three", recognized_on="2032-12-03"), work=None, x=0)
        add(data, "B", "expense", "12-04", part("expense", 250, "M1"), work=None, x=0)
        self.load(data)
        dates = dict(start="2032-12-01", end="2033-01-01")
        self.assertEqual(self.view("transactions", **dates)["total"], 1)
        page = self.view("transactions", basis="expense", limit=1, offset=1, **dates)
        self.assertEqual(page["total"], 2)
        row, = page["rows"]
        self.assertEqual((row["id"], row["cents"], row["report_cents"]), ("A", 100, 30))
        self.assertEqual(row["report_days"], ["2032-12-02", "2032-12-03"])
        self.assertEqual(len(row["allocations"]), 3)
        self.assertEqual(self.view("transactions", basis="net", member_id="M1", **dates)["total"], 1)
        daily = self.view("transactions", basis="net", start="2032-12-02", end="2032-12-03")
        self.assertEqual(daily["rows"][0]["report_cents"], -20)
        self.assertEqual(self.view("transactions", basis="expense", end="2032-12-01",
                                   member_id="M2")["total"], 0)
        for bad in ({"basis": "bad"}, {"exact_category": "meal"}, {"basis": "expense",
                    "exact_category": "meal", "category": "food"}):
            with self.assertRaisesRegex(ValueError, "invalid_request"):
                self.view("transactions", **bad)
        with self.assertRaisesRegex(ValueError, "invalid_request"):
            self.view("accounts", basis="expense")

    def test_split_cash_members_refs_and_budget_golden(self):
        data = book()
        data["accounts"][0]["owner_id"] = "M2"
        add(data, "X", "expense", "11-01", part("expense", 115, "M1", label="1"),
            part("expense", 85, "M1", label="2"), part("expense", 117, "M2", label="3"),
            category="meal", x=0, work=None)
        add(data, "Y", "transfer", "11-02", part("neutral", 100), work=None, to_account_id="K")
        data["source_refs"] = [dict(tx_id="X", namespace=n, ref="001") for n in ("bank", "app")]
        data["budgets"] = [dict(month="", category="", cents=500),
                           dict(month="", category="food", cents=200),
                           dict(month="2032-11", category="food", cents=300)]
        before = copy.deepcopy(data)
        self.assertEqual(funds.effects(data), {
            "balances": {"H": -417, "K": 100}, "allocations": {"expense": 317, "neutral": 100},
            "stats": dict(income=0, expense=317, refund=0, net=-317, custody_open=0, owned=-317,
                          members={"M1": dict(income=0, expense=200, refund=0, net=-200),
                                   "M2": dict(income=0, expense=117, refund=0, net=-117)},
                          budgets={"2032-11": {"": 317, "meal": 317, "food": 317, "all": 317}}),
        })
        self.assertEqual(data, before)
        self.load(data)
        summary = self.view("summary", limit=1)
        self.assertEqual(summary["counts"], {"income": 0, "expense": 1, "refund": 0})
        self.assertEqual(summary["totals"], {"income": 0, "expense": 317, "refund": 0, "net": -317})
        members = self.view("members", limit=1)
        self.assertEqual((members["count"], members["total"], members["totals"]["expense"]), (1, 2, 317))
        self.assertEqual(members["rows"][0]["counts"]["expense"], 1)
        page = self.view("transactions", offset="1", limit="1")
        row, = page["rows"]
        self.assertEqual((page["total"], row["id"], len(row["allocations"]), len(row["refs"])), (2, "X", 3, 2))
        self.assertEqual(self.view("transactions", member_id="M1")["rows"][0]["cents"], 317)
        self.assertEqual(self.view("summary", member_id="M1", category="food")["totals"]["expense"], 200)
        self.assertEqual(self.view("transactions", account_id="K")["total"], 1)
        self.assertEqual(self.view("accounts", member_id="M2")["totals"]["net_assets"], -417)
        self.assertEqual(self.view("budget", start="2032-11-01", end="2033-01-01")["rows"], [
            dict(month="2032-11", category="", limit=500, spent=317, remaining=183),
            dict(month="2032-11", category="food", limit=300, spent=317, remaining=-17),
            dict(month="2032-12", category="", limit=500, spent=0, remaining=500),
            dict(month="2032-12", category="food", limit=200, spent=0, remaining=200),
        ])

    def test_direct_cash_and_recovered_capacity_at_each_cutoff(self):
        self.load(chain())
        for end, balance, pending, settled in (("2032-11-01", 0, 0, 0), ("2032-11-02", 50000, 50000, 0),
                                               ("2032-12-01", 30000, 30000, 20000),
                                               ("2032-12-03", 40000, 40000, 10000),
                                               ("2032-12-04", 0, 0, 50000)):
            with self.subTest(end=end):
                work = self.view("work_funds", end=end)
                self.assertEqual((work["household_balance"], work["owned"], work["income"]), (balance, 0, 0))
                self.assertEqual((work["totals"]["custody_open"], work["totals"]["settled"]), (pending, settled))
                self.assertEqual(self.view("accounts", end=end)["totals"]["owned"], 0)
        self.assertEqual(self.view("summary")["count"], 0)

    def test_mixed_partial_refunds_leave_prior_month_unchanged(self):
        data = mixed()
        data["budgets"] = [dict(month="", category="food", cents=200)]
        self.load(data)
        for end, expense, refund, owned, pending in (("2032-12-01", 120, 0, -120, 0),
                                                      ("2032-12-02", 120, 50, -70, 120),
                                                      ("2032-12-03", 120, 50, -70, 200),
                                                      ("2032-12-04", 120, 50, -70, 0)):
            work = self.view("work_funds", end=end)
            s = self.view("summary", end=end)
            self.assertEqual((s["totals"]["expense"], s["totals"]["refund"], s["members"]["M2"]["net"]),
                             (expense, refund, owned))
            self.assertEqual((work["owned"], work["totals"]["custody_open"]), (owned, pending))
        self.assertEqual(self.view("summary", start="2032-12-01")["totals"],
                         dict(income=0, expense=0, refund=50, net=50))
        self.assertEqual(self.view("budget", start="2032-11-01", end="2033-01-01")["rows"][0]["spent"], 120)
        self.assertEqual(self.view("work_funds", start="2032-12-01")["totals"], {
            "custody": 500, "pay": 400, "return": 300, "pay_refund": 200, "settled": 500, "custody_open": 0,
            "custody_count": 1, "settled_count": 3, "open_count": 0, "part_count": 1, "link_count": 5,
            "pay_count": 1, "return_count": 2, "pay_refund_count": 2,
        })

    def test_combined_payment_distinct_counts_and_earnings(self):
        data = book()
        add(data, "C", "transfer", "11-01", part("earned", 400), part("custody", 500),
            account="W", to_account_id="H")
        add(data, "D", "transfer", "11-02", part("custody", 70, label="first"),
            part("custody", 30, label="last"), account="W", to_account_id="H")
        add(data, "P", "expense", "11-03", part("pay", 40, parent=("C", "custody"), label="p1"),
            part("pay", 70, parent=("D", "first"), label="p2"))
        add(data, "F", "refund", "12-01", part("pay_refund", 40, parent=("P", "p1"), label="r1"),
            part("pay_refund", 70, parent=("P", "p2"), label="r2"), original_id="P")
        add(data, "X", "expense", "12-02", part("expense", 30), x=0, work=None)
        self.load(data)
        work = self.view("work_funds", end="2032-12-01", limit=1)
        t = work["totals"]
        self.assertEqual((work["income"], work["owned"], work["by_income_member"]), (400, 400, {"unassigned": 400}))
        self.assertEqual(self.view("work_funds", account_id="W")["income"], 0)
        self.assertEqual(self.view("work_funds", account_id="H")["income"], 400)
        self.assertEqual((work["total"], len(work["rows"]), t["custody_count"], t["pay_count"],
                          t["settled_count"], t["open_count"], t["link_count"]), (3, 1, 2, 1, 1, 2, 2))
        after = self.view("work_funds", start="2032-12-01")
        self.assertEqual((after["income"], after["totals"]["settled_count"], after["totals"]["custody_open"],
                          after["totals"]["pay_refund_count"], after["owned"]), (0, 0, 600, 1, 370))
        members = self.view("summary")["members"]
        self.assertEqual((members["unassigned"]["net"], members["untagged"]["net"]), (400, -30))
        self.assertEqual(self.view("transactions", member_id="unassigned")["total"], 1)
        self.assertEqual(self.view("transactions", member_id="untagged")["total"], 1)

    def test_source_and_receiver_totals_before_pagination(self):
        data = chain()
        add(data, "C2", "income", "11-01", part("custody", 100), work="B")
        add(data, "C3", "income", "11-02", part("custody", 25), account="K")
        self.load(data)
        work = self.view("work_funds", end="2032-12-01", limit=1)
        self.assertEqual(len(work["rows"]), 1)
        self.assertEqual({(r["work_source"], r["account_id"]): r["totals"]["custody_open"]
                          for r in work["by_source"]}, {("B", "H"): 100, ("S", "H"): 30000, ("S", "K"): 25})
        household = self.view("accounts", account_id="H", end="2032-12-01")
        self.assertEqual(household["totals"]["custody_open"], 30100)
        self.assertEqual(self.view("work_funds", account_id="K")["totals"]["custody_open"], 25)

    def test_recognition_day_and_cash_day_are_independent(self):
        data = book()
        add(data, "X", "expense", "11-09", part("expense", 30, recognized_on="2032-12-09"),
            part("neutral", 70), x=0, work=None)
        self.load(data)
        self.assertEqual(self.view("summary", end="2032-12-09")["count"], 0)
        self.assertEqual(self.view("accounts", end="2032-12-01")["totals"]["net_assets"], -100)
        self.assertEqual(self.view("summary", start="2032-12-09")["totals"]["expense"], 30)
        self.assertEqual(self.view("transactions", start="2032-12-09")["total"], 0)
        selected = self.view("summary", account_id="H", member_id="untagged",
                             start="2032-12-01", end="2032-12-10")
        self.assertEqual(selected["budgets"], {"2032-12": {"": 30}})

    def test_signed_debt_archived_balance_and_unknowns(self):
        data = book()
        data["accounts"][0].update(opening_cents=800, opening_confirmed=0)
        data["accounts"][1].update(opening_cents=-700, type="credit_card", archived=1)
        data["accounts"][2].update(opening_cents=10000)
        add(data, "Y", "transfer", "11-02", part("neutral", 100), work=None, to_account_id="K")
        add(data, "Z", "income", "11-05", part("income", 70), account=None, work=None, x=0)
        self.load(data)
        data = self.view("accounts", start="2032-11-03")
        self.assertEqual(data["totals"], dict(assets=700, liabilities=600, net_assets=100, custody_open=0, owned=100))
        self.assertEqual((data["unconfirmed_count"], data["unknown_count"]), (1, 1))
        self.assertEqual(data["rows"][0]["period_outflow"], 0)
        self.assertEqual(data["rows"][1]["inflow"], 100)
        self.assertEqual(self.view("summary")["totals"]["income"], 70)

    def test_reconcile_exact_scope_frozen_members_and_same_day_undo(self):
        data = book()
        data["accounts"][0].update(opening_cents=12000, recon_group="new")
        data["accounts"][1].update(opening_cents=300, recon_group="another")
        add(data, "X", "expense", "11-01", part("expense", 100), x=0, work=None)
        add(data, "Y", "income", "11-03", part("income", 800), x=0, work=None)

        def observation(ids, day, revision, seq, cents):
            scope = ["account" if len(ids) == 1 else "group", ids]
            return dict(scope_key=json.dumps(scope, separators=(",", ":")), observed_on="2032-" + day,
                        cents=cents, revision=revision, seq=seq)

        data["balance_observations"] = [
            observation(["H", "K"], "11-01", 1, 0, 12100),
            observation(["H", "K"], "11-01", 1, 1, 12300),
            observation(["H", "K"], "11-01", 2, 0, 12500),
            observation(["H"], "11-02", 1, 0, 11901),
            observation(["H"], "12-01", 2, 1, 12600),
        ]
        self.load(data)
        single, group = self.view("reconcile", account_id="H", end="2032-12-01")["rows"]
        self.assertEqual(single["latest"]["cents"], 11901)
        self.assertEqual((group["latest"]["balance"], group["latest"]["difference"]), (12200, 300))
        self.assertEqual([o["cents"] for o in group["history"]], [12100, 12300, 12500])
        account, = self.view("accounts", account_id="H", end="2032-12-01")["rows"]
        self.assertEqual((account["balance"], account["confirmed"]["balance"], account["confirmed"]["difference"]),
                         (12700, 11900, 1))
        self.assertEqual(self.view("accounts", account_id="H")["rows"][0]["confirmed"]["cents"], 12600)
        self.db.execute("DELETE FROM balance_observations WHERE revision=2 AND seq=0")
        self.db.commit()
        row, = self.view("reconcile", account_id="K", start="2032-11-02")["rows"]
        self.assertEqual((row["history"], row["latest"]["cents"], row["latest"]["difference"]), ([], 12300, 100))
        self.assertEqual(self.view("accounts", account_id="H")["rows"][0]["balance"], 12700)

    def test_query_preserves_existing_read_transaction(self):
        self.load(chain())
        self.ro.execute("BEGIN")
        result = query.query(self.ro, {"view": "transactions"})
        self.assertTrue(self.ro.in_transaction)
        self.assertEqual((result["revision"], result["data"]["rows"][-1]["cents"]), (2, 50000))
        self.ro.rollback()

    def test_sql_whitelist_and_dedicated_connection(self):
        self.load(chain())
        with self.assertRaisesRegex(ValueError, "read_only"):
            query.read_sql(self.db, "SELECT 1")
        self.ro.execute("PRAGMA query_only=OFF")
        with self.assertRaisesRegex(ValueError, "read_only"):
            query.read_sql(self.ro, "SELECT 1")
        self.ro.execute("PRAGMA query_only=ON")
        sql = "SELECT kind, sum(cents) AS gross FROM transactions WHERE day<? GROUP BY kind ORDER BY kind"
        self.assertEqual(query.read_sql(self.ro, sql, ("2032-12-01",)), [
            dict(kind="expense", gross=20000), dict(kind="income", gross=50000)])
        self.assertEqual(query.read_sql(self.ro, "WITH a AS (SELECT cents FROM transactions) SELECT count(*) n FROM a"),
                         [{"n": 4}])
        self.ro.execute("SELECT random()").fetchone()  # Prepared before installing the authorizer.
        for unsafe in ("PRAGMA query_only=0", "ATTACH DATABASE ':memory:' AS other", "BEGIN", "VACUUM",
                       "DELETE FROM transactions", "SELECT 1; SELECT 2", "SELECT random()",
                       "WITH x AS (SELECT 1) DELETE FROM accounts", "SELECT load_extension('disabled')",
                       "SELECT * FROM sqlite_schema", "SELECT * FROM pragma_database_list"):
            with self.subTest(sql=unsafe), self.assertRaisesRegex(ValueError, "read_only"):
                query.read_sql(self.ro, unsafe)
        self.assertEqual(self.ro.execute("PRAGMA query_only").fetchone()[0], 1)
        self.assertEqual(self.ro.total_changes, 0)
        self.assertEqual(self.view("transactions")["total"], 4)

    def test_sql_refuses_attached_database_and_shadowed_function(self):
        self.load(book())
        self.ro.execute("ATTACH ':memory:' AS extra")
        with self.assertRaisesRegex(ValueError, "read_only"):
            query.read_sql(self.ro, "SELECT 1")
        self.ro.execute("DETACH extra")
        calls = []
        self.ro.create_function("length", 1, lambda x: calls.append(x))
        with self.assertRaisesRegex(ValueError, "read_only"):
            query.read_sql(self.ro, "SELECT length('x')")
        self.assertEqual(calls, [])

    def test_hundred_rows_reporting_after_delete_and_reinsert(self):
        data = book()
        for i in range(100):
            add(data, str(i), "expense", "11-01", part("expense", 100), x=0, work=None)
        self.load(data)

        def expect(n):
            self.assertEqual(self.view("transactions", limit=2)["total"], n)
            self.assertEqual(self.view("summary")["count"], n)
            self.assertEqual(self.view("accounts", account_id="H")["rows"][0]["balance"], -100 * n)

        expect(100)
        self.db.execute("DELETE FROM allocations WHERE tx_id='40'")
        self.db.execute("DELETE FROM transactions WHERE id='40'")
        self.db.commit()
        expect(99)
        self.db.execute("""INSERT INTO transactions(id,kind,cents,account_id,day,precision,source,excluded_from_totals)
                           VALUES('40','expense',100,'H','2032-11-01',-2,'demo',0)""")
        self.db.execute("INSERT INTO allocations(tx_id,part,kind,cents) VALUES('40','expense','expense',100)")
        self.db.commit()
        expect(100)

    def test_work_period_income_includes_only_sourced_contributions(self):
        data = book()
        add(data, "ordinary", "income", "11-02", part("income", 700), x=0, work=None)
        add(data, "salary", "income", "11-03", part("income", 100), x=0)
        add(data, "deduction", "expense", "11-04", part("deduct", 70, "M1"))
        add(data, "restore", "refund", "12-01", part("earned", 30, "M1", ("deduction", "deduct")),
            original_id="deduction")
        self.load(data)
        november = self.view("work_funds", end="2032-12-01")
        self.assertEqual(november["by_income_member"], {"unassigned": 100, "M1": -70})
        self.assertEqual((november["income"], november["owned"]), (30, 730))
        december = self.view("work_funds", start="2032-12-01")
        self.assertEqual((december["income"], december["owned"]), (30, 760))
        self.assertEqual(self.view("summary")["totals"], dict(income=760, expense=0, refund=0, net=760))

    def test_invalid_filters_never_execute_sql(self):
        self.load(book())
        for invalid in ({"view": "unknown"}, {"view": "summary", "path": "x"},
                        {"view": "transactions", "start": "2032-02-30"}, {"view": "members", "offset": True},
                        {"view": "budget", "limit": "-1"}, {"view": "summary", "limit": 0.5}):
            with self.subTest(filters=invalid), self.assertRaises(ValueError):
                query.query(self.ro, invalid)
        self.assertEqual(self.view("accounts", account_id="' OR 1=1 --")["total"], 0)


if __name__ == "__main__":
    unittest.main()
