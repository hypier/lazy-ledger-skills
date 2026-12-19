"""Offline reader for a pinned v2 document and its separately sealed evidence.

Never use repository.load here. Even a legacy read-only load can lock or
recover the source. No path in a JSON document is interpreted as a filename.
"""
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from tools.v2_audit import native_baseline
from tools.v2_baseline import BASE
from tools.v2_corrections import historical_links, same, versions
from tools.v2_evidence import direction, raw_evidence, statements
from tools.v2_source import (DIGEST, OBSERVED, TIMESTAMP, Rejected, Source, canonical, cents, checked_input, day,
                             decode, evidence_time, flag, read_package, read_verified, refs, require, text, timestamp,
                             validate_book)


def absent(path):
    # Do not treat a missing permission, unreadable file or dangling link as absence.
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def companions(folder, snapshot, profile, runtime):
    require(absent(folder) or folder.is_dir() and folder.resolve() == folder, "runtime_directory", "unsafe_path")
    require(absent(folder / "pending.json"), "pending")
    document = folder / "user-profile.md"
    if snapshot["profile_sha256"] is None:
        require(absent(document), "profile_present", "control_mismatch")
        settings = profile.empty_profile()
    else:
        raw = read_verified(document, snapshot["profile_sha256"], "profile")
        markdown = raw.decode("utf-8").replace("\r\n", "\n")
        blocks = profile.BLOCK.findall(markdown)
        require(len(blocks) == markdown.count(profile.START) == markdown.count(profile.END) == 1, "profile_block")
        settings = profile.validate(decode(blocks[0]))
    config = folder / "runtime.json"
    if snapshot["runtime_sha256"] is None:
        require(absent(config), "runtime_present", "control_mismatch")
        capabilities = runtime.initial(2)
    else:
        raw = read_verified(config, snapshot["runtime_sha256"], "runtime")
        capabilities = runtime.validate(decode(raw.decode("utf-8")), 2)
    return settings, capabilities


def archived_sources(book, facts, archived, unlocated):
    """A deleted card number is only authoritative in an explicitly confirmed issuer domain."""
    from ledger_core.domain.sources import reference_value

    domains = facts.get("issuer_domains", {})
    live = {row["id"] for row in book["transactions"]}
    batches = {item["file_hash"]: item for item in book.get("imports", []) if item.get("file_hash")}
    result, used = [], {}
    for deleted, extra in [*archived.values(), *unlocated]:
        digest, line = extra.get("file_hash"), extra.get("row")
        key, provider = deleted["id"], extra["provider"]
        ref = extra.get("transaction_id")
        require(ref is None or isinstance(ref, str), "historical_deletion", "invalid_reference")
        ref = reference_value(ref)
        if provider in ("bank", "credit"):
            raw_ref = extra.get("raw", {}).get(provider + "_statement_ref")
            require(raw_ref is None or isinstance(raw_ref, str), "historical_deletion", "invalid_reference")
            raw_ref = reference_value(raw_ref)
            require(not raw_ref or not ref or ref == raw_ref, "historical_deletion", "control_mismatch")
            ref = ref or raw_ref
        row = dict(deleted_id=key, file_hash=digest, row=line, provider=provider,
                   transaction_id=ref or None, original_cents=cents(deleted["amount"]))
        if digest not in batches or line is None:
            row["unbatched"] = True
        used.setdefault(key, set())
        if provider in ("bank", "credit") and provider in domains.get(key, {}):
            issuer = text(domains[key][provider])
            require(re.fullmatch(r"[^/\s]+", issuer) and all(item.get("issuer") in (None, issuer)
                    for item in (deleted, extra, extra.get("raw", {}), batches.get(digest, {}))),
                    "issuer", "invalid_reference")
            used[key].add(provider)
            row["issuer"] = issuer
        result.append(row)
    for key in domains.keys() - live:
        require(key in used, "confirmation_target")
        require(used[key] and used[key] == domains[key].keys(), "issuer_target", "invalid_reference")
    return result


