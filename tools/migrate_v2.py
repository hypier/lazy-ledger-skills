"""One-time offline conversion. Only write.load_initial may populate the new database."""
import argparse
from collections import defaultdict
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.v2_audit import expected, compare
from tools.v2_baseline import ROOT, baseline
from tools.v2_native import read_source
from tools.v2_source import Rejected, canonical, cents, checked_input, day, explicit, flag, require, text


def allocation(tx, name, kind, amount, member=None, parent=None, recognized=None):
    return dict(tx_id=tx, part=name, kind=kind, cents=amount, member_id=member,
                parent_tx=parent and parent[0], parent_part=parent and parent[1], recognized_on=recognized)


def transaction(source, row):
    key = row["id"]
    date, us, precision = source.times[key]
    order = source.fact(key).get("day_order")
    require(order is None or type(order) is int and order > 0, "day_order")
    result = dict(id=key, kind=row["type"], cents=cents(row["amount"]), account_id=row.get("account_id"),
                  to_account_id=row.get("to_account_id"), day=date, at_us=us, precision=precision,
                  day_order=order, source=row["source"], channel=row.get("payment_channel") or row.get("method"),
                  work_source=source.work[key], original_id=None, merchant=row.get("merchant"),
                  category=row.get("category"), note=row.get("note"))
    if row.get("writeoff_transaction_id"):
        result["category"] = source.rows[row["writeoff_transaction_id"]].get("category")
    return result


def before(a, b):
    if a["day"] != b["day"]:
        return a["day"] < b["day"]

    def end(t):
        return t["at_us"] + (60000000 if t["precision"] == -1 else 10 ** (6 - t["precision"]))

    if a["at_us"] is not None and b["at_us"] is not None:
        if end(a) <= b["at_us"]:
            return not (a["day_order"] and b["day_order"]) or a["day_order"] < b["day_order"]
        if end(b) <= a["at_us"]:
            return False
    return a["day_order"] and b["day_order"] and a["day_order"] < b["day_order"]


def parts_for(s, t, txs, parts):
    key, kind, n = t["id"], t["kind"], t["cents"]
    row, fact = s.rows[key], s.fact(key)
    a, dest, work = t["account_id"], t["to_account_id"], t["work_source"]
    rule = s.rules.get(key)
    excluded = row.get("excluded_from_totals")
    links = row.get("custody_settlements", [])
    splits = row.get("splits", [])
    require(not fact.get("refund") or kind == "refund", "refund_evidence")
    if row.get("advance") or key in s.repaid:
        require(not (work or rule or links or splits), "advance_conflict")
        if row.get("advance") == "written_off":
            loss = s.rows.get(row.get("writeoff_transaction_id"), row)
            value = cents(loss["amount"])
            yield allocation(key, "main", "expense", value, s.member(loss.get("x_member")),
                             recognized=s.times[loss["id"]][0])
            n -= value
        if n:
            yield allocation(key, "closed", "neutral", n)
        return
    if splits or (rule and kind in ("transfer", "income")):
        require(work and not links and not row.get("relation")
                and ((kind == "transfer" and s.role(a) == "work" and s.sources[work] == a
                      and s.role(dest) == "household")
                     or (kind == "income" and s.sources[work] is None and s.role(a) == "household")),
                "work_route")
        if rule:
            yield allocation(key, "main", "earned", n, s.member(rule["member"], work=True))
        for p in splits:
            require(p["kind"] in ("income", "custody") and
                    (p["kind"] == "income" or "member_id" not in p), "split_kind")
            yield allocation(key, text(p["id"]), "earned" if p["kind"] == "income" else "custody",
                             cents(p["amount"]), s.member(p.get("member_id"), work=True))
        return
    if kind == "refund":
        original = row.get("related_transaction_id")
        if original is None and "snapshot" in s.receipt:
            require(not (links or rule or work or fact.get("refund")), "refund_original")
            yield allocation(key, "main", "neutral" if excluded else "refund", n,
                             None if excluded else s.member(row.get("x_member")))
            return
        require(not links and original in txs and txs[original]["kind"] == "expense" and a
                and txs[original]["account_id"] == a and before(txs[original], t), "refund_original")
        t["original_id"] = original
        replies = fact.get("refund")
        if not replies:
            require(set(parts[original]) == {"main"} and parts[original]["main"]["kind"] == "expense",
                    "refund_split")
            replies = [dict(part="main", amount=row["amount"], member_id=row.get("x_member"))]
        kinds = set()
        for reply in replies:
            name = reply["part"]
            parent = parts[original][name]
            target = {"expense": "refund", "pay": "pay_refund", "deduct": "earned"}[parent["kind"]]
            kinds.add(target)
            member = s.member(reply.get("member_id"), work=target == "earned")
            if target == "earned":
                require(rule and s.member(rule["member"], work=True) == member, "deduct_reversal")
            if target != "refund":
                require(work and work == s.work[original], "refund_source")
            require(parent["member_id"] == member and (not row.get("x_member") or target == "pay_refund"
                    or s.member(row["x_member"]) == member), "refund_member")
            yield allocation(key, "refund/" + name, target, cents(reply["amount"]), member, (original, name))
        require(("earned" not in kinds and not rule or kinds == {"earned"} and rule)
                and (not work or kinds != {"refund"})
                and (not excluded or "refund" not in kinds), "refund_kind")
        return
    if links:
        returning = kind == "transfer" or fact.get("return") is True
        require(kind in ("expense", "transfer") and s.role(a) == "household" and work
                and (not returning or not rule and dest == s.sources[work]), "settlement_route")
        for i, link in enumerate(links):
            parent, split = link["incoming_id"], link["split_id"]
            incoming = txs[parent]
            require(parts[parent][split]["kind"] == "custody" and s.work[parent] == work
                    and (incoming["to_account_id"] or incoming["account_id"]) == a
                    and before(incoming, t), "custody_origin")
            value = cents(link["amount"])
            n -= value
            target = "return" if returning else "pay"
            yield allocation(key, f"{target}/{i}", target, value, parent=(parent, split))
        require(n >= 0 and (not returning or n == 0), "settlement_amount")
        if n == 0:
            return
    if rule:
        require(kind == "expense" and rule["sign"] == -1 and work and s.role(a) == "household", "deduct")
        member = s.member(rule["member"], work=True)
        require(member, "deduct_member")
        yield allocation(key, "main", "deduct", n, member)
    elif kind == "transfer":
        require(s.role(a) == s.role(dest) and not work, "unknown_transfer")
        yield allocation(key, "main", "neutral", n)
    elif excluded:
        require(fact.get("neutral") is True and (not work or links), "unexplained_exclusion")
        yield allocation(key, "main", "neutral", n)
    else:
        require(not work or (kind == "income" and s.role(a) == "household") or links, "ordinary_work")
        require(s.role(a) != "work", "ordinary_account")
        yield allocation(key, "main", kind, n, s.member(row.get("x_member"), work=bool(work and kind == "income")))


