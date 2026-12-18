"""Transaction references and balance observations shared by the CLI and local ledger."""
from datetime import date

from ..domain.money import decimal_amount

SOURCE_LABELS = {
    "alipay": "支付宝",
    "bank": "银行流水",
    "credit": "信用卡账单",
    "csv": "CSV",
    "derived": "账单派生凭据",
    "image": "截图",
    "import": "其他导入",
    "manual": "手动记账",
    "text": "口述记账",
    "wechat": "微信",
}


OBSERVATION_AMOUNTS = (
    "bank_opening_balance", "bank_closing_balance", "statement_net_movement",
    "previous_observed_balance", "prior_book_minus_cash", "yuebao_cash_repayment",
    "statement_combined_cash_net_movement", "book_same_period_combined_net_movement",
)
OBSERVATION_DETAILS = (
    "bank_coverage_start", "bank_coverage_end", "matched_statement_rows",
    "previous_observed_on", "gap_precedes_statement_period", "repayment_date",
    "repayment_statement_row", "statement_coverage_start", "statement_exported_at", "statement_rows",
)


def number(value):
    return float(decimal_amount(value)) if value is not None else None


def sources_for(tx):
    refs = []
    for item in tx.get("sources") or []:
        if not isinstance(item, dict):
            continue
        provider = item.get("provider") or "import"
        raw = item.get("raw") or {}
        ref = item.get("ref") or item.get("transaction_id")
        if provider in {"bank", "credit"} and isinstance(raw, dict):
            ref = raw.get(f"{provider}_statement_ref") or ref
        if not ref and item.get("row") is not None:
            ref = f"第 {item['row']} 行"
        refs.append((provider, str(ref or "")))
    providers = {provider for provider, _ in refs}
    legacy_fields = {
        "wechat": "wechat_transaction_id", "alipay": "alipay_transaction_id",
        "bank": "bank_statement_ref", "credit": "credit_statement_ref",
    }
    refs.extend(
        (provider, str(tx[field]))
        for provider, field in legacy_fields.items() if tx.get(field) and provider not in providers
    )
    if not refs:
        refs.append((tx.get("source") or "manual", ""))
    return [
        {"id": provider, "label": SOURCE_LABELS.get(provider, "其他来源"), "ref": ref}
        for provider, ref in dict.fromkeys(refs)
    ]


def latest_observations(ledger, *, include_unavailable=False):
    observations = {}
    for entry in ledger.get("imports") or []:
        if not isinstance(entry, dict) or entry.get("provider") not in (
            "user-confirmed-cash-balance", "user-confirmed-balance-observation"
        ):
            continue
        try:
            when = date.fromisoformat(str(entry.get("observed_on"))[:10]).isoformat()
        except ValueError:
            continue
        received = str(entry.get("recorded_at") or "")
        if not isinstance(entry.get("observations"), list):
            continue
        for item in entry["observations"]:
            if not isinstance(item, dict):
                continue
            account = item.get("account_id")
            value = item.get("reported_balance", item.get("confirmed_cash_balance"))
            if not isinstance(account, str) or not account or value is None:
                continue
            if account in observations and observations[account][0] > (when, received):
                continue
            reconciliation = item.get("reconciliation") or {}
            try:
                observation = _observation(entry, item, value, when, reconciliation)
            except ValueError:
                # An invalid legacy observation must not replace a missing value
                # with zero or prevent an unrelated purchase from being saved.
                observation = {"date": when, "amount": None, "scope": item.get("scope"),
                               "scope_confirmed": False, "unavailable": True}
            observations[account] = ((when, received), observation)
    return {account: item for account, (_, item) in observations.items()
            if include_unavailable or not item.get("unavailable")}


def _observation(entry, item, value, when, reconciliation):
    observation = {
        "amount": number(value),
        "confirmed_cash_balance": number(item.get("confirmed_cash_balance")),
        "date": when,
        "scope": item.get("scope"),
        "scope_confirmed": item.get("scope_confirmed", entry.get("user_confirmed_scopes")) is True,
        "book_difference": number(item.get("book_minus_reported")),
        "book_balance_at_observation": number(item.get("book_balance", item.get("book_balance_before"))),
        "status": reconciliation.get("state") if isinstance(reconciliation, dict) else reconciliation,
        "estimated_cash": None,
        "reported_minus_estimated": None,
        "evidence": {},
    }
    if isinstance(reconciliation, dict):
        observation["estimated_cash"] = number(reconciliation.get("estimated_cash_combined"))
        observation["reported_minus_estimated"] = number(reconciliation.get("reported_minus_estimated"))
        observation["evidence"] = {
            **{key: number(reconciliation[key]) for key in OBSERVATION_AMOUNTS if key in reconciliation},
            **{key: reconciliation[key] for key in OBSERVATION_DETAILS if key in reconciliation},
        }
    return observation
