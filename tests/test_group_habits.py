"""Checks for read-only event discovery and evidence-backed category suggestions."""
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ledger_tool
from ledger_core.domain.model import empty_ledger
from ledger_core.services import checkup, habits
from ledger_core.storage import repository


def purchase(key, when, **fields):
    return {"id": key, "amount": 20, "occurred_at": "2026-11-" + when, "type": "expense",
            "category": "外食", "currency": "CNY", **fields}


class EventCandidatesTest(unittest.TestCase):
    def setUp(self):
        self.ledger = empty_ledger()
        self.rows = self.ledger["transactions"]

    def test_itinerary_and_project_are_explicit_but_nearby_evidence_is_weak(self):
        self.ledger["preferences"]["merchant_aliases"] = {"小店": "早餐店"}
        self.rows.extend([
            purchase("trip", "14T08:10", x_trip="杭州出差", x_location="杭州", merchant="早餐店"),
            purchase("project", "14T08:12", x_project="杭州出差"),
            purchase("meal", "14T09:20"),
            purchase("same", "15", x_location="杭州"),
            purchase("branch", "15", merchant="小店"),
            purchase("rail", "15", note="高铁车票"),
            purchase("other", "14T09:00", x_location="北京"),
            purchase("unrelated", "14T09:00", x_project="装修"),
            purchase("later", "16", x_location="杭州"),
            purchase("salary", "14T09:00", type="income"),
        ])
        before = copy.deepcopy(self.ledger)
        result = checkup.group(self.ledger, query="杭州出差")
        self.assertEqual({r["id"] for r in result["confirmed"]}, {"trip", "project"})
        reasons = {r["id"]: r["reason"] for r in result["candidates"]}
        self.assertEqual(set(reasons), {"same", "rail", "meal", "branch"})
        for key, signal in (("same", "杭州"), ("rail", "高铁"), ("meal", "时间"), ("branch", "别名")):
            self.assertIn(signal, reasons[key])
        self.assertEqual(result["personal_spending"], 40)
        changed = checkup.group(self.ledger, tag="杭州出差", include=["same"], exclude=["meal"])
        self.assertEqual(changed["cash_paid"], 60)
        self.assertNotIn("meal", {r["id"] for r in changed["candidates"]})
        self.assertEqual(self.ledger, before)

    def test_distinct_trips_have_separate_windows_and_do_not_book_guesses(self):
        self.rows.extend([
            purchase("hotel", "02", merchant="湖畔酒店", x_city="杭州"),
            purchase("flight", "03", merchant="机票", x_location="杭州"),
            purchase("lunch", "03", x_location="杭州"),
            purchase("rail", "21", note="高铁车票"),
            purchase("inn", "21", category="住宿"),
            purchase("lone", "29", merchant="民宿"),
        ])
        items = checkup.group(self.ledger)["suggestions"]
        windows = [(i["value"], i["start"], i["end"], i["count"]) for i in items if i["by"] == "query"]
        self.assertCountEqual(windows, [("出行", "2026-11-02", "2026-11-03", 2),
                                        ("杭州", "2026-11-02", "2026-11-03", 3),
                                        ("出行", "2026-11-21", "2026-11-21", 2)])
        result = checkup.group(self.ledger, query="出行", start="2026-11-21", end="2026-11-21")
        self.assertEqual({row["id"] for row in result["candidates"]}, {"rail", "inn"})
        self.assertEqual(result["personal_spending"], 0)
        self.assertEqual(result["confirmed"], [])

    def test_member_period_and_exclusions_limit_candidates(self):
        self.rows.extend([purchase("p", "11", tags=["装修"], x_member="甲", x_location="新家"),
                          purchase("a", "11", x_member="甲", x_location="新家"),
                          purchase("b", "11", x_member="乙", x_location="新家"),
                          purchase("outside", "12", x_member="甲", x_location="新家")])
        selection = dict(tag="装修", member="甲", end="2026-11-11")
        result = checkup.group(self.ledger, **selection)
        self.assertEqual([c["id"] for c in result["candidates"]], ["a"])
        self.assertFalse(checkup.group(self.ledger, **selection, exclude=["a"])["candidates"])

    def test_one_visit_is_not_suggested_twice_for_travel_and_place(self):
        self.rows.extend([purchase("hotel", "02", merchant="酒店", x_location="杭州"),
                          purchase("rail", "03", note="高铁", x_location="杭州")])
        item, = checkup.group(self.ledger)["suggestions"]
        self.assertEqual((item["by"], item["value"], item["count"]), ("query", "杭州", 2))


