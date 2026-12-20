"""Pure checks and effects on a complete, normalized funding dependency closure.

The writer supplies explicit, confirmed parts (including ordinary defaults), checks
evidence and protects existing links and operation order across edits/undo. No
database, clock, profile or transaction discovery belongs here.
"""
from collections import Counter, defaultdict
from datetime import date
import json


def _choices(*groups):
    return {frozenset(group.split()) for group in groups}


_RECEIPTS = _choices("earned", "custody", "earned custody")
_ALLOWED = {
    ("income", 0): _choices("income", "income neutral"),
    ("income", 1): _RECEIPTS | _choices("neutral", "earned neutral"),
    ("transfer", 1): _RECEIPTS | _choices("return", "neutral"),
    ("expense", 0): _choices("expense", "expense pay", "expense neutral"),
    ("expense", 1): _choices("pay", "pay neutral", "deduct", "deduct pay", "return", "neutral"),
    ("refund", 0): _choices("refund", "refund pay_refund"),
    ("refund", 1): _choices("pay_refund", "earned", "neutral"),
}
_PARENT = {"pay": "custody", "return": "custody", "pay_refund": "pay",
           "refund": "expense", "earned": "deduct"}
_CONTRIBUTION = {"income": "income", "earned": "income", "deduct": "income",
                 "expense": "expense", "refund": "refund"}
_WORK = {"earned", "deduct", "custody", "pay", "return", "pay_refund"}
_MAX_INTEGER = 2**63 - 1


def _fail(code, tx_id=None, part=None):
    fields = {"tx_id": tx_id, "part": part}
    raise ValueError(code, {k: v for k, v in fields.items() if isinstance(v, str)})


def _key(value):
    return isinstance(value, str) and bool(value) and value.strip() == value


def _positive(value):
    return type(value) is int and 0 < value <= _MAX_INTEGER


def check_day(value):
    try:
        if date.fromisoformat(value).isoformat() == value:
            return
    except (ValueError, TypeError):
        pass
    _fail("invalid_time")


def _interval(tx):
    """Half-open reported interval, compared only within one book day."""
    start = tx.get("at_us")
    precision = tx.get("precision", -2)
    if type(precision) is not int or not -2 <= precision <= 6:
        _fail("invalid_time", tx["id"])
    if precision == -2:
        if start is not None:
            _fail("invalid_time", tx["id"])
        return -float("inf"), float("inf")
    width = 60_000_000 if precision == -1 else 10 ** (6 - precision)
    if type(start) is not int or not -2**63 <= start <= _MAX_INTEGER or start % width:
        _fail("invalid_time", tx["id"])
    return start, start + width


def _before(parent, child, part):
    if parent["day"] < child["day"]:
        return
    if parent["day"] == child["day"]:
        a, b = _interval(parent)
        c, d = _interval(child)
        p, q = parent.get("day_order"), child.get("day_order")
        if d > a and (p < q if p and q else b <= c):
            return
    _fail("invalid_order", child["id"], part)


def _route(tx, kinds, roles):
    key, kind = tx["id"], tx["kind"]
    src, dst = tx.get("account_id"), tx.get("to_account_id")
    source = tx.get("work_source")
    if any(k is not None and (not _key(k) or k not in roles) for k in (src, dst)):
        _fail("route_mismatch", key)
    if source is not None and not _key(source):
        _fail("route_mismatch", key)
    if kinds & _WORK and (not source or not src):
        _fail("route_mismatch", key)
    if source and not kinds & _WORK and kind != "income" and not tx.get("original_id"):
        _fail("route_mismatch", key)
    if kinds == {"neutral"} and (tx.get("original_id") is not None or
                                (source and (kind != "income" or not src or roles[src] != "household"))):
        _fail("invalid_allocation", key)
    if kind == "transfer":
        if not src or not dst or src == dst:
            _fail("route_mismatch", key)
        if kinds == {"neutral"}:
            valid = roles[src] == roles[dst]
        elif kinds == {"return"}:
            valid = (roles[src], roles[dst]) == ("household", "work")
        else:
            valid = (roles[src], roles[dst]) == ("work", "household")
        if not valid:
            _fail("route_mismatch", key)
    elif dst is not None or (src and roles[src] != "household" and kinds != {"neutral"}):
        _fail("route_mismatch", key)
    if tx.get("original_id") is not None and (kind != "refund" or not _key(tx["original_id"])):
        _fail("invalid_reference", key)


