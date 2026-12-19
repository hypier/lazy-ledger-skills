"""Verify prior v2 cash facts independently of any SQLite row or new allocation."""
from tools.v2_source import DIGEST, LEGACY_REFS, PROVIDERS, cents, require, text, timestamp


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


def versions(row, events, accounts, tz, former):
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
        valid = set(accounts) | {k for k, (start, end) in former.items() if start < revision < end}
        for field in changed:
            require(same(field, current.get(field), after.get(field)), "correction_chain", "control_mismatch")
            proof = after.get("field_evidence", {}).get(field, {})
            verify_edge(key, field, before.get(field), after.get(field), proof, valid)
            if field not in matched:
                verify_edge(key, field, before.get(field), after.get(field), row["field_evidence"][field], valid)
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


def object_key(value):
    """Hashable, type-preserving key for a full decoded JSON object."""
    if isinstance(value, dict):
        return tuple(sorted((k, object_key(v)) for k, v in value.items()))
    if isinstance(value, list):
        return (list, tuple(map(object_key, value)))
    return type(value), value


def historical_links(book, history, formats):
    """Match individual source objects across a bulk operation, never transaction amounts."""
    from collections import Counter, defaultdict
    from ledger_core.domain.sources import reference_value
    from ledger_core.services.imports import cell
    from tools.v2_evidence import original_amount

    live = {row["id"]: row for row in book["transactions"]}
    batches = {entry["file_hash"] for entry in book.get("imports", []) if entry.get("file_hash")}
    owners, added = defaultdict(list), defaultdict(list)
    for key, row in live.items():
        for item in row.get("sources", []):
            owners[object_key(item)].append(key)
    for key, events in history.items():
        for i, (_, _, change, event) in enumerate(events):
            before, after = change.get("before"), change.get("after")
            if not after:
                continue
            old = Counter(map(object_key, (before or {}).get("sources", [])))
            new = Counter(map(object_key, after.get("sources", [])))
            for token in (new - old).elements():
                added[event, token].append((key, i))

    def amount(item):
        return original_amount(item.get("raw", {}), item["provider"], formats.get(item.get("file_hash")))

    links, archived, unlocated, seen = [], {}, [], set()
    for deleted_id, events in history.items():
        rev, _, change, event = events[-1]
        deleted = change.get("before")
        if not deleted or "after" not in change or change["after"] is not None:
            continue
        if len(events) > 1:
            require(events[-2][2].get("after") == deleted, "historical_deletion", "control_mismatch")
        sources = deleted.get("sources", [])
        for item in sources:
            token = object_key(item)
            digest, line = item.get("file_hash"), item.get("row")
            candidates = added[event, token]
            independent = not candidates and not owners[token] and (digest not in batches or line is None)
            value = amount(item)
            require(deleted_id not in live and deleted["id"] == deleted_id
                    and token not in seen and (value == cents(deleted["amount"]) or independent and value is None),
                    "historical_link", "control_mismatch")
            seen.add(token)
            if not owners[token] and not candidates:
                raw = item.get("raw", {})
                provider = item["provider"]
                require(provider in PROVIDERS and raw.get("provider", provider) == provider
                        and (not raw.get("currency") or raw["currency"] == book["currency"]), "source_provider")
                identity = reference_value(cell(raw, "id") or raw.get("transaction_id"))
                require(not identity or identity == item.get("transaction_id"),
                        "historical_deletion", "control_mismatch")
                origin([deleted], item, value, raw)
                require((digest is None or isinstance(digest, str) and DIGEST.fullmatch(digest))
                        and (line is None or digest and type(line) is int and line > 0),
                        "row_reference", "invalid_reference")
                if line is None:
                    unlocated.append((deleted, item))
                    continue
                require((digest, line) not in archived, "historical_deletion", "control_mismatch")
                archived[digest, line] = (deleted, item)
                continue
            require(len(candidates) == 1 and owners[token] == [candidates[0][0]],
                    "historical_link", "control_mismatch")
            key, pos = candidates[0]
            trail, current = history[key], live[key]
            update = trail[pos][2]
            before, after = update.get("before"), update["after"]
            # Notes and maintenance timestamps do not move money. Every
            # other field (including exclusions and links) must be stable.
            def facts(row):
                return {k: v for k, v in row.items() if k not in ("sources", "note", "updated_at")}

            require(before and before["id"] == key and facts(before) == facts(after)
                    and item not in before.get("sources", []) and deleted["type"] == before["type"]
                    and cents(before["amount"]) == cents(current["amount"]),
                    "historical_link", "control_mismatch")
            previous = before.get("sources", [])
            require(not (Counter(map(object_key, previous)) - Counter(map(object_key, after["sources"])))
                    and any(e in current["sources"] and e.get("transaction_id") and e.get("file_hash") != digest
                            and amount(e) == cents(current["amount"]) for e in previous),
                    "historical_link", "control_mismatch")
            prior, last = after, rev
            for revision, _, change, _ in trail[pos + 1:]:
                require(last < revision and change["before"] == prior and change.get("after")
                        and change["after"]["id"] == key, "historical_link", "control_mismatch")
                prior, last = change["after"], revision
            require(prior == current, "historical_link", "control_mismatch")
            links.append((key, item, deleted, rev))
        # Some v2 receipts have only a top-level payment number. Never
        # manufacture a file or line, or re-archive an already linked source.
        for field, provider in LEGACY_REFS.items():
            ref = reference_value(deleted.get(field))
            if ref and not any(item["provider"] == provider and item.get("transaction_id") == ref for item in sources):
                require(deleted_id not in live and deleted["id"] == deleted_id and text(deleted[field]) == ref,
                        "historical_deletion", "control_mismatch")
                unlocated.append((deleted, dict(provider=provider, transaction_id=ref)))
    return links, archived, unlocated
