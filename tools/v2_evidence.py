"""Source-side statement controls. Only called inside the pinned v2 context."""
from collections import Counter
import re

from tools.v2_corrections import origin
from tools.v2_fees import verify_fee
from tools.v2_source import DIGEST, OBSERVED, Rejected, cents, checked_input, day, read_verified, require, timestamp


def numeric_cell(value):
    return cents(re.sub(r"[¥￥,\s]", "", str(value)), signed=True)


def magnitude(n, kind, provider, convention):
    if convention is None:
        require(n > 0, "statement_sign", "invalid_amount")
        return n
    require(set(convention) == {"provider", "negative"} and provider == convention["provider"]
            and convention["negative"] in ("income", "expense") and kind in ("income", "expense", "refund"),
            "amount_format")
    negative = ("income" if kind == "refund" else kind) == convention["negative"]
    require(n != 0 and (n < 0) == negative, "statement_sign", "invalid_amount")
    return -n if negative else n


def original_amount(raw, provider=None, convention=None):
    from ledger_core.services.imports import cell

    if "支出金额" in raw or "收入金额" in raw:
        debit, credit = (numeric_cell(raw.get(k) or "0") for k in ("支出金额", "收入金额"))
        require(debit >= 0 and credit >= 0 and (debit > 0) != (credit > 0), "statement_amount")
        return debit + credit
    value = cell(raw, "amount")
    return magnitude(numeric_cell(value), direction(raw), provider, convention) if value else None


def source_rows(book, errors, history, formats):
    """Reserve a physical row once. A second owner requires a proven fee split."""
    batches = {e["file_hash"]: e for e in book.get("imports", []) if e.get("file_hash")}
    groups = {}
    for row in book["transactions"]:
        for item in row.get("sources", []):
            if item.get("row") is None:
                continue
            key = item.get("file_hash"), item["row"]
            if not (isinstance(key[0], str) and DIGEST.fullmatch(key[0]) and type(key[1]) is int and key[1] > 0):
                errors["row_reference"] += 1
                continue
            group = groups.setdefault(key, [])
            if (row, item) not in group:
                group.append((row, item))
    index, fees = {}, {}
    for key, group in groups.items():
        if len(group) == 1:
            index[key] = group[0]
            continue
        main = [pair for pair in group if pair[1]["provider"] != "derived"]
        derived = [pair for pair in group if pair[1]["provider"] == "derived"]
        if len(main) != 1 or len(derived) != 1:
            errors["row_owner"] += 1
            continue
        try:
            with checked_input():
                fees[key] = verify_fee(*main[0], *derived[0], batches.get(key[0]), history, formats, original_amount)
                index[key] = main[0]
        except Rejected as exc:
            errors[exc.args[1]["check"]] += 1
    return index, fees


def parsed_lines(path, entry, currency):
    """Use the original parser on hash-bound bytes. It must not open a supplied filename."""
    from ledger_core.services.imports import parse_file
    digest = entry["file_hash"]
    raw = read_verified(path / "statements" / digest, digest, "statement")
    parsed = parse_file(raw, provider=entry["provider"], currency=currency)
    require(not parsed["errors"] and parsed["declared_count"] in (None, entry["count"])
            and len(parsed["rows"]) == entry["count"], "statement_count", "control_mismatch")
    result = {}
    totals = Counter()
    for item in parsed["rows"]:
        require(item["state"] in ("ready", "excluded"), "statement_review")
        candidate = item["candidate"]
        require(candidate["currency"] == currency, "statement_currency")
        if item["state"] != "excluded":
            totals[item["source_type"]] += cents(str(candidate["amount"]))
        result[item["line"]] = item
    require(all(totals[k] == cents(str(v), signed=True) for k, v in parsed["declared_totals"].items()),
            "statement_total", "control_mismatch")
    return result


def direction(raw):
    from ledger_core.services.imports import cell
    if "支出金额" in raw or "收入金额" in raw:
        original_amount(raw)
        return "expense" if numeric_cell(raw.get("支出金额") or "0") else "income"
    if "退款成功" in cell(raw, "status") and cell(raw, "direction") not in ("支出", "消费", "expense"):
        return "refund"
    return {"消费": "expense", "支出": "expense", "收入": "income", "退款": "refund", "还款": "transfer",
            "expense": "expense", "income": "income", "refund": "refund", "transfer": "transfer"}.get(
                cell(raw, "direction"))