class CategorySuggestionsTest(unittest.TestCase):
    def setUp(self):
        self.ledger = empty_ledger()
        self.rows = self.ledger["transactions"]

    def add(self, key, kind="user", category="餐饮", **fields):
        row = purchase(key, "05", category=category, merchant="星巴克",
                       field_evidence={"category": {"kind": kind, "value": category}})
        row.update(fields)
        self.rows.append(row)
        return row

    def test_only_explicit_distinct_choices_are_evidence(self):
        self.ledger["preferences"]["merchant_aliases"] = {"星星咖啡": "星巴克"}
        self.add("first", merchant="星星咖啡")
        for kind in ("interpreted", "parsed_text", "confirmed_rule", "default", "correction"):
            self.add(kind, kind)
        self.add("excluded", excluded_from_totals=True)
        self.add("advance", advance="open")
        changed = self.add("stale")
        changed["category"] = "其他"
        self.assertEqual(habits.category_suggestions(self.ledger), [])
        fixed = self.add("second", "correction")
        fixed["field_evidence"]["category"]["evidence"] = {"user_confirmed": True}
        before = copy.deepcopy(self.ledger)
        suggestion, = habits.category_suggestions(self.ledger, transaction_ids=["second"])
        self.assertEqual((suggestion["phrase"], suggestion["category"], suggestion["count"]), ("星巴克", "餐饮", 2))
        self.assertCountEqual(suggestion["evidence_ids"], ["first", "second"])
        self.assertTrue(suggestion["reason"])
        self.assertFalse({"amount", "account", "merchant", "type", "method"} & suggestion.keys())
        self.assertEqual(habits.category_suggestions(self.ledger, transaction_ids=["interpreted"]), [])
        self.assertEqual(habits.category_suggestions(self.ledger, transaction_ids=[]), [])
        self.assertEqual(self.ledger, before)

    def test_conflicting_or_duplicate_evidence_and_existing_rules_suppress_suggestions(self):
        self.add("first", wechat_transaction_id="same")
        second = self.add("second", wechat_transaction_id="same")
        self.assertEqual(habits.category_suggestions(self.ledger), [])
        second["wechat_transaction_id"] = "different"
        self.assertEqual(len(habits.category_suggestions(self.ledger)), 1)
        self.ledger["preferences"]["merchant_categories"] = {"星巴克": "咖啡茶饮"}
        self.assertEqual(habits.category_suggestions(self.ledger), [])
        self.ledger["preferences"]["merchant_categories"] = {}
        self.add("other", category="咖啡茶饮")
        self.assertEqual(habits.category_suggestions(self.ledger), [])

    def test_shortcut_needs_a_specific_phrase_outside_the_category(self):
        self.add("a", merchant="", note="午饭", category="咖啡茶饮")
        self.add("b", merchant="", note="午饭和咖啡", category="咖啡茶饮")
        self.add("c", merchant="", note="", category="咖啡茶饮")
        self.assertFalse(habits.category_suggestions(self.ledger))
        self.add("d", merchant="", note="昨天午饭", category="咖啡茶饮")
        suggestion, = habits.category_suggestions(self.ledger)
        self.assertEqual(suggestion["phrase"], "午饭")
        self.assertCountEqual(suggestion["evidence_ids"], ["a", "d"])

    def test_habit_set_is_the_only_step_that_persists_a_category(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.json"
            parser = ledger_tool.build_parser()

            def run(*args):
                parsed = parser.parse_args([*args, "--ledger", str(path)])
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    parsed.func(parsed)
                if args[0] != "init":
                    return json.loads(output.getvalue())

            run("init", "--git-mode", "off")
            first = run("record", "--json", "--text", "昨天微信星巴克38")["added"][0]
            run("update", "--id", first["id"], "--category", "餐饮")
            second = run("record", "--json", "--text", "微信星巴克38", "--category", "餐饮")
            suggestion, = second["category_suggestions"]
            self.assertCountEqual(suggestion["evidence_ids"], [first["id"], second["added"][0]["id"]])
            self.assertNotEqual(run("parse", "--text", "星巴克26")["category"], "餐饮")
            run("habit", "set", "--phrase", suggestion["phrase"], "--category", suggestion["category"])
            self.assertFalse(habits.category_suggestions(repository.load(path)))
            row = run("parse", "--text", "星巴克26")
            self.assertEqual((row["category"], row["amount"]), ("餐饮", 26))
            self.assertNotIn("account_id", row)
            self.assertNotIn("method", row)
            self.assertNotIn("category_suggestions", run("record", "--json", "--text", "星巴克26"))
            with self.assertRaisesRegex(SystemExit, "Amount is required"):
                run("record", "--json", "--text", "星巴克")