def read_source(path, sha256, old, *, manifest=None, manifest_sha256=None):
    if manifest is None and manifest_sha256 is None:
        return Source(read_package(path, sha256), sha256, old)
    require(manifest is not None and manifest_sha256 is not None, "native_manifest_required")
    sealed = decode(read_verified(manifest, manifest_sha256, "manifest").decode("utf-8"))
    require(set(sealed) == {"version", "snapshot", "book_id", "tz", "confirmed"}
            and type(sealed["version"]) is int and sealed["version"] == 1, "native_manifest")
    snapshot = sealed["snapshot"]
    required = {"source_commit", "ledger_id", "revision", "ledger_sha256", "profile_sha256", "runtime_sha256"}
    require(snapshot.keys() - {"statement_sha256"} == required
            and snapshot["source_commit"] == BASE and snapshot["ledger_sha256"] == sha256
            and type(snapshot["revision"]) is int, "snapshot", "control_mismatch")
    book = decode(read_verified(path, sha256, "ledger").decode("utf-8"))
    require("format" not in book and book.get("ledger_id") == snapshot["ledger_id"]
            and book.get("revision") == snapshot["revision"], "source_identity", "control_mismatch")

    profile, runtime = old[3:]
    folder = profile.runtime_dir(Path(path))
    settings, capabilities = companions(folder, snapshot, profile, runtime)
    history = {}
    changes = book.get("changes")
    if isinstance(changes, dict):
        require(changes.get("storage") == "sha256-json-v1" and isinstance(changes.get("files"), list),
                "history_manifest")
        for key in changes["files"]:
            require(DIGEST.fullmatch(key) and key not in history, "history_manifest")
            history[key] = read_verified(folder / "change-history" / (key + ".json"), key, "history").decode("utf-8")
    validate_book(book, sealed["book_id"], history, native=True)
    facts = literal_facts(book, settings, sealed["confirmed"])
    validate_facts(book, facts)
    aliases, revisions, former = history_evidence(book, history, facts)
    original = native_baseline(book, settings, old)
    links, archived, unlocated = historical_links(book, revisions, facts.get("amount_formats", {}))
    deletions = archived_sources(book, facts, archived, unlocated)
    controls, coverage, errors, fees = statements(book, facts, snapshot, Path(manifest).parent,
                                                  revisions, links, archived, unlocated)
    coverage["derived_fees"] = len(fees)
    tz = ZoneInfo(text(sealed["tz"]))
    prepared, supplementary, historical = [], [], {}
    for i, row in enumerate(book["transactions"], 1):
        try:
            with checked_input():
                trail = versions(row, revisions.get(row["id"], []), facts["accounts"], tz, former)
                item = native_row(dict(row), facts, tz, i, book["currency"], supplementary, trail, historical, fees, links)
                evidence_time(item, facts["rows"].get(item["id"], {}), tz)
                prepared.append(item)
        except Rejected as exc:
            errors[exc.args[1]["check"]] += 1
    try:
        with checked_input():
            balances = observations(book, facts, tz)
    except Rejected as exc:
        errors[exc.args[1]["check"]] += 1
    coverage["rows_with_evidence"] = len(prepared)
    if errors:
        check = next(iter(errors)) if len(errors) == 1 else "evidence"
        code = "invalid_reference" if check in ("issuer", "issuer_target", "import_reference") else "control_mismatch"
        raise Rejected(check, code, checks=dict(errors), coverage=coverage)
    source = NativeSource(dict(book_id=sealed["book_id"], tz=sealed["tz"], ledger=book, aliases=aliases,
                               profile=settings, runtime=capabilities, confirmed=facts, statements=controls,
                               prepared=prepared, observations=balances, historical=historical, fees=fees,
                               archived=archived), sha256, old)
    coverage["historical_lines"] = len(historical)
    coverage["historical_links"] = len(links)
    source.receipt["historical_links"] = []
    coverage["historical_deletions"] = len(deletions)
    if independent := sum(bool(item.get("unbatched")) for item in deletions):
        coverage["unbatched_deletions"] = independent
    source.receipt["historical_deletions"] = deletions
    for key, extra, deleted, revision in links:
        deleted_id = deleted["id"]
        require(key not in facts.get("merge", {}) and
                source.receipt["id_map"].setdefault(deleted_id, key) == key, "historical_link", "control_mismatch")
        source.receipt["historical_links"].append(dict(deleted_id=deleted_id, survivor=key, revision=revision,
            original_cents=cents(deleted["amount"]), retained_cents=cents(source.rows[key]["amount"]),
            provider=extra["provider"], file_hash=extra.get("file_hash"), row=extra.get("row"),
            transaction_id=extra.get("transaction_id")))
    source.receipt.update(original_v2=original, snapshot=dict(snapshot, manifest_sha256=manifest_sha256),
                          coverage=coverage, supplementary=supplementary, derived_fees=list(fees.values()))
    validate_statements(source)
    return source