def reconcile(entry, index, parsed, decisions, convention, links):
    """Reconstruct missing fields only from the same line, never infer disposition from count."""
    from ledger_core.services.imports import cell
    digest, provider = entry["file_hash"], entry["provider"]
    require(not ("reconciliation" in entry and "dispositions" in entry), "duplicate_dispositions")
    rows = entry.get("reconciliation", entry.get("dispositions"))
    if rows is None:
        require(decisions is not None and all({"line", "state"} <= r.keys() <= {"line", "state", "id"}
                                               for r in decisions), "statement_dispositions")
        rows = decisions
    else:
        require(decisions is None, "duplicate_dispositions")
    require(isinstance(rows, list) and rows and len(rows) == entry["count"], "statement_dispositions")
    result = []
    for item in rows:
        item = dict(item)
        for name, alias in (("line", "row"), ("source_id", "transaction_id")):
            if alias in item:
                require(item.setdefault(name, item[alias]) == item[alias], "statement_alias")
        require("line" in item and "state" in item, "statement_dispositions")
        line = item["line"]
        if convention and "amount" in item and cents(item["amount"], signed=True) < 0:
            n = magnitude(cents(item["amount"], signed=True), item.get("source_type"), provider, convention)
            item = dict(item, amount=f"{n // 100}.{n % 100:02d}")
        row, evidence = index.get((digest, line), (None, {}))
        raw = evidence.get("raw", {})
        facts = {}
        if parsed is not None:
            require(line in parsed, "statement_line")
            original = parsed[line]
            candidate = original["candidate"]
            file_row, = candidate["sources"]
            require((original["state"] == "excluded") == (item["state"] == "excluded")
                    and (not raw or raw == file_row["raw"]), "statement_origin", "control_mismatch")
            facts.update(amount=str(candidate["amount"]), source_type=original["source_type"],
                         type=candidate["type"], source_id=file_row["transaction_id"])
            raw = file_row["raw"]
        if row:
            owner = item.get("id", row["id"])
            linked = any(owner == removed["id"] and key == row["id"] and source == evidence
                         for key, source, removed, _ in links)
            require((owner == row["id"] or linked)
                    and evidence["provider"] == provider,
                    "statement_owner", "control_mismatch")
            require(evidence.get("transaction_id") == facts.get("source_id", evidence.get("transaction_id")),
                    "statement_reference", "control_mismatch")
            facts["source_id"] = evidence.get("transaction_id")
        if raw:
            cancelled = any(word in cell(raw, "status") for word in
                            ("交易关闭", "已关闭", "交易失败", "已撤销", "交易取消", "已取消"))
            require(not cancelled or item["state"] == "excluded", "statement_status", "control_mismatch")
            amount = original_amount(raw, provider, convention)
            if amount is not None:
                facts["amount"] = f"{amount // 100}.{amount % 100:02d}"
            kind = direction(raw)
            if kind:
                facts["source_type"] = kind
                if "type" not in item and "type" not in facts:
                    from ledger_core.domain.sources import transfer_hint
                    hint = transfer_hint(" ".join((cell(raw, "note"), cell(raw, "merchant"), raw.get("交易类型") or "")))
                    if hint and kind in ("income", "expense"):
                        facts["type"] = "transfer"
            date = cell(raw, "date").replace("/", "-")
            if date:
                facts["day"] = day(date[:10])
        for field in item.keys() & facts.keys():
            value, old = item[field], facts[field]
            require((cents(value) == cents(old) if field == "amount" else value == old),
                    "statement_origin", "control_mismatch")
        record = dict(facts, **item)
        require({"amount", "type", "source_type", "day", "source_id"} <= record.keys(), "statement_evidence")
        if record["state"] != "excluded":
            require(row is not None or (provider not in ("normalized", "csv") and
                    record["state"] == "existing" and record["source_id"]), "row_owner", "control_mismatch")
        else:
            require(not record.get("id") and row is None, "excluded_row", "control_mismatch")
        result.append(record)
    return dict(entry, reconciliation=result)


