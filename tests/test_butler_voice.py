"""Tests for the butler's voice: advice, briefing, and the forwardable digest.

These are about *what the butler says*, not what it stores. The ledger-side
behaviour is covered elsewhere; here the question is whether the reply tells the
user what they asked for -- what happened, why, and what it means -- or dumps
machinery at them.
"""

import json
import unittest
from datetime import datetime

from sqlite_entry_case import LedgerCase, account, purchase
from ledger_core.domain.metrics import summarize
from ledger_core.services.analysis import resolve_period
import ledger_brief
import ledger_voice
from ledger_advice import build_advice


class VoiceFormattingTest(unittest.TestCase):
    """The reply composer is pure, so it can be driven with plain dicts."""

    def test_row_reads_as_a_sentence_not_a_record(self):
        tx = {
            "nature": "spending",
            "amount": 38,
            "category": "咖啡茶饮",
            "merchant": "星巴克",
            "account": "微信零钱",
            "note": "星巴克38",
        }
        line = ledger_voice.describe_row(tx, "CNY")
        self.assertIn("支出", line)
        self.assertIn("¥38.00", line)
        self.assertIn("咖啡茶饮", line)
        # The note already says 星巴克; repeating it adds nothing.
        self.assertEqual(line.count("星巴克"), 0, line)

    def test_advance_is_named_an_advance_not_an_expense(self):
        tx = {"nature": "advance", "amount": 26, "category": "其他", "merchant": "公司", "account": "微信零钱"}
        line = ledger_voice.describe_row(tx, "CNY")
        self.assertIn("垫付", line)
        self.assertNotIn("支出", line)

    def test_reason_quotes_the_word_not_the_rule_name(self):
        tx = {"nature": "advance", "amount": 26, "category": "其他"}
        event = {"reasons": [{"rule": "REIMBURSE_EXPECTED_KEYWORDS", "match": "报销"}]}
        line = ledger_voice.why_line(tx, event)
        self.assertIn("报销", line)
        self.assertNotIn("KEYWORDS", line)
        self.assertNotIn("{", line)

    def test_reason_accepts_the_older_string_shape(self):
        tx = {"nature": "advance", "amount": 26}
        line = ledger_voice.why_line(tx, {"reasons": ["ADVANCE_KEYWORDS: 垫付"]})
        self.assertIn("垫付", line)

    def test_no_change_in_spending_is_stated_plainly(self):
        before = {"expense": 100.0}
        after = {"expense": 100.0, "count": 3, "label": "本月"}
        line = ledger_voice.impact_line(before, after, "CNY")
        self.assertIn("没有变化", line)

    def test_impact_names_the_new_total(self):
        line = ledger_voice.impact_line({"expense": 100.0}, {"expense": 138.0, "count": 3, "label": "本月"}, "CNY")
        self.assertIn("¥138.00", line)
        self.assertIn("¥38.00", line)

    def test_no_empty_section_header(self):
        payload = {
            "added": [{"nature": "spending", "amount": 38, "category": "咖啡茶饮"}],
            "before": {"expense": 0},
            "after": {"expense": 38, "count": 1, "label": "本月"},
        }
        lines = ledger_voice.compose_record(payload, "CNY", findings=[])
        self.assertNotIn("顺带一提：", "\n".join(lines))


class AdviceTest(unittest.TestCase):
    """Advice must be anchored to numbers, and must stay quiet without history."""

    def _expenses(self, category, merchant, count, amount):
        return [
            {
                "type": "expense",
                "amount": amount,
                "category": category,
                "merchant": merchant,
                "occurred_at": f"2026-10-{index + 1:02d}T12:00:00+08:00",
            }
            for index in range(count)
        ]

    def test_no_advice_on_a_thin_ledger(self):
        ledger = {"transactions": self._expenses("外食", "美团", 3, 45)}
        self.assertEqual(build_advice(ledger, self._expenses("外食", "美团", 3, 45), "2026-10", "CNY"), [])

    def test_frequent_category_earns_a_cap_offer(self):
        expenses = self._expenses("外食", "美团", 8, 45)
        ledger = {"transactions": expenses}
        advice = build_advice(ledger, expenses, "2026-10", "CNY")
        self.assertTrue(advice)
        cap = next(item for item in advice if item["kind"] == "cap_suggestion")
        # A cap well under current behaviour reads as scolding, so it is rounded
        # down gently: 315 -> 300, not 315 -> 100.
        self.assertGreaterEqual(cap["evidence"]["cap"], cap["evidence"]["amount"] * 0.5)
        self.assertLessEqual(cap["evidence"]["cap"], cap["evidence"]["amount"])
        self.assertIn("外食", cap["message"])

    def test_cap_suggestion_uses_a_request_without_prior_approval_or_guards(self):
        expenses = self._expenses("外食", "美团", 8, 45)
        advice = build_advice({"transactions": expenses}, expenses, "2026-10", "CNY")
        cap = next(item for item in advice if item["kind"] == "cap_suggestion")
        self.assertEqual(cap["command"], "ledger request")
        self.assertEqual(cap["request"], {"action": "set_budget", "category": "外食",
                                          "amount": cap["evidence"]["cap"]})

    def test_advice_does_not_repeat_a_finding(self):
        expenses = self._expenses("外食", "美团", 8, 45)
        findings = [{"kind": "habit_merchant", "merchant": "美团"}]
        advice = build_advice({"transactions": expenses}, expenses, "2026-10", "CNY", findings=findings)
        for item in advice:
            evidence = item.get("evidence") or {}
            self.assertNotEqual(str(evidence.get("merchant")), "美团")