class NativeSource(Source):
    def source_row(self, original, index):
        return self.pkg["prepared"][index - 1]

    def account(self, row, field="account"):
        name = row.get(field)
        if name and name in self.pkg["aliases"]:
            key = self.pkg["aliases"][name]
            require(row.get(field + "_id") in (None, key), "account_alias", "invalid_reference")
            return key
        return super().account(row, field)

    def observations(self):
        return self.pkg["observations"]


def history_evidence(book, history, facts):
    """Read verified account renames and collect transaction changes by stable ID."""
    revisions = {}
    events = (decode(history[k]) for k in book["changes"]["files"]) if history else book.get("changes", [])
    names = {}
    ids = {a["id"] for a in book["accounts"]}
    for account in book["accounts"]:
        names.setdefault(account["name"], set()).add(account["id"])
    aliases = dict(facts.get("account_aliases", {}))
    past = {}
    for ordinal, event in enumerate(events):
        require(event.get("ledger_id", book["ledger_id"]) == book["ledger_id"]
                and type(event["revision"]) is int and 0 <= event["revision"] <= book["revision"]
                and isinstance(event["changes"], list), "history_binding", "control_mismatch")
        for change in event["changes"]:
            if change.get("collection") == "transactions":
                revisions.setdefault(change["id"], []).append((event["revision"], event.get("at"), change, ordinal))
            if change.get("collection") != "accounts":
                continue
            if change["id"] not in ids:
                past.setdefault(change["id"], []).append((event["revision"], change))
            if not change.get("before") or not change.get("after"):
                continue
            before, after = change["before"], change["after"]
            key = change["id"]
            require(before["id"] == after["id"] == key, "history_binding", "control_mismatch")
            if key in ids and before["name"] != after["name"]:
                require(aliases.setdefault(before["name"], key) == key, "account_alias", "invalid_reference")
    for name, key in aliases.items():
        require(text(name) and key in ids and names.get(name, {key}) == {key}, "account_alias", "invalid_reference")
    # A frozen v2 save emits one before/after pair per collection and ID.
    # Shard order carries no temporal meaning after a history import.
    for trail in revisions.values():
        trail.sort(key=lambda entry: entry[0])
        require(len({entry[0] for entry in trail}) == len(trail), "correction_order", "control_mismatch")
    former = {}
    for key, changes in past.items():
        changes.sort(key=lambda entry: entry[0])
        prior = changes[0][1]["before"]
        start = -1 if prior else changes[0][0]
        for i, (revision, change) in enumerate(changes):
            require(change["before"] == prior and (not i or prior and revision > changes[i - 1][0])
                    and all(image is None or image["id"] == key for image in (prior, change["after"])),
                    "correction_account", "invalid_reference")
            prior = change["after"]
        if prior is None and changes[-1][1]["before"]:
            former[key] = start, changes[-1][0]
    return aliases, revisions, former