def _check_part(tx, part):
    key, label, kind = tx["id"], part.get("part"), part.get("kind")
    for field in ("parent_tx", "parent_part"):
        if part.get(field) is not None and not _key(part[field]):
            _fail("invalid_reference", key, label)
    if not _key(label) or not _key(kind) or not _positive(part.get("cents")):
        _fail("invalid_allocation", key, label)
    member = part.get("member_id")
    if member is not None and (kind not in _CONTRIBUTION or not _key(member)):
        _fail("invalid_allocation", key, label)
    if member in ("untagged", "unassigned"):
        _fail("invalid_allocation", key, label)
    if kind == "deduct" and member is None:
        _fail("invalid_allocation", key, label)
    recognized = part.get("recognized_on")
    if recognized is not None:
        check_day(recognized)
        if kind != "expense" or recognized < tx["day"]:
            _fail("invalid_allocation", key, label)


def _parent(tx, part, txs, index):
    """The type graph terminates at custody, expense or deduct. No other edges."""
    key, label, kind = tx["id"], part["part"], part["kind"]
    parent, ref = part.get("parent_tx"), part.get("parent_part")
    refund = tx["kind"] == "refund"
    required = kind in ("pay", "return", "pay_refund") or (
        refund and (kind == "earned" or tx.get("original_id") is not None))
    if not required:
        if parent is not None or ref is not None:
            _fail("invalid_allocation", key, label)
        return None
    missing = "pay_not_found" if kind == "pay_refund" else "invalid_reference"
    if not _key(parent) or not _key(ref) or parent == key:
        _fail(missing, key, label)
    original = index.get((parent, ref))
    if not original or original["kind"] != _PARENT.get(kind):
        _fail(missing, key, label)
    upstream = txs[parent]
    if refund:
        if tx.get("original_id") != parent:
            _fail("invalid_reference", key, label)
        if tx.get("account_id") != upstream.get("account_id"):
            _fail("route_mismatch", key, label)
        if part.get("member_id") != original.get("member_id"):
            _fail("invalid_allocation", key, label)
    else:
        received = upstream.get("to_account_id") or upstream["account_id"]
        if received != tx["account_id"]:
            _fail("route_mismatch", key, label)
        if kind == "return":
            destination = upstream["account_id"] if upstream["kind"] == "transfer" else None
            if tx.get("to_account_id") != destination:
                _fail("route_mismatch", key, label)
    if (kind != "refund" or tx.get("work_source")) and tx.get("work_source") != upstream.get("work_source"):
        _fail("route_mismatch", key, label)
    _before(upstream, tx, label)
    return original


def _positions(txs, related):
    """Resolve confirmed order across all legs of each connected component.

    Pairwise checks alone miss contradictions through a date-only mixed
    payment, e.g. a timed personal refund before the timed custody receipt.
    No computed point is persisted or used as a transaction timestamp.
    """
    positions = {}
    for key in related:
        if key in positions:
            continue
        stack, days = [key], defaultdict(list)
        while stack:
            node = stack.pop()
            if node in positions:
                continue
            tx = txs[node]
            day, order = tx["day"], tx.get("day_order")
            start, end = _interval(tx)
            positions[node] = (day, start, 0)
            if order:
                days[day].append((order, node, start, end))
            stack.extend(related[node])
        for day, sequence in days.items():
            point, last = -float("inf"), 0
            for order, node, start, end in sorted(sequence):
                point = max(point, start)
                if order == last or point >= end:
                    _fail("invalid_order", node)
                positions[node] = (day, point, order)
                last = order
    return positions


def _check_capacity(root, events, positions):
    # Opposite signs with overlapping intervals require confirmed order on
    # both sides. Same-sign events commute. Sweep interval ends per book day.
    latest, unordered = {}, {}
    for tx, part, delta in sorted(events, key=lambda row: _interval(row[0])[0]):
        start, end = _interval(tx)
        day, debit = tx["day"], delta > 0
        conflicts = unordered if tx.get("day_order") else latest
        if start < conflicts.get((day, not debit), -float("inf")):
            _fail("invalid_order", tx["id"], part)
        key = day, debit
        latest[key] = max(end, latest.get(key, end))
        if not tx.get("day_order"):
            unordered[key] = max(end, unordered.get(key, end))

    used = 0
    for tx, part, delta in sorted(events, key=lambda row: positions[row[0]["id"]]):
        used += delta
        if not 0 <= used <= root["cents"]:
            _fail("settlement_exceeded", tx["id"], part)
    return used