class BriefAndDigestTest(LedgerCase):
    """The retired brief/digest CLI's prose is still testable via the pure renderers."""

    def _month(self, *expenses, last=False):
        self.save("account", account("W", type="wechat", opening_cents=300000))
        if expenses:
            self.record(*(purchase(str(amount), occurred_at=f"2032-11-{day:02}", account_id="W",
                                   merchant=merchant, category=category)
                          for day, (merchant, category, amount) in enumerate(expenses, 1)))
        period = resolve_period(range_name="last-month" if last else "this-month", now=datetime(2032, 11, 30))
        bounds = ("--start", period["start"], "--end", "2032-11-01" if last else "2032-12-01")
        result = self.cli("query", "--view", "transactions", *bounds, "--report", "period.json")
        report = json.loads((self.root / "reports" / "period.json").read_text())
        self.assertEqual(report, result)
        self.assertEqual(report["revision"], self.revision)
        # Project the selected simple expenses into the retained formatters' units.
        rows = [dict(r, type=r["kind"], amount=r["cents"] / 100, occurred_at=r["day"])
                for r in report["data"]["rows"]]
        summary = summarize(rows, period)
        self.assertEqual(summary["totals"]["expense"] * 100, self.query("summary", *bounds)["totals"]["expense"])
        return summary, {"transactions": rows}

    def test_brief_reads_as_prose_with_an_opinion(self):
        summary, ledger = self._month(*[("美团", "外卖", n) for n in (45, 52, 48, 40)],
                                      ("星巴克", "咖啡", 38), ("地铁", "交通", 6), ("超市", "日用", 120))
        out = "\n".join(ledger_brief.render_brief(summary, ledger, "CNY", [], []))
        self.assertIn("本月支出 ¥349.00", out)
        self.assertIn("最多是外卖 ¥185.00", out)

    def test_digest_has_no_commands_or_schema_words(self):
        summary, ledger = self._month(("星巴克", "咖啡", 38), ("美团", "外卖", 45))
        # A pending reimbursement belongs in the review text, not in spending.
        pending = dict(priority=0, say="打车26，公司报销待核", command="ledger review --id tx_pending")
        out = "\n".join(ledger_brief.digest(summary, ledger, "CNY", [], [pending]))
        for banned in ("ledger ", "--id", "transaction", "tx_"):
            self.assertNotIn(banned, out, f"digest leaked {banned!r}:\n{out}")
        self.assertIn("账单", out)
        self.assertIn("¥83.00", out)
        self.assertIn("公司报销待核", out)

    def test_digest_stands_alone_when_period_is_empty(self):
        summary, ledger = self._month(("星巴克", "咖啡", 38), last=True)
        out = "\n".join(ledger_brief.digest(summary, ledger, "CNY", [], []))
        self.assertIn("上月", out)
        self.assertEqual(out.count("没有记录"), 1, out)
        self.assertNotIn("38.00", out)

    def test_digest_json_lists_its_lines(self):
        summary, ledger = self._month(("星巴克", "咖啡", 38))
        self.assertEqual(summary["period"]["month"], "2032-11")
        lines = ledger_brief.digest(summary, ledger, "CNY", [], [])
        self.assertTrue(lines)
        self.assertEqual(lines[0], "【本月 · 账单】")
        self.assertIn("一共花了 ¥38.00。", lines)
        saved, = json.loads((self.root / "reports" / "period.json").read_text())["data"]["rows"]
        self.assertEqual((saved["day"], saved["cents"]), ("2032-11-01", 3800))
        self.assertIn("咖啡 ¥38.00", "\n".join(lines))

    def test_brief_json_exposes_advice(self):
        summary, ledger = self._month(*[("美团", "外卖", 45)] * 8, ("星巴克", "咖啡", 38))
        advice = build_advice(ledger, ledger["transactions"], summary["period"]["month"], "CNY")
        cap = next(a for a in advice if a["kind"] == "cap_suggestion")
        self.assertEqual((cap["evidence"]["count"], cap["evidence"]["amount"]), (8, 360))
        before = self.snapshot()
        lines = ledger_brief.render_brief(summary, ledger, "CNY", [], [], advice=advice)
        self.assertIn(cap["message"], "\n".join(lines))
        self.assertIn(cap["option"], "\n".join(lines))
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.query("budget")["total"], 0)


if __name__ == "__main__":
    unittest.main()
