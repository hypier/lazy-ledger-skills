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