def literal_facts(book, profile, confirmed):
    """Preserve existing labels verbatim. Do not infer ownership from an account name."""
    require(isinstance(confirmed, dict), "confirmation_fields")
    facts = dict(confirmed)
    for field in ("member_ids", "rows", "work_sources"):
        facts.setdefault(field, {})
    members = dict(facts.get("members", {}))
    aliases = facts["member_ids"]

    def retain(label):
        if label is not None and label not in aliases and label not in members:
            require(label not in members.values(), "member_mapping", "invalid_reference")
            members[text(label)] = label

    for row in book["transactions"]:
        retain(row.get("x_member"))
        for part in row.get("splits", []):
            if part.get("member_id") != "未分配":
                retain(part.get("member_id"))
    for rule in profile.get("reporting", {}).get("income_adjustments", []):
        retain(rule.get("member"))
    declared = facts.get("accounts")
    if declared is not None:
        require(isinstance(declared, dict) and declared.keys() == {a["id"] for a in book["accounts"]},
                "account_confirmation")
    accounts = {}
    for a in book["accounts"]:
        item = {} if declared is None else dict(declared[a["id"]])
        item.setdefault("role", a.get("role", "household"))
        owner = a.get("owner_id") or a.get("owner")
        if owner is not None:
            retain(owner)
        item.setdefault("owner_id", aliases.get(owner, owner))
        # x_member is a custom label. Only a declared account owner gives it
        # ownership meaning. Never derive ownership from a transaction label.
        label = a.get("x_member")
        if label is not None:
            text(label)
            matches = [k for k, name in members.items() if name == label or k == label]
            require(len(matches) <= 1, "owner_ambiguous", "invalid_reference")
            if item["owner_id"] is not None:
                identity = aliases.get(label, matches[0] if matches else label)
                require(identity == item["owner_id"], "owner", "control_mismatch")
        accounts[a["id"]] = item
    return dict(facts, members=members, accounts=accounts)


def validate_facts(book, facts):
    required = {"accounts", "members", "member_ids", "rows", "work_sources"}
    require(isinstance(facts, dict) and required <= facts.keys() <= required | {
        "changes", "scopes", "issuer_domains", "merge", "preferences", "original_ids", "observations",
        "account_aliases", "statements", "amount_formats"
    } and all(isinstance(facts[k], dict) for k in facts.keys() - {"changes", "preferences"}), "confirmation_fields")
    if "preferences" in facts:
        flag(facts["preferences"])
    corrections = facts.get("changes", [])
    require(isinstance(corrections, list) and len(set(corrections)) == len(corrections), "corrections")
    for label, member in facts["member_ids"].items():
        known = [key for key, name in facts["members"].items() if name == label]
        require(not known or known == [member], "member_mapping", "invalid_reference")
    for account in book["accounts"]:
        item = facts["accounts"].get(account["id"])
        require(isinstance(item, dict) and {"role", "owner_id"} <= item.keys() <= {
            "role", "owner_id", "recon_group"}, "account_confirmation")
        if item.get("recon_group") is not None:
            text(item["recon_group"])
        for key in ("owner_id", "owner"):
            if account.get(key) is not None:
                owner = account[key]
                require(facts["member_ids"].get(owner, owner) == item["owner_id"], "owner", "control_mismatch")
    ids = {row["id"] for row in book["transactions"]}
    # Issuer domains may also target verified historical deletions, checked in archived_sources.
    require(all(facts.get(key, {}).keys() <= ids for key in ("original_ids", "rows", "merge")),
            "confirmation_target")
    merge = facts.get("merge", {})
    require(set(merge.values()) <= ids - merge.keys() and len(set(merge.values())) == len(merge), "merge_target")
    for row in book["transactions"]:
        if row["id"] in merge:
            require(row["type"] == "expense" and set(facts["rows"].get(row["id"], {})) <= {"time"},
                    "merge_evidence")
    budgets = [(b.get("month") or "", b.get("category") or "") for b in book["budgets"]]
    require(len(set(budgets)) == len(budgets), "duplicate_budget")