def validate(snapshot):
    """Reject missing dependencies, invalid splits and impossible historical prefixes."""
    roles, archived = {}, set()
    for account in snapshot.get("accounts", ()):
        key = account.get("id")
        if not _key(key) or key in roles or account.get("role") not in ("household", "work"):
            _fail("invalid_reference")
        roles[key] = account["role"]
        if account.get("archived"):
            archived.add(key)
    txs, index, grouped = {}, {}, defaultdict(list)
    for tx in snapshot.get("transactions", ()):
        key = tx.get("id")
        if not _key(key) or key in txs:
            _fail("invalid_reference", key)
        if not _positive(tx.get("cents")):
            _fail("invalid_amount", key)
        check_day(tx.get("day"))
        _interval(tx)
        if tx.get("day_order") is not None and not _positive(tx["day_order"]):
            _fail("invalid_order", key)
        txs[key] = tx
    for part in snapshot.get("allocations", ()):
        key = part.get("tx_id")
        if not _key(key) or key not in txs:
            _fail("invalid_reference", key)
        _check_part(txs[key], part)
        identity = key, part["part"]
        if identity in index:
            _fail("invalid_allocation", *identity)
        index[identity] = part
        grouped[key].append(part)
    for key, tx in txs.items():
        parts = grouped[key]
        kinds = frozenset(p["kind"] for p in parts)
        kind, excluded = tx.get("kind"), tx.get("excluded_from_totals")
        if (not _key(kind) or not isinstance(excluded, int)
                or kinds not in _ALLOWED.get((kind, excluded), ())
                or sum(p["cents"] for p in parts) != tx["cents"]):
            _fail("invalid_allocation", key)
        _route(tx, kinds, roles)

    refunds, events, related = Counter(), defaultdict(list), defaultdict(set)
    for key, parts in grouped.items():
        tx, linked = txs[key], set()
        for part in parts:
            parent = _parent(tx, part, txs, index)
            if parent is None:
                continue
            ref = parent["tx_id"], parent["part"]
            if ref in linked:
                _fail("invalid_allocation", key, part["part"])
            linked.add(ref)
            related[key].add(parent["tx_id"])
            related[parent["tx_id"]].add(key)
            amount = part["cents"]
            if tx["kind"] == "refund":
                refunds[ref] += amount
                if refunds[ref] > parent["cents"]:
                    _fail("refund_exceeded", key, part["part"])
                if part["kind"] != "pay_refund":
                    continue
                ref = parent.get("parent_tx"), parent.get("parent_part")
                amount = -amount
            events[ref].append((tx, part["part"], amount))
    positions = _positions(txs, related)
    for ref, root in index.items():
        if root["kind"] != "custody":
            continue
        used = _check_capacity(root, events[ref], positions) if ref in events else 0
        # A payment refund reopens the original part. Keep both the receiving
        # account and any work account needed for a return available until closed.
        tx = txs[root["tx_id"]]
        if used < root["cents"] and (tx.get("account_id") in archived or tx.get("to_account_id") in archived):
            _fail("dependency_exists", *ref)


def category_parents(settings):
    """Read the explicit category tree only. Never guess a parent from a name."""
    if isinstance(settings, str):
        settings = json.loads(settings)
    categories = settings.get("categories", {})
    if isinstance(categories, list):
        categories = {c["name"]: c for c in categories if isinstance(c, dict)}
    parents = {}
    for key, item in categories.items():
        parent = item.get("parent") if isinstance(item, dict) else item
        if parent:
            parents[key] = parent
    for key in parents:
        category_path(key, parents)
    return parents


def category_path(category, parents):
    path = []
    while category:
        if category in path:
            _fail("invalid_reference")
        path.append(category)
        category = parents.get(category)
    return path


def member_bucket(part):
    if part["kind"] not in _CONTRIBUTION:
        return None
    work = part["kind"] in ("earned", "deduct") or (part["kind"] == "income" and part.get("work_source"))
    return part.get("member_id") or ("unassigned" if work else "untagged")


