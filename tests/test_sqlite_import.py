"""Synthetic Stage 0 time and identity cases. No write kernel or live config."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ledger_core.match import link_patch, match, normalize


DAY = "2032-11-01"
WHEN = DAY + "T00:01:03"
BOOK = "Asia/Shanghai"


def ref(ns, value):
    return {"namespace": ns, "ref": value}


def item(when=WHEN, **fields):
    return {"kind": "expense", "amount": "3.17", "occurred_at": when, "source": "import", **fields}


def row(when=WHEN, **fields):
    return normalize(item(when, **fields), tz=BOOK)


class TimeAndEvidence(unittest.TestCase):
    def test_amount_has_no_binary_or_rounding_step(self):
        for value, expected in (("3.17", 317), ("000.1", 10), ("100", 10000),
                                ("92233720368547758.07", 2**63 - 1)):
            self.assertEqual(row(amount=value)["cents"], expected)
        for value in ("0.00", "-0.01", "3.171", "3.170", "3.", ".1", "1e3", " 2", "NaN",
                      "92233720368547758.08", "9" * 5000, 3.17, 3, True, None):
            with self.subTest(value=str(value)[:20]), self.assertRaises(ValueError) as error:
                row(amount=value)
            self.assertEqual(error.exception.args, ("invalid_amount", {}))

    def test_offset_month_fraction_and_pre_epoch(self):
        for when in (WHEN + "+08:00", "2032-10-31T16:01:03Z", "2032-10-31T11:01:03-05:00"):
            record = row(when)
            self.assertEqual((record["day"], record["at_us"]), (DAY, 1982851263000000))
        self.assertEqual(row("2032-10-31 11:01:03", source_tz="-05:00")["at_us"], row()["at_us"])
        self.assertEqual(row("2032-10-31T16:01:03", source_tz="UTC")["at_us"], row()["at_us"])
        self.assertEqual(row("1969-12-31T23:59:59.999999Z")["at_us"], -1)
        self.assertEqual(row("9999-12-30T12:00:00.999999Z")["at_us"] % 1000000, 999999)

    def test_precision_is_lexical(self):
        for p, suffix in enumerate(("", ".1", ".12", ".125", ".1250", ".12500", ".125000")):
            value = row(WHEN + suffix)
            self.assertEqual(value["precision"], p)
            self.assertEqual(value["at_us"] - row()["at_us"], int(suffix[1:].ljust(6, "0")))
        self.assertEqual(row(WHEN[:-3])["precision"], -1)
        for text in (DAY, "今天", "昨天", "上周一"):
            value = row(text, date_only=True)
            self.assertEqual((value["precision"], value["at_us"]), (-2, None))
        self.assertEqual(row(DAY, source_tz="America/New_York")["day"], DAY)

    def test_invalid_time_and_flags(self):
        for when, extra in (("2032-02-30", {}), ("2032-11-1", {}), ("2032-11-01T12", {}),
                            (WHEN + ".1234567", {}), (WHEN + "+10:65", {}), ("0000-01-01", {}),
                            (DAY, {"date_only": False}), (DAY, {"date_only": 1}),
                            (WHEN, {"date_only": True}), (WHEN, {"source_tz": "No/Such_Zone"}),
                            (WHEN, {"source_tz": "../test"}), (None, {})):
            with self.subTest(time=when), self.assertRaises(ValueError) as error:
                row(when, **extra)
            self.assertEqual(error.exception.args, ("invalid_time", {}))

    def test_local_clock_gaps_and_folds_require_an_offset(self):
        for when in ("2032-03-14T02:30", "2032-11-07T01:30"):
            with self.assertRaises(ValueError) as error:
                row(when, source_tz="America/New_York")
            self.assertEqual(error.exception.args[0], "invalid_time")
        times = [row("2032-11-07T01:30" + offset, source_tz="America/New_York")["at_us"]
                 for offset in ("-04:00", "-05:00")]
        self.assertEqual(times[1] - times[0], 3600000000)

    def test_placeholders_decisions_and_evidence(self):
        source = item(refs=[ref("wechat", " 0001 "), ref("wechat", "0001"),
                            ref("wechat_order", "--"), ref("alipay", "无"), ref("wechat", None)],
                      link_to="A", row=5, allocations=[{"part": "p", "kind": "expense", "cents": 317}])
        before = copy.deepcopy(source)
        normalized = normalize(source, tz=BOOK)
        self.assertEqual(before, source)
        self.assertEqual(normalized["refs"], [ref("wechat", "0001")])
        for key in ("row", "link_to", "allocations"):
            self.assertEqual(normalized[key], source[key])
        for fields in (dict(refs=[ref("wechat", 1)]), dict(refs=[ref("row/bad", "1")]),
                       dict(refs=[ref("bank", "1")]), dict(refs=[ref("anything", "1")]),
                       dict(refs=[ref("wechat", "1"), ref("wechat", "2")]), dict(deleted=True),
                       dict(link_to="A", distinct_from=["A"]), dict(distinct_from=True),
                       dict(distinct_from="*"), dict(link_to=True), dict(cents=1),
                       dict(channel=[]), dict(note=True), dict(allocations=["x"])):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                row(**fields)


class Matching(unittest.TestCase):
    def test_overlap_is_symmetric_link_keeps_finer_evidence(self):
        for coarse, precise in ((DAY, "2032-10-31T23:00:00-05:00"), (WHEN[:-3], WHEN),
                                (WHEN, WHEN + ".125"), (WHEN + ".125", WHEN + ".125000"),
                                (WHEN + ".125", WHEN + ".125999")):
            for first, later in ((coarse, precise), (precise, coarse)):
                with self.subTest(first=first, later=later):
                    old = row(first, id="A")
                    incoming = row(later)
                    self.assertEqual(match(incoming, [old])["reason"], "likely_duplicate")
                    confirmed = dict(incoming, link_to="A")
                    result = match(confirmed, [old])
                    self.assertEqual(result["status"], "link" if first == coarse else "existing")
                    merged = {**old, **link_patch(confirmed, old)}
                    expected = row(precise)
                    for key in ("day", "at_us", "precision"):
                        self.assertEqual(merged[key], expected[key])
                    self.assertEqual(match(dict(incoming, distinct_from=["A"]), [old])["status"], "new")

    def test_disjoint_consumption_windows_and_adjacent_calendar_days(self):
        for first, later in ((WHEN[:-3], DAY + "T00:02:00"), (WHEN, DAY + "T00:01:04"),
                             (WHEN + ".125", WHEN + ".126"), (DAY, "2032-11-02")):
            a = row(first, id="A", merchant="店甲")
            b = row(later, merchant="店甲")
            self.assertEqual(match(b, [a])["status"], "new")
            self.assertEqual(match(dict(b, link_to="A"), [a])["reason"], "source_conflict")

    def test_date_strong_id_upgrades_only_once(self):
        refs = [ref("wechat", "001")]
        old = row(DAY, id="A", refs=refs)
        new = row(refs=refs, account_id="H")
        self.assertEqual(match(new, [old])["status"], "link")
        merged = {**old, **link_patch(new, old)}
        self.assertEqual(merged["account_id"], "H")
        self.assertEqual(match(old, [merged])["status"], "existing")
        self.assertEqual(link_patch(old, merged), {})
        self.assertEqual(link_patch(dict(new, channel="wechat"), merged), {"channel": "wechat"})

    def test_unknown_account_does_not_rule_out_multi_candidate(self):
        candidates = [row(id="K1", account_id="K"), row(id="H1", account_id="H")]
        clash = match(row(DAY), candidates)
        self.assertEqual(clash["candidate_ids"], ["H1", "K1"])
        self.assertEqual(match(row(account_id="H"), candidates)["candidate_ids"], ["H1"])
        self.assertEqual(match(row(distinct_from=["H1"]), candidates)["candidate_ids"], ["K1"])
        self.assertEqual(match(row(distinct_from=["H1", "K1"]), candidates)["status"], "new")
        self.assertEqual(match(row(link_to="H1"), candidates)["target_id"], "H1")
        self.assertEqual(match(row(link_to="H2"), candidates)["reason"], "tx_not_found")
        self.assertEqual(match(row(link_to="H1", account_id="K"), candidates)["reason"], "source_conflict")

    def test_transfer_routes(self):
        a = row(kind="transfer", account_id="H", to_account_id="K", id="A")
        self.assertEqual(match(row(kind="transfer", account_id="H"), [a])["reason"], "likely_duplicate")
        self.assertEqual(match(row(kind="transfer", account_id="K", to_account_id="H"), [a])["status"], "new")

    def test_same_second_same_scope_independent_numbers_and_other_scopes(self):
        a = row(refs=[ref("credit/I", "000")], id="A")
        b = row(refs=[ref("credit/I", "001")])
        self.assertEqual(match(b, [a])["status"], "new")
        self.assertEqual(match(dict(b, link_to="A"), [a])["reason"], "source_conflict")
        for ns in ("credit/J", "bank/I", "wechat", "wechat_order", "alipay"):
            for value in ("000", "001"):
                self.assertEqual(match(row(refs=[ref(ns, value)]), [a])["reason"], "likely_duplicate")

    def test_shared_identity_collisions_cannot_be_overridden(self):
        a = row(refs=[ref("wechat", "01"), ref("wechat_order", "11")], id="A", account_id="H")
        b = row(refs=[ref("credit/I", "02")], id="B")
        for change in (dict(cents=318), dict(kind="refund"), dict(account_id="K"),
                       dict(at_us=a["at_us"] + 1000000), dict(link_to="B"), dict(distinct_from=["A"]),
                       dict(refs=[ref("wechat", "01"), ref("wechat_order", "12")])):
            with self.subTest(change=change):
                incoming = {**a, **change}
                self.assertEqual(match(incoming, [a, b])["reason"], "source_conflict")
        both = row(refs=[ref("wechat", "01"), ref("credit/I", "02")])
        self.assertEqual(match(both, [b, a]), {"status": "conflict", "target_id": None,
                                             "candidate_ids": ["A", "B"], "reason": "source_conflict"})

    def test_same_file_replay_weak_locators_and_active_deletion(self):
        ns = "row/" + "a" * 64
        for identity in (ref(ns, "8"), ref("wechat", "0007")):
            a = row(id="T", refs=[identity])
            b = row(refs=[identity])
            self.assertEqual(match(b, [a])["status"], "existing")
            deleted = dict(a, deleted=True)
            for extra in ({}, {"distinct_from": ["T"]}, {"link_to": "T"}):
                self.assertEqual(match(dict(b, **extra), [deleted])["reason"], "deleted_match")
            self.assertEqual(match(row(), [deleted])["reason"], "likely_duplicate")
            self.assertEqual(match(row(distinct_from=["T"]), [deleted])["status"], "new")
        for first, second in ((ref(ns, "7"), ref(ns, "8")), (ref("derived", "x"), ref("derived", "x"))):
            self.assertEqual(match(row(refs=[first]), [row(id="A", refs=[second])])["reason"],
                             "likely_duplicate")

    def test_batch_overlay_replay_and_delete_before_image(self):
        # Only emulate A's candidate selection. No persistence or operation replay.
        rows = [row(refs=[ref("credit/I", f"{n:03}")]) for n in range(100)]
        snapshot = []
        for n, entry in enumerate(rows):
            self.assertEqual(match(entry, snapshot)["status"], "new")
            snapshot.append(dict(entry, id=f"T{n}"))
        self.assertEqual(match(rows[0], snapshot)["target_id"], "T0")
        self.assertEqual(match(dict(rows[0], cents=316), snapshot)["reason"], "source_conflict")
        snapshot[3]["deleted"] = True
        results = [match(entry, snapshot) for entry in rows]
        self.assertEqual(sum(result["status"] == "existing" for result in results), 99)
        self.assertEqual(results[3]["reason"], "deleted_match")
        snapshot[3].pop("deleted")
        self.assertTrue(all(match(entry, snapshot)["status"] == "existing" for entry in rows))

    def test_platform_and_card_both_orders_and_replays(self):
        for channel in ("wechat", "alipay"):
            payment = row(channel=channel, refs=[ref(channel, "01")])
            card = row("2032-10-31", channel="credit", account_id="H", refs=[ref("credit/I", "02")])
            for first, later in ((payment, card), (card, payment)):
                saved = dict(first, id="T", allocations=[{"part": "p", "kind": "expense", "cents": 317}])
                before = copy.deepcopy(saved)
                self.assertEqual(match(later, [saved])["reason"], "likely_duplicate")
                confirmed = dict(later, link_to="T")
                decision = match(confirmed, [saved])
                self.assertEqual((decision["status"], decision["target_id"]), ("link", "T"))
                merged = {**saved, **link_patch(confirmed, saved)}
                self.assertEqual(saved, before)
                self.assertEqual(merged["id"], "T")
                self.assertEqual((merged["account_id"], merged["channel"]), ("H", channel))
                self.assertEqual(merged["at_us"], payment["at_us"])
                self.assertEqual(merged["allocations"], saved["allocations"])
                self.assertEqual(len(merged["refs"]), 2)
                for again in (payment, card):
                    self.assertEqual(match(again, [merged])["status"], "existing")
                    self.assertEqual(link_patch(again, merged), {})

    def test_platform_day_preferred_over_posting_day(self):
        a = row("2032-11-02", channel="bank", id="T", refs=[ref("bank/I", "02")])
        b = row(DAY, channel="alipay", refs=a["refs"] + [ref("alipay", "01")])
        self.assertEqual(match(b, [a])["status"], "link")
        merged = {**a, **link_patch(b, a)}
        self.assertEqual(merged["day"], DAY)
        self.assertEqual(match(a, [merged])["status"], "existing")
        self.assertEqual(link_patch(a, merged), {})

    def test_unpaired_platform_debit_cannot_be_added_even_if_marked_distinct(self):
        proxy = row(DAY, channel="credit", note="微信支付-示例", account_id="H")
        self.assertEqual(match(proxy, [])["reason"], "likely_duplicate")
        platform = row(id="P", channel="wechat", account_id="H")
        self.assertEqual(match(dict(proxy, distinct_from=["P"]), [platform])["status"], "conflict")
        self.assertEqual(match(dict(proxy, link_to="P"), [platform])["status"], "existing")
        self.assertEqual(match(dict(proxy, link_to="P"), [dict(platform, channel="alipay")])["reason"],
                         "source_conflict")


if __name__ == "__main__":
    unittest.main()