def native_row(row, facts, tz, index, currency, supplementary, history, targets, fees, links):
    """Read evidence before resolving aliases. Do not mutate the original v2 document."""
    key = row["id"]
    row.setdefault("currency", currency)
    fee = None
    for source in row.get("sources", []):
        pair = fees.get((source.get("file_hash"), source.get("row")))
        if pair and pair["fee_id"] == key:
            require(fee in (None, pair), "fee_duplicate")
            fee = pair
            row["sources"] = [e for e in row["sources"] if e != source]
    raw_time, nested = raw_evidence(row, tz, history, facts.get("amount_formats", {}), targets, fees, links)
    if fee and fee["time"]:
        require(not raw_time or timestamp(raw_time, tz) == timestamp(fee["time"], tz), "source_time_conflict")
        raw_time = fee["time"]
    if nested:
        require(row.get("related_transaction_id") in (None, nested), "refund_conflict", row=index)
        row["related_transaction_id"] = nested
    original = facts.get("original_ids", {}).get(key)
    if key in facts.get("original_ids", {}):
        require(row["type"] == "refund" and text(original)
                and row.get("related_transaction_id") in (None, original), "refund_conflict", row=index)
        row["related_transaction_id"] = original
    if row["type"] == "refund" and not row.get("related_transaction_id"):
        require(row.get("related_transaction_id") is None and not row.get("relation")
                and not row.get("work_source") and not any(facts["rows"].get(key, {}).get(k)
                for k in ("refund", "work_source")), "refund_original", "invalid_reference", row=index)
    if row.get("splits") or row.get("custody_settlements"):
        require(facts["rows"].get(key, {}).get("work_source"), "work_source", row=index)

    evidence = row.get("field_evidence", {})
    for field in ("occurred_at", "amount", "type", "account_id", "to_account_id", "related_transaction_id"):
        info = evidence.get(field, {})
        if "value" in info:
            value = info["value"]
            if field == "type" and info.get("kind") == "source":
                value = direction({"type": value})
                if row["type"] == "transfer" and value in ("income", "expense"):
                    from ledger_core.domain.sources import transfer_hint
                    from ledger_core.services.imports import cell
                    raw_cells = info.get("raw", {})
                    if transfer_hint(" ".join((cell(raw_cells, "note"), cell(raw_cells, "merchant"),
                                               raw_cells.get("交易类型") or ""))):
                        value = "transfer"
            require(same(field, value, row.get(field)), "field_conflict", "control_mismatch", row=index)
    for info in evidence.values():
        if isinstance(info, dict) and info.get("kind") == "source" and info.get("file_hash"):
            require(any(all(source.get(k) == info.get(k) for k in ("provider", "file_hash", "row", "transaction_id"))
                        for source in row.get("sources", [])), "field_origin", "control_mismatch", row=index)
    time = evidence.get("occurred_at", {})
    raw = row["occurred_at"]
    fact = facts["rows"].get(key, {})
    supplied = fact.get("time")
    if "time" in fact:
        text(supplied)
    # The v2 CLI converted calendar dates to noon and truncated subsecond
    # timestamps. Its structured input, if present, precedes the stored value.
    request = time.get("input")
    if isinstance(request, dict) and time.get("kind") == "user":
        value = request.get("date") or request.get("occurred_at")
        if isinstance(value, str) and TIMESTAMP.fullmatch(value.replace("/", "-")):
            require(not time.get("original") or value == time["original"], "original_time", row=index)
            time = dict(time, original=value)
            row["field_evidence"] = dict(evidence, occurred_at=time)
    if raw_time:
        require(not time.get("original") or timestamp(time["original"].replace("/", "-"), tz) ==
                timestamp(raw_time, tz), "source_time_conflict", row=index)
        time = dict(time, original=raw_time)
        row["field_evidence"] = dict(evidence, occurred_at=time)
    value = supplied or time.get("original")
    if value:
        date_only = timestamp(value.replace("/", "-"), tz)[1] is None
        require((len(raw) != 10 or date_only) and (not date_only or len(raw) == 10
                or raw[11:19] in ("12:00:00", "00:00:00")), "time_precision", row=index)
    elif len(raw) > 10 and raw[16:19] == ":00" and timestamp(raw, tz)[2] == 0:
        require(row.get("date_only") is True, "time_evidence", row=index)

    domains = facts.get("issuer_domains", {})
    # Keep the complete evidence at its original ordinal in the hash-bound
    # ledger. Only the active reference projection omits an unclaimed row key.
    sources = row.get("sources", [])
    primary = [e for e in sources if e.get("row") is not None or "file_hash" not in e]
    if len(primary) != len(sources):
        require(refs(dict(row, sources=primary), domains), "row_reference", "invalid_reference", row=index)
        for slot, item in enumerate(sources, 1):
            if item.get("row") is not None or "file_hash" not in item:
                continue
            digest = item["file_hash"]
            require(isinstance(digest, str) and DIGEST.fullmatch(digest) and item.get("transaction_id")
                    and item.get("raw"), "row_reference", "invalid_reference", row=index)
            supplementary.append(dict(id=key, slot=slot, file_hash=digest, provider=item["provider"],
                                      transaction_id=item["transaction_id"]))
            if item["provider"] not in ("normalized", "csv", "derived"):
                primary.append({k: v for k, v in item.items() if k != "file_hash"})
        row["sources"] = primary
    tokens = refs(row, domains)
    if row["source"] == "import":
        require(tokens or fee, "import_reference", "invalid_reference", row=index)
    used = {namespace.split("/")[0] for namespace, _ in tokens if "/" in namespace and not namespace.startswith("row/")}
    used.update(item["provider"] for item in row.get("sources", [])
                if item["provider"] in ("bank", "credit"))
    require(set(domains.get(key, {})) == used, "issuer_target", "invalid_reference", row=index)
    if row.get("issuer"):
        require(used and all(issuer == row["issuer"] for issuer in domains[key].values()),
                "issuer", "invalid_reference", row=index)
    for item in row.get("sources", []):
        provider = item["provider"]
        if provider in ("credit", "bank"):
            issuer = domains.get(key, {}).get(provider)
            require(issuer and "/" not in text(issuer) and item.get("issuer") in (None, issuer),
                    "issuer", "invalid_reference", row=index)
        raw_cells = item.get("raw", {})
        if raw_cells.get("issuer"):
            require(raw_cells["issuer"] == domains.get(key, {}).get(provider), "issuer", "invalid_reference", row=index)
    return row