def _totals():
    return dict(income=0, expense=0, refund=0, net=0)


def contribution(part):
    """Household direction and signed cents, independent of the original cash leg."""
    value = -part["cents"] if part["kind"] == "deduct" else part["cents"]
    return _CONTRIBUTION[part["kind"]], value


def summarize(parts, parents, *, member_id=None, breakdown=False):
    """Summarize allocation rows joined to day, category and work_source."""
    totals, members, budgets = _totals(), {}, {}
    identities = {kind: set() for kind in ("income", "expense", "refund")}
    categories = {kind: Counter() for kind in identities}
    category_ids = {kind: defaultdict(set) for kind in identities}
    daily = defaultdict(_totals)
    daily_ids = defaultdict(lambda: {k: set() for k in identities})
    by_member = {}
    for part in parts:
        member = member_bucket(part)
        if not member or (member_id and member != member_id):
            continue
        kind, value = contribution(part)
        identities[kind].add(part["tx_id"])
        day = part.get("recognized_on") or part["day"]
        buckets = [totals]
        if breakdown:
            # A chart partitions spending. Only budget limits roll up to ancestors.
            label = part.get("category") or "未分类"
            categories[kind][label] += value
            category_ids[kind][label].add(part["tx_id"])
            daily_ids[day][kind].add(part["tx_id"])
            buckets.append(daily[day])
        if member not in members:
            members[member] = _totals()
            by_member[member] = {k: set() for k in identities}
        by_member[member][kind].add(part["tx_id"])
        for target in (*buckets, members[member]):
            target[kind] += value
            target["net"] += -value if kind == "expense" else value
        if kind == "expense":
            month = day[:7]
            spent = budgets.setdefault(month, {})
            for key in ["", *category_path(part.get("category"), parents)]:
                spent[key] = spent.get(key, 0) + value
    result = {
        "totals": totals, "members": members, "budgets": budgets,
        "counts": {k: len(ids) for k, ids in identities.items()},
        "member_counts": {m: {k: len(ids) for k, ids in groups.items()} for m, groups in by_member.items()},
    }
    if breakdown:
        result["daily"] = {day: {"totals": values, "counts": {k: len(ids) for k, ids in daily_ids[day].items()}}
                           for day, values in daily.items()}
        result["categories"] = {k: dict(v) for k, v in categories.items()}
        result["category_counts"] = {k: {label: len(ids) for label, ids in groups.items()}
                                     for k, groups in category_ids.items()}
    return result


def movements(tx):
    """Yield signed cash legs, even when every allocation is excluded."""
    if tx.get("account_id"):
        sign = 1 if tx["kind"] in ("income", "refund") else -1
        yield tx["account_id"], sign * tx["cents"]
    if tx.get("to_account_id"):
        yield tx["to_account_id"], tx["cents"]


def custody_open(amounts):
    return amounts["custody"] - amounts["pay"] - amounts["return"] + amounts["pay_refund"]


def effects(snapshot):
    """Return absolute effects of one closure. Subtract like keys before/after.

    balances are movements. Only owned includes confirmed or provisional opening
    balances. The empty budget category is the monthly gross total.
    """
    validate(snapshot)
    txs = {tx["id"]: tx for tx in snapshot.get("transactions", ())}
    balances, allocations = Counter(), Counter()
    for tx in txs.values():
        for key, delta in movements(tx):
            balances[key] += delta
    for part in snapshot.get("allocations", ()):
        allocations[part["kind"]] += part["cents"]
    pending = custody_open(allocations)
    household = sum(a.get("opening_cents", 0) + balances[a["id"]]
                    for a in snapshot.get("accounts", ()) if a["role"] == "household")
    meta = next(iter(snapshot.get("meta", ())), {})
    parents = category_parents(meta.get("settings", {}))

    def joined():
        for part in snapshot.get("allocations", ()):
            tx = txs[part["tx_id"]]
            yield dict(part, day=tx["day"], category=tx.get("category"), work_source=tx.get("work_source"))

    summary = summarize(joined(), parents)
    return {
        "balances": dict(balances), "allocations": dict(allocations),
        "stats": {**summary["totals"], "custody_open": pending, "owned": household - pending,
                  "members": summary["members"], "budgets": summary["budgets"]},
    }