def statements(book, facts, snapshot, root, history, links, archived, unlocated):
    errors = Counter()
    formats = facts.get("amount_formats", {})
    index, fees = source_rows(book, errors, history, formats)
    for locator, pair in archived.items():
        require(locator not in index, "row_owner", "control_mismatch")
        index[locator] = pair
    require(formats.keys() <= {s.get("file_hash") for r in book["transactions"] for s in r.get("sources", [])}
            | {digest for digest, _ in archived} | {item.get("file_hash") for _, item in unlocated},
            "amount_format")
    supplied = snapshot.get("statement_sha256", [])
    entries = [e for e in book.get("imports", []) if e.get("provider") not in OBSERVED]
    hashes = {e.get("file_hash") for e in entries}
    decisions = facts.get("statements", {})
    require(isinstance(supplied, list) and len(set(supplied)) == len(supplied)
            and set(supplied) | decisions.keys() <= hashes, "statement_target")
    controls = []
    for entry in entries:
        try:
            require({"file_hash", "provider", "count", "coverage", "source_total"} <= entry.keys()
                    and DIGEST.fullmatch(entry["file_hash"]), "statement_controls")
            digest = entry["file_hash"]
            parsed = parsed_lines(root, entry, book["currency"]) if digest in supplied else None
            controls.append(reconcile(entry, index, parsed, decisions.get(digest), formats.get(digest), links))
        except Rejected as exc:
            errors[exc.args[1]["check"]] += 1
    coverage = dict(batches=len(entries), complete=len(controls), located_rows=len(index),
                    original_files=len(supplied), transactions=len(book["transactions"]))
    return controls, coverage, errors, fees


def time_matches(saved, result, tz):
    day, us, precision = timestamp(saved, tz)
    if result[1] is None:
        return result[0] == day and (us is None or saved[11:19] in ("00:00:00", "12:00:00"))
    return result[1] == us or (precision == 0 and result[2] > 0 and result[1] // 1000000 == us // 1000000)


def raw_evidence(row, tz, history, formats, targets, fees, links):
    """Return only original event times and explicit internal refund links.

    A bank posting may occur later. It cannot establish the payment instant.
    """
    from ledger_core.services.imports import cell
    from ledger_core.domain.sources import reference_value
    times, parents = {}, set()
    platform = row.get("payment_channel") in ("wechat", "alipay") or any(
        item["provider"] in ("wechat", "alipay") for item in row.get("sources", []))
    for item in row.get("sources", []):
        raw = item.get("raw", {})
        if not raw:
            continue
        provider = item["provider"]
        identity = reference_value(cell(raw, "id") or raw.get("transaction_id"))
        require(not identity or identity == item.get("transaction_id"), "source_id", "invalid_reference")
        require(raw.get("provider", provider) == provider and
                (not raw.get("currency") or raw["currency"] == row.get("currency")), "source_provider")
        digest = item.get("file_hash")
        amount = original_amount(raw, provider, formats.get(digest))
        split = fees.get((digest, item.get("row")))
        if split:
            require(row["id"] == split["main_id"] and amount == split["total"], "fee_total")
            amount = split["principal"]
        attached = [deleted for key, extra, deleted, _ in links if key == row["id"] and extra == item]
        require(len(attached) <= 1, "historical_link", "control_mismatch")
        previous = origin(attached or history, item, amount, raw)
        if previous is not history[0] and item.get("row") is not None:
            targets[digest, item["row"]] = previous
        if attached:
            continue  # the old record owns its own time and relationships
        if row["type"] == "refund":
            parents.update(parent for parent in (raw.get("related_transaction_id"), raw.get("original_id")) if parent)
        value = cell(raw, "date").replace("/", "-")
        if not value or (platform and provider in ("credit", "bank")):
            continue
        if amount is None:
            continue
        require(all(not zone or zone == tz.key for zone in (raw.get("source_tz"), item.get("source_tz"),
                                                           row.get("source_tz"))), "source_timezone")
        if raw.get("date_only") not in (None, ""):
            flag = str(raw["date_only"]).lower()
            require(flag in ("true", "false", "1", "0") and (flag in ("true", "1")) == (len(value) == 10),
                    "time_precision")
        result = timestamp(value, tz)
        if history[0].get("field_evidence", {}).get("occurred_at", {}).get("kind") == "correction":
            if not time_matches(row["occurred_at"], result, tz):
                require(any(item in old.get("sources", []) and time_matches(old["occurred_at"], result, tz)
                            for old in history[1:]), "source_time_conflict", "control_mismatch")
                continue
        times[result] = value
    require(len(times) <= 1, "source_time_conflict")
    require(len(parents) <= 1, "refund_conflict")
    return next(iter(times.values()), None), next(iter(parents), None)