def observations(book, facts, tz):
    """Keep documented balance scopes. Never invent a timestamp for an undated observation."""
    accounts = set(facts["accounts"])
    scopes = facts.get("scopes", {})
    confirmations = facts.get("observations", {})
    used = set()
    rows = []
    seen = {}
    for i, entry in enumerate(book.get("imports", []), 1):
        if entry["provider"] not in OBSERVED:
            require("observations" not in entry, "observation_provider")
            continue
        when = day(entry["observed_on"])
        require(entry.get("observations"), "missing_balance")
        recorded = entry.get("recorded_at")
        if recorded is not None:
            recorded = timestamp(recorded, tz)[1]
            require(recorded is not None, "recorded")
        for j, item in enumerate(entry["observations"], 1):
            index = f"{i}:{j}"
            account = item["account_id"]
            confirmed = item.get("scope_confirmed", entry.get("user_confirmed_scopes"))
            available = {"reported_balance", "confirmed_cash_balance"} & item.keys()
            require(account in accounts and available, "observation_account", row=i)
            manual = confirmations.get(index)
            if index in confirmations:
                require(isinstance(manual, dict) and manual.keys() == available, "observation_confirmation", row=i)
                used.add(index)
            require(confirmed is True or manual, "observation_confirmation", row=i)
            amounts = {}
            for field in sorted(available):
                scope = item.get("cash_scope" if field == "confirmed_cash_balance" else "scope")
                if scope is None and len(available) == 1:
                    scope = item.get("scope")
                ids = [account] if scope == "account" else scopes.get(scope)
                if manual:
                    require(ids is None or sorted(ids) == sorted(manual[field]), "scope_conflict", row=i)
                    ids = manual[field]
                require(isinstance(ids, list) and account in ids and len(ids) == len(set(ids))
                        and set(ids) <= accounts, "scope_accounts", row=i)
                key = canonical(["account" if len(ids) == 1 else "group", sorted(ids)])
                value = cents(item[field], signed=True)
                require(amounts.setdefault(key, value) == value, "scope_conflict", row=i)
            for key, value in amounts.items():
                previous = seen.setdefault((key, when), set())
                require(not previous or (recorded is not None and None not in previous and recorded not in previous),
                        "observation_order", row=i)
                previous.add(recorded)
                rows.append((recorded, key, when, value))
    require(used == confirmations.keys(), "observation_target")
    return [r[1:] for r in sorted(rows, key=lambda r: (r[2], r[0] is None, r[0]))]


