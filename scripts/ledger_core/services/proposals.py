"""Offline legacy source helpers. Proposals cannot be persisted or committed."""
import copy
import uuid

from ..domain import work_funds
from ..domain.model import now_iso
from ..domain.money import decimal_amount


def context_token(ledger):
    return {"ledger_id": ledger["ledger_id"], "revision": ledger["revision"], "data": ledger.read_token,
            "profile": ledger.profile_token, "runtime": ledger.runtime_token}


def normalize_row(ledger, row, *, explicit_splits=True):
    value = copy.deepcopy(row)
    value.setdefault("id", "tx_" + uuid.uuid4().hex)
    value.setdefault("type", "expense")
    work_funds.normalize(value, ledger.get("identity_aliases", {}), explicit_splits=explicit_splits)
    value["amount"] = float(decimal_amount(value.get("amount")))
    value.setdefault("currency", ledger["currency"])
    value.setdefault("category", "收入" if value["type"] == "income" else "其他")
    value.setdefault("source", "manual")
    value.setdefault("confidence", 1.0)
    value.setdefault("tags", [])
    value.setdefault("created_at", now_iso())
    value.setdefault("updated_at", value["created_at"])
    if not value.get("occurred_at"):
        raise ValueError("A proposal must supply the transaction date")
    for id_key, name_key in (("account_id", "account"), ("to_account_id", "to_account")):
        if value.get(name_key) and not value.get(id_key):
            matches = [a for a in ledger["accounts"] if value[name_key] in (a.get("id"), a.get("name"))]
            if len(matches) != 1:
                raise ValueError("Unknown or ambiguous account: " + value[name_key])
            value[id_key] = matches[0]["id"]
        if value.get(id_key):
            account = next((a for a in ledger["accounts"] if a.get("id") == value[id_key]), None)
            if account:
                value[name_key] = account["name"]
    for field in ('related_transaction_id', 'writeoff_transaction_id'):
        if value.get(field): value[field] = ledger.get('identity_aliases', {}).get(value[field], value[field])
    for field, val in value.items():
        if field.startswith("x_"):
            spec = ledger.runtime["custom_fields"].get(field)
            types = {"string": str, "number": (int, float), "boolean": bool, "object": dict, "array": list}
            if not spec or not isinstance(val, types[spec["type"]]) or (spec["type"] == "number" and type(val) is bool):
                raise ValueError("Unregistered or invalid custom field: " + field)
    return value



def mark_corrections(before, after, evidence):
    fields = {'amount','type','currency','category','merchant','occurred_at','account_id','to_account_id','relation','related_transaction_id','excluded_from_totals'}
    fields.update(work_funds.FIELDS)
    for field in fields:
        if before.get(field) != after.get(field):
            after.setdefault('field_evidence', {})[field] = {'kind':'correction', 'value':after.get(field),
                'previous_value':before.get(field), 'evidence':copy.deepcopy(evidence)}
    return after
