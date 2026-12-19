"""Proof for a single gross platform line split into one transfer and one derived fee."""
import re

from tools.v2_source import DIGEST, cents, require, text


def verify_fee(main, platform, fee, derived, batch, history, formats, original_amount):
    from ledger_core.services.imports import cell

    provider, digest, number = platform["provider"], platform["file_hash"], platform["row"]
    raw = platform["raw"]
    serial = text(platform["transaction_id"])
    require(provider in ("wechat", "alipay") and batch and batch["provider"] == provider
            and cell(raw, "id") == serial, "fee_platform")
    lines = [r for r in batch.get("reconciliation", []) if r.get("line", r.get("row")) == number]
    require(len(lines) == 1 and lines[0]["state"] in ("new", "existing", "linked")
            and lines[0].get("source_id", lines[0].get("transaction_id")) == serial, "fee_disposition")
    token = text(derived["transaction_id"])
    # Match entire delimited tokens, including the complete original number.
    separator = r"[:/|#_.\s-]+"
    explicit = re.fullmatch(provider + separator + re.escape(serial) + separator + r"(?:fee|手续费|服务费)", token)
    require((explicit or token == f"{provider}:withdrawal-fee:{serial}") and fee.get("derived_ref", token) == token,
            "fee_identity")
    require(main["id"] != fee["id"] and main["type"] == "transfer" and fee["type"] == "expense"
            and not fee.get("excluded_from_totals") and main.get("account_id")
            and main["account_id"] == fee.get("account_id") and main["occurred_at"] == fee["occurred_at"]
            and any(marker in fee.get("category", "") and marker in fee.get("note", "")
                    for marker in ("手续费", "服务费")), "fee_link")
    created = []
    for row, evidence in ((main, platform), (fee, derived)):
        adds = [(revision, event, change["after"]) for revision, _, change, event in history.get(row["id"], [])
                if "before" in change and change["before"] is None and change.get("after")]
        require(len(adds) == 1, "fee_creation")
        revision, event, after = adds[0]
        require(all(row.get(k) == after.get(k) for k in ("id", "type", "account_id", "occurred_at"))
                and cents(row["amount"]) == cents(after["amount"]) and evidence in after.get("sources", []),
                "fee_creation")
        if row is main:
            created_main = after
        created.append((revision, event))
    require(created[0] == created[1], "fee_creation")
    principal, charge = cents(main["amount"]), cents(fee["amount"])
    total = original_amount(raw, provider, formats.get(digest))
    require(total == principal + charge, "fee_total", "control_mismatch")
    if derived.get("raw"):
        cells = derived["raw"]
        require(cell(cells, "id") in ("", serial) and
                original_amount(cells, provider, formats.get(digest)) in (None, total, charge), "fee_cells")
    corroboration = []
    for extra in main["sources"]:
        if extra.get("provider") not in ("bank", "credit") or extra.get("file_hash") == digest:
            continue
        if not (DIGEST.fullmatch(extra.get("file_hash", "")) and type(extra.get("row")) is int
                and extra["row"] > 0 and extra.get("transaction_id") and extra.get("raw")):
            continue
        cells = extra["raw"]
        other_id = cell(cells, "id") or cells.get(extra["provider"] + "_statement_ref")
        amount = original_amount(cells, extra["provider"], formats.get(extra["file_hash"]))
        # A sealed bank line can prove the principal independently of
        # whether its outer serial is repeated in a standard raw column.
        if amount == principal and (other_id == extra["transaction_id"] or
                                   not other_id and extra in created_main.get("sources", [])):
            corroboration.append([extra["file_hash"], extra["row"]])
    require(corroboration, "fee_principal")
    return dict(main_id=main["id"], fee_id=fee["id"], file_hash=digest, row=number, provider=provider,
                transaction_id=serial, derived_ref=token, revision=created[0][0], corroboration=corroboration,
                time=cell(raw, "date").replace("/", "-"), principal=principal, charge=charge, total=total)