def check_caps(txs, parts):
    refunds = defaultdict(int)
    history = defaultdict(list)
    for key, group in parts.items():
        for p in group.values():
            if not p["parent_tx"]:
                continue
            parent = (p["parent_tx"], p["parent_part"])
            origin = parts[parent[0]][parent[1]]
            if origin["kind"] == "custody":
                history[parent].append((txs[key], p["cents"]))
            else:
                refunds[parent] += p["cents"]
                require(refunds[parent] <= origin["cents"], "over_refund")
                if p["kind"] == "pay_refund":
                    history[origin["parent_tx"], origin["parent_part"]].append((txs[key], -p["cents"]))
    for (key, part), events in history.items():
        capacity = parts[key][part]["cents"]
        by_day = defaultdict(list)
        for event, n in events:
            by_day[event["day"]].append((event, n))
        used = 0
        for date in sorted(by_day):
            group = by_day[date]
            # If all changes have the same sign their order cannot change admissibility.
            if min(n for _, n in group) < 0 < max(n for _, n in group):
                for t, _ in group:
                    for u, _ in group:
                        require(t is u or before(t, u) or before(u, t), "ambiguous_order")
                group = sorted(group, key=lambda item: sum(bool(before(other, item[0])) for other, _ in group))
                require(all(before(t, u) for i, (t, _) in enumerate(group) for u, _ in group[i + 1:]), "order")
            for _, amount in group:
                used += amount
                require(0 <= used <= capacity, "custody_capacity")


