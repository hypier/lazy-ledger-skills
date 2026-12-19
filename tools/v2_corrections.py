"""Verify prior v2 cash facts independently of any SQLite row or new allocation."""
from tools.v2_source import cents, require, timestamp


FIELDS = ("account_id", "to_account_id", "amount", "type", "occurred_at")


def same(field, left, right):
    if field == "amount":
        return cents(left) == cents(right)
    return left == right


def verify_edge(key, field, previous, current, proof, accounts):
    """Check the mark_corrections record on the *after* image of this exact edge."""
    require(proof.get("kind") == "correction" and proof.get("field", field) == field
            and proof.get("transaction_id", key) == key and proof.get("evidence")
            and "previous_value" in proof and "value" in proof
            and same(field, previous, proof["previous_value"]) and same(field, current, proof["value"]),
            "correction_edge", "control_mismatch")
    if field in ("account_id", "to_account_id"):
        require(all(v is None or v in accounts for v in (previous, current)), "correction_account",
                "invalid_reference")


def versions(row, events, accounts, tz):
    """Walk recorded updates backwards. Disconnected historical values are never a whitelist."""
    key = row["id"]
    current = row
    history = [row]
    last_revision = last_time = None
    fields = {k for k in FIELDS if row.get("field_evidence", {}).get(k, {}).get("kind") == "correction"}
    if not fields:
        return history
    matched = set()
    for revision, at, change, _ in reversed(events):
        before, after = change.get("before"), change.get("after")
        if before is None or after is None:
            break
        changed = {k for k in fields if not same(k, before.get(k), after.get(k))}
        if not changed:
            continue
        require(before["id"] == after["id"] == key and (last_revision is None or revision < last_revision),
                "correction_order", "control_mismatch")
        last_revision = revision
        if at is not None:
            instant = timestamp(at, tz)[1]
            require(instant is not None and (last_time is None or instant <= last_time),
                    "correction_order", "control_mismatch")
            last_time = instant
        for field in changed:
            require(same(field, current.get(field), after.get(field)), "correction_chain", "control_mismatch")
            proof = after.get("field_evidence", {}).get(field, {})
            verify_edge(key, field, before.get(field), after.get(field), proof, accounts)
            if field not in matched:
                verify_edge(key, field, before.get(field), after.get(field), row["field_evidence"][field], accounts)
            matched.add(field)
        current = dict(current, **{k: before.get(k) for k in changed})
        if "sources" in before:
            current["sources"] = before["sources"]
        history.append(current)
    if not matched and not events:
        # Portable documents can retain only the final correction. That
        # proves precisely one edge, never any earlier value.
        previous = dict(row)
        for field in fields:
            proof = row["field_evidence"][field]
            value = proof.get("previous_value")
            verify_edge(key, field, value, row.get(field), proof, accounts)
            previous[field] = value
        history.append(previous)
    else:
        require(matched == fields, "correction_chain", "control_mismatch")
    return history


def origin(history, evidence, amount, raw):
    """Select one coherent source image for the evidence, not values from different revisions."""
    candidates = [r for r in history if evidence in r.get("sources", [])]
    if amount is not None:
        candidates = [r for r in candidates if cents(r["amount"]) == amount]
        require(candidates, "statement_amount", "control_mismatch")
    for field in ("account_id", "to_account_id"):
        if raw.get(field):
            candidates = [r for r in candidates if r.get(field) == raw[field]]
    require(candidates, "source_account", "control_mismatch")
    return candidates[0]


def historical_links(book, history, formats):
    """Prove an already completed evidence-only move. Never join current cash rows."""
    from tools.v2_evidence import original_amount
    live = {row["id"]: row for row in book["transactions"]}
    removed = {}
    for key, events in history.items():
        for revision, _, change, event in events:
            if change.get("before") and "after" in change and change["after"] is None:
                removed.setdefault(event, []).append((key, change["before"]))
    result = {}
    for key, current in live.items():
        events = history.get(key, [])
        for i, (rev, _, update, event) in enumerate(events):
            before, after = update.get("before"), update.get("after")
            if not (event in removed and before and after and len(removed[event]) == 1):
                continue
            deleted_id, deleted = removed[event][0]
            if deleted_id in live or history[deleted_id][-1][3] != event or deleted.get("id") != deleted_id:
                continue
            previous, linked = before.get("sources", []), after.get("sources", [])
            if len(linked) != len(previous) + 1 or not previous:
                continue
            additions = [e for e in linked if e not in previous and e in deleted.get("sources", [])]
            if len(additions) != 1 or additions[0] not in current.get("sources", []):
                continue
            extra = additions[0]
            amount = original_amount(extra.get("raw", {}), extra["provider"], formats.get(extra.get("file_hash")))
            if amount is None or amount == cents(current["amount"]):
                continue
            require(before["id"] == key and after == dict(before, sources=linked)
                    and [e for e in linked if e != extra] == previous
                    and deleted["sources"].count(extra) == 1 and amount == cents(deleted["amount"])
                    and deleted["type"] == current["type"] and cents(before["amount"]) == cents(current["amount"]),
                    "historical_link", "control_mismatch")
            prior, last = after, rev
            for revision, _, change, _ in events[i + 1:]:
                require(last < revision and change["before"] == prior and change.get("after")
                        and change["after"]["id"] == key, "historical_link", "control_mismatch")
                prior, last = change["after"], revision
            require(prior == current and current["sources"].count(extra) == 1
                    and any(e in current["sources"] and e.get("transaction_id")
                            and e.get("file_hash") != extra.get("file_hash")
                            and original_amount(e.get("raw", {}), e["provider"], formats.get(e.get("file_hash")))
                            == cents(current["amount"]) for e in previous),
                    "historical_link", "control_mismatch")
            require(not any(extra in row.get("sources", []) for owner, row in live.items() if owner != key)
                    and deleted_id not in result, "historical_link", "control_mismatch")
            result[deleted_id] = (key, extra, deleted, rev)
    return result