def validate_statements(source):
    """Cross-check the locator and provider before accepting a statement disposition."""
    entries = {item["file_hash"]: item for item in source.pkg["statements"]}
    deleted_refs = {}
    for row in source.receipt["historical_deletions"]:
        provider, ref = row["provider"], row["transaction_id"]
        if not ref or not (provider in ("wechat", "alipay") or row.get("issuer")):
            continue
        namespace = provider + "/" + row["issuer"] if row.get("issuer") else provider
        key = namespace, ref
        require(key not in source.owners and deleted_refs.setdefault(key, row["deleted_id"]) == row["deleted_id"],
                "historical_deletion", "control_mismatch")
    authorities = {}
    for (namespace, ref), owner in source.owners.items():
        if not namespace.startswith("row/"):
            require(authorities.setdefault((owner, namespace), ref) == ref, "authority_conflict", "invalid_reference")
    for platform in source.facts.get("merge", {}).values():
        channel = source.rows[platform]["payment_channel"]
        require((platform, channel) in authorities, "platform_reference", "invalid_reference")
    for entry in source.pkg["statements"]:
        batch = next(c for c in source.receipt["imports"] if c["file_hash"] == entry["file_hash"])
        for item in entry["reconciliation"]:
            if item.get("id"):
                deleted = source.pkg["archived"].get((entry["file_hash"], item["line"]))
                expected = deleted[0]["id"] if deleted else source.receipt["id_map"].get(item["id"])
                require(batch["lines"][str(item["line"])][1] == expected,
                        "statement_owner", "control_mismatch")
    source.receipt["coverage"]["supplementary"] = len(source.receipt["supplementary"])
    source.receipt["coverage"]["unbatched_rows"] = 0
    by_line = {(digest, item["line"]): item for digest, entry in entries.items()
               for item in entry["reconciliation"]}
    for index, row in enumerate(source.book["transactions"], 1):
        key = row["id"]
        if row["type"] == "refund":
            refund = source.rows[key]
            if refund.get("related_transaction_id"):
                parent = source.rows[refund["related_transaction_id"]]
                require(parent["type"] == "expense" and parent.get("account_id")
                        and refund.get("account_id") == parent["account_id"]
                        and source.times[parent["id"]][0] <= source.times[key][0], "refund_original", row=index)
            else:
                require(key not in source.rules and not refund.get("custody_settlements"), "refund_original", row=index)
        for evidence in row.get("sources", []):
            if not evidence.get("file_hash") or evidence.get("row") is None:
                continue
            digest, line = evidence["file_hash"], evidence["row"]
            pair = source.pkg["fees"].get((digest, line))
            if pair and pair["fee_id"] == key:
                continue
            if digest not in entries:
                # An isolated v2 file locator proves identity, not a complete import batch.
                source.receipt["coverage"]["unbatched_rows"] += 1
                continue
            item = by_line.get((digest, line))
            require(item and entries[digest]["provider"] == evidence["provider"]
                    and item["state"] != "excluded" and item.get("source_id") == evidence.get("transaction_id"),
                    "statement_line", "control_mismatch", row=index)
            if item["state"] == "new":
                before = source.pkg["historical"].get((digest, line), row)
                require(item["day"] in (before["occurred_at"][:10], row["occurred_at"][:10]),
                        "statement_day", "control_mismatch", row=index)
            issuer = entries[digest].get("issuer")
            if issuer is not None:
                require(issuer == source.facts.get("issuer_domains", {}).get(key, {}).get(evidence["provider"]),
                        "issuer", "invalid_reference", row=index)