def convert(s):
    default, settings = s.settings()
    tables = dict(meta=[dict(singleton=1, schema_version=1, book_id=s.pkg["book_id"],
                             currency=s.book["currency"], tz=s.pkg["tz"],
                             default_account_id=default, settings=canonical(settings))],
                  accounts=[], transactions=[], allocations=[], source_refs=[], balance_observations=[],
                  budgets=[], merchant_rules=[])
    for key, a in s.accounts.items():
        conf = s.facts["accounts"][key]
        tables["accounts"].append(dict(id=key, name=a["name"], type=text(a["type"]), role=conf["role"],
            owner_id=conf["owner_id"], recon_group=conf.get("recon_group"),
            opening_cents=cents(a.get("opening_balance", 0), signed=True),
            opening_confirmed=flag(a.get("opening_confirmed", False)), archived=flag(a.get("archived", False))))
    txs = {k: transaction(s, r) for k, r in s.rows.items() if k not in s.losses}
    parts = {}
    for key in sorted(txs, key=lambda k: (txs[k]["kind"] == "refund", bool(s.rows[k].get("custody_settlements")), k)):
        t = txs[key]
        rows = list(parts_for(s, t, txs, parts))
        parts[key] = {p["part"]: p for p in rows}
        parents = [(p["parent_tx"], p["parent_part"]) for p in rows if p["parent_tx"]]
        require(len(parts[key]) == len(rows) and len(parents) == len(set(parents))
                and sum(p["cents"] for p in rows) == t["cents"], "conservation")
        t["excluded_from_totals"] = int(not any(p["kind"] in ("expense", "income", "refund") for p in rows))
        tables["transactions"].append(t)
        tables["allocations"].extend(rows)
    check_caps(txs, parts)
    for (namespace, ref), owner in sorted(s.owners.items()):
        tables["source_refs"].append(dict(namespace=namespace, ref=ref, tx_id=owner))
    for seq, (scope, date, amount) in enumerate(s.observations()):
        tables["balance_observations"].append(dict(scope_key=scope, observed_on=date, cents=amount,
                                                   revision=1, seq=seq))
    keys = set()
    for b in s.book["budgets"]:
        month, category = b.get("month") or "", b.get("category") or ""
        require(not month or day(month + "-01"), "month")
        require((month, category) not in keys, "duplicate_budget")
        keys.add((month, category))
        tables["budgets"].append(dict(month=month, category=category, cents=cents(b["amount"])))
    for key, rule in s.merchant_rules().items():
        tables["merchant_rules"].append(dict(rule, match_key=key, aliases=canonical(rule["aliases"])))
    return tables, dict(s.receipt, counts={k: len(v) for k, v in tables.items()})


def prepare(package, sha256, scratch, *, manifest=None, manifest_sha256=None):
    with checked_input(), baseline(scratch) as old:
        source = read_source(package, sha256, old, manifest=manifest, manifest_sha256=manifest_sha256)
        want = expected(source, old)
        tables, receipt = convert(source)
        receipt["basis"] = want["receipt"]["basis"]
        compare(want, tables, receipt)
        return tables, receipt


def migrate(package, sha256, destination, *, manifest=None, manifest_sha256=None):
    destination = explicit(destination, new=True)
    tables, receipt = prepare(package, sha256, destination.parent, manifest=manifest,
                              manifest_sha256=manifest_sha256)
    from ledger_core import write
    revision = write.load_initial(destination, tables, receipt=receipt)
    require(type(revision) is int and revision == 1, "init_revision", "control_mismatch")
    return {"ok": True, "revision": revision, "counts": receipt["counts"],
            "corrections": len(receipt["corrections"])}


class OfflineParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, canonical(dict(ok=False, code="invalid_request", check="arguments")) + "\n")


def cli(action, check=False):
    parser = OfflineParser(allow_abbrev=False, description="Offline v2 acceptance checks." if check else __doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--package", help="Sealed synthetic fixture only")
    src.add_argument("--ledger", help="Original v2 JSON with sibling v2 runtime directory")
    parser.add_argument("--manifest", help="Native snapshot and confirmations")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--database", required=check)
    parser.add_argument("--scratch", required=check)
    if not check:
        parser.add_argument("--preflight", action="store_true", help="Verify inputs and compare in memory only")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        require((args.ledger is not None and args.manifest and args.manifest_sha256)
                or (args.package is not None and args.manifest is None and args.manifest_sha256 is None),
                "native_manifest_required")
        options = dict(manifest=args.manifest, manifest_sha256=args.manifest_sha256)
        if not check and args.preflight:
            require(args.ledger and args.scratch and not args.database, "arguments")
            root = Path(args.scratch)
            require(root.is_absolute() and root.is_dir() and root.resolve() == root, "scratch", "unsafe_path")
            _, receipt = prepare(args.ledger, args.sha256, root, **options)
            result = dict(ok=True, preflight=True, coverage=receipt["coverage"], counts=receipt["counts"])
        else:
            require(args.database and (check or not args.scratch), "arguments")
            result = action(args.ledger or args.package, args.sha256, args.database,
                            *([args.scratch] if check else []), **options)
    except Rejected as exc:
        print(canonical(dict(ok=False, code=exc.args[0], **exc.args[1])))
        return 1
    except Exception as exc:
        code = exc.args[0] if isinstance(exc, ValueError) and exc.args else None
        if code not in ("unsafe_path", "invalid_reference", "control_mismatch", "busy",
                        "invalid_amount", "backup_invalid", "read_only", "dependency_exists"):
            code = "invalid_request"
        print(canonical(dict(ok=False, code=code)))
        return 1
    print(canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli(migrate))
