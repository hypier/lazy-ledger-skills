"""Read-only diagnostics and review candidates."""
import math
from collections import defaultdict
from datetime import date

from ledger_core.domain.metrics import tx_day
from ledger_core.domain.money import decimal_amount, format_money, money_sum
from ledger_core.domain.semantics import counts_as
from ledger_core.domain.sources import category_confirmed, source_ids, transfer_hint
from ledger_core.domain.vocabulary import (INCOME_ONLY_CATEGORIES, REQUIRED_TX_FIELDS, VALID_ACCOUNT_TYPES, VALID_METHODS, VALID_RELATIONS, VALID_TYPES)
from ledger_core.services.analysis import (unmatched_refunds)
from ledger_core.services.common import (account_names, find_account, known_category_names, safe_amount, validate_month)
from ledger_core.services.interpretation import (likely_duplicate_candidates)
from .evidence import latest_observations


def add_issue(issues, code, message, tx=None, **extra):
    issue = {"code": code, "message": message}
    if tx and isinstance(tx, dict):
        issue["id"] = tx.get("id")
    issue.update(extra)
    issues.append(issue)


def doctor_report(ledger):
    issues = []
    transactions = ledger.get("transactions", [])
    seen_ids = {}
    all_ids = {row.get("id") for row in transactions if isinstance(row, dict) and isinstance(row.get("id"), str)}
    for index, tx in enumerate(transactions):
        if not isinstance(tx, dict):
            add_issue(issues, "invalid_transaction", "Transaction must be an object", index=index)
            continue
        tx_id = tx.get("id")
        if not isinstance(tx_id, str) or not tx_id:
            add_issue(issues, "invalid_id", "Transaction id must be a non-empty string", tx, value=tx_id)
        elif tx_id in seen_ids:
            add_issue(issues, "duplicate_id", "Duplicate transaction id", tx, value=tx_id, first_index=seen_ids[tx_id])
        else:
            seen_ids[tx_id] = index
        for field in sorted(REQUIRED_TX_FIELDS):
            if field not in tx:
                add_issue(issues, "missing_field", f"Missing required field: {field}", tx, field=field)
        tx_type = tx.get("type")
        if not isinstance(tx_type, str) or tx_type not in VALID_TYPES:
            add_issue(issues, "invalid_type", "Invalid transaction type", tx, value=tx_type)
        tx_category = tx.get("category")
        if tx_category and (not isinstance(tx_category, str) or tx_category not in known_category_names(ledger)):
            add_issue(issues, "unknown_category", "Unknown category", tx, value=tx_category)
        # Accounting invariant: an income-only category on a non-income row means
        # the event was classified inconsistently and would distort totals
        # silently. Flag it instead of reporting a clean ledger.
        if (
            isinstance(tx_category, str)
            and tx_category in INCOME_ONLY_CATEGORIES
            and tx_type in VALID_TYPES
            and tx_type != "income"
        ):
            add_issue(
                issues,
                "category_type_mismatch",
                f"Category {tx_category} requires type=income but the row is {tx_type}",
                tx,
                category=tx_category,
                type=tx_type,
            )
        tx_method = tx.get("method")
        if tx_method not in (None, "") and (not isinstance(tx_method, str) or tx_method not in VALID_METHODS):
            add_issue(issues, "invalid_method", "Invalid payment method", tx, value=tx_method)
        if tx.get("account_id") and not find_account(ledger, tx.get("account_id")):
            add_issue(issues, "unknown_account", "Unknown account_id", tx, value=tx.get("account_id"))
        if tx.get("to_account_id") and not find_account(ledger, tx.get("to_account_id")):
            add_issue(issues, "unknown_account", "Unknown to_account_id", tx, value=tx.get("to_account_id"))
        if tx_type == "transfer" and not (tx.get("account_id") or tx.get("account")):
            add_issue(issues, "missing_transfer_source", "Transfer is missing source account", tx)
        if tx_type == "transfer" and not (tx.get("to_account_id") or tx.get("to_account")):
            add_issue(issues, "missing_transfer_dest", "Transfer is missing destination account", tx)
        if "excluded_from_totals" in tx and not isinstance(tx.get("excluded_from_totals"), bool):
            add_issue(issues, "invalid_exclusion", "excluded_from_totals must be true or false", tx, value=tx.get("excluded_from_totals"))
        if tx.get("relation"):
            if tx.get("relation") not in VALID_RELATIONS:
                add_issue(issues, "invalid_relation", "Invalid transaction relation", tx, value=tx.get("relation"))
            related_id = tx.get("related_transaction_id")
            if not related_id:
                add_issue(issues, "missing_related_transaction", "Relation is missing related transaction id", tx)
            elif not isinstance(related_id, str) or related_id not in all_ids:
                add_issue(issues, "unknown_related_transaction", "Related transaction was not found", tx, value=related_id)
        try:
            amount = float(tx.get("amount", 0))
            if not math.isfinite(amount):
                add_issue(issues, "invalid_amount", "Amount must be finite", tx, value=tx.get("amount"))
            elif amount <= 0:
                add_issue(issues, "invalid_amount", "Amount must be positive", tx, value=tx.get("amount"))
        except (TypeError, ValueError):
            add_issue(issues, "invalid_amount", "Amount must be numeric", tx, value=tx.get("amount"))
        confidence = tx.get("confidence")
        if confidence is not None:
            try:
                confidence_value = float(confidence)
                if not math.isfinite(confidence_value) or confidence_value < 0 or confidence_value > 1:
                    add_issue(issues, "invalid_confidence", "Confidence must be between 0 and 1", tx, value=confidence)
            except (TypeError, ValueError):
                add_issue(issues, "invalid_confidence", "Confidence must be numeric", tx, value=confidence)
    # Reference collisions can span days and contradictory amounts. Ordinary
    # duplicate checks need only the matching date and amount.
    by_value, by_reference = defaultdict(list), defaultdict(list)
    for index, tx in enumerate(transactions):
        if not isinstance(tx, dict):
            continue
        bucket = by_value[(tx_day(tx), round(safe_amount(tx.get("amount")), 2))]
        matches = set(bucket)
        for reference in source_ids(tx):
            matches.update(by_reference[reference])
            by_reference[reference].append(index)
        bucket.append(index)
        duplicates = likely_duplicate_candidates((transactions[i] for i in sorted(matches)), tx)
        for duplicate in duplicates:
            add_issue(
                issues,
                "likely_duplicate",
                "Likely duplicate transaction",
                tx,
                duplicate_id=duplicate.get("id"),
            )
    account_ids = set()
    account_names = set()
    for index, account in enumerate(ledger.get("accounts", []) or []):
        if not isinstance(account, dict):
            add_issue(issues, "invalid_account", "Account must be an object", index=index)
            continue
        account_id = account.get("id")
        if not isinstance(account_id, str) or not account_id:
            add_issue(issues, "invalid_account", "Account id must be a non-empty string", index=index, value=account_id)
        elif account_id in account_ids:
            add_issue(issues, "duplicate_account_id", "Duplicate account id", value=account_id)
        else:
            account_ids.add(account_id)
        account_name = account.get("name")
        if not isinstance(account_name, str) or not account_name:
            add_issue(issues, "invalid_account", "Account name must be a non-empty string", index=index, value=account_name)
        elif account_name in account_names:
            add_issue(issues, "duplicate_account_name", "Duplicate account name", value=account_name)
        else:
            account_names.add(account_name)
        if account.get("type") not in VALID_ACCOUNT_TYPES:
            add_issue(issues, "invalid_account", "Invalid account type", value=account.get("type"))
    budget_ids = set()
    budget_keys = set()
    for index, budget in enumerate(ledger.get("budgets", []) or []):
        if not isinstance(budget, dict):
            add_issue(issues, "invalid_budget", "Budget must be an object", index=index)
            continue
        budget_id = budget.get("id")
        if not isinstance(budget_id, str) or not budget_id:
            add_issue(issues, "invalid_budget", "Budget id must be a non-empty string", index=index, value=budget_id)
        elif budget_id in budget_ids:
            add_issue(issues, "duplicate_budget_id", "Duplicate budget id", value=budget_id)
        else:
            budget_ids.add(budget_id)
        budget_category = budget.get("category")
        if budget_category and not isinstance(budget_category, str):
            add_issue(issues, "invalid_budget", "Budget category must be a string", index=index, value=budget_category)
        elif budget_category and (not isinstance(budget_category, str) or budget_category not in known_category_names(ledger)):
            add_issue(issues, "unknown_category", "Unknown budget category", value=budget_category)
        budget_month = budget.get("month")
        if budget_month and not isinstance(budget_month, str):
            add_issue(issues, "invalid_budget_month", "Budget month must be YYYY-MM", value=budget_month)
        key = (budget_month if isinstance(budget_month, str) else None, budget_category if isinstance(budget_category, str) else None)
        if key in budget_keys:
            add_issue(issues, "duplicate_budget", "Duplicate budget month/category", value=f"{key[0] or 'any'}/{key[1] or 'all'}")
        else:
            budget_keys.add(key)
        try:
            limit = float(budget.get("amount") or 0)
            if not math.isfinite(limit) or limit <= 0:
                add_issue(issues, "invalid_budget_amount", "Budget amount must be finite and positive", value=budget.get("amount"))
        except (TypeError, ValueError):
            add_issue(issues, "invalid_budget_amount", "Budget amount must be numeric", value=budget.get("amount"))
    bill_months = set()
    for index, bill in enumerate(ledger.get("bills", []) or []):
        if not isinstance(bill, dict):
            add_issue(issues, "invalid_bill", "Bill must be an object", index=index)
            continue
        month = bill.get("month")
        if not isinstance(month, str) or not month:
            add_issue(issues, "invalid_bill_month", "Bill month must be YYYY-MM", value=month)
        else:
            try:
                validate_month(month)
            except SystemExit:
                add_issue(issues, "invalid_bill_month", "Bill month must be YYYY-MM", value=month)
            if month in bill_months:
                add_issue(issues, "duplicate_bill", "Duplicate bill month", value=month)
            else:
                bill_months.add(month)
    return {"ok": not issues, "issue_count": len(issues), "issues": issues}


def statement_lines(entry):
    """Old statement counts may include cancelled orders and prior imports."""
    if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) and entry[k]
                                              for k in ("file_hash", "provider")):
        return None
    lines = entry.get("reconciliation")
    if not isinstance(lines, list) or not lines:
        return None
    # Imports predate the reconciliation schema. Missing or unreadable evidence
    # is not a zero amount, an unmatched order or a reason to block new writes.
    try:
        if entry.get("source_total") is not None:
            decimal_amount(entry["source_total"])
        for line in lines:
            if (not isinstance(line, dict) or not isinstance(line.get("line"), int)
                    or line.get("state") not in ("new", "linked", "existing", "excluded")
                    or "source_id" not in line or decimal_amount(line.get("amount")) <= 0
                    or any(line.get(k) is not None and not isinstance(line[k], str)
                           for k in ("source_id", "account_id", "to_account_id"))):
                return None
            date.fromisoformat(line.get("day", ""))
    except (ValueError, TypeError):
        return None
    return lines


def _cash_flow_conflict(line, tx):
    """Check explicit cash movements, allowing changes of household classification."""
    expected, actual = line.get("type"), tx["type"]
    incoming = ("income", "refund")
    account, destination = line.get("account_id"), line.get("to_account_id")
    if expected == "transfer" and actual != "transfer":
        # An inferred transfer may later be corrected. Only the statement's
        # debit or credit and its corresponding account are independent facts.
        expected = line.get("source_type")
        if expected not in ("income", "expense"):
            return "direction"
        if expected == "income":
            account = destination
        destination = None
    if (expected in incoming and actual == "expense") or (expected == "expense" and actual in incoming):
        return "direction"
    # A deposit can be reclassified as the receiving side of an own transfer.
    # An expense can likewise become the sending side without moving the debit.
    if account:
        if actual == "transfer" and not expected and not destination:
            # Old evidence has no direction. Never infer which end it represents.
            if account not in (tx.get("account_id"), tx.get("to_account_id")):
                return "account"
        elif account != tx.get("to_account_id" if actual == "transfer" and expected in incoming else "account_id"):
            return "account"
    if destination and destination != tx.get("to_account_id"):
        return "account"
    return None


def _source_conflict(add, by_id, identity, label, ids, facts):
    add("source_conflict", by_id[ids[0]], f"{label}对应 {len(ids)} 笔流水",
        "核对原始凭据和实际扣款，保留各来源证据", identity=identity,
        facts={**facts, "ids": ids,
               "values": [[by_id[i].get(k) for k in ("type", "amount", "account_id", "to_account_id")] for i in ids]})


def _statement_findings(ledger, by_id, by_reference, add):
    # Rows with no provider order ID can be identified only by file and line.
    by_line = None
    for entry in ledger.get("imports") or []:
        lines = statement_lines(entry)
        if lines is None:
            continue
        provider = entry["provider"]
        key = entry.get("id") or entry["file_hash"]
        source = {"statement_id": key, "provider": provider}
        total = money_sum(line["amount"] for line in lines)
        count = entry.get("count")
        original = entry.get("source_total")
        if (count is not None and len(lines) != count) or (
            original is not None and decimal_amount(total) != decimal_amount(original)
        ):
            period = entry.get("coverage") if isinstance(entry.get("coverage"), dict) else {}
            amount = abs(float(decimal_amount(total) - decimal_amount(original))) if original is not None else None
            add("statement_mismatch", {"amount": amount}, "导入清单与原件笔数或金额不符",
                "按整份原件复核，含已关联和排除的行", identity=f"{key}:totals",
                facts={**source, "reason": "control_totals", "expected_count": count, "actual_count": len(lines),
                       "expected_amount": original, "actual_amount": total,
                       "start": str(period.get("start") or period.get("min") or "")[:10],
                       "end": str(period.get("end") or period.get("max") or "")[:10]})
        for line in lines:
            if line["state"] not in {"new", "linked", "existing"}:
                continue
            label = f"{provider} 账单第 {line['line']} 行"
            if line["source_id"]:
                ids = by_reference.get((provider, line["source_id"]), [])
            else:
                if by_line is None:
                    by_line = defaultdict(set)
                    for tx in by_id.values():
                        for ref in tx.get("sources") or ():
                            if isinstance(ref, dict) and ref.get("file_hash"):
                                by_line[ref["file_hash"], ref.get("row")].add(tx["id"])
                ids = sorted(by_line.get((entry["file_hash"], line["line"]), ()))
                if len(ids) > 1:
                    _source_conflict(add, by_id, f"{key}:{line['line']}", label, ids, {**source, "line": line["line"]})
            if len(ids) > 1:
                continue  # the source conflict finding owns ambiguous assignments
            tx = by_id[ids[0]] if ids else {}
            if not tx.get("account_id") and tx.get("account"):
                matches = [a["id"] for a in ledger.get("accounts", []) if a.get("name") == tx["account"]]
                if len(matches) == 1:
                    tx = {**tx, "account_id": matches[0]}
            conflict = _cash_flow_conflict(line, tx) if tx else "missing_link"
            if not conflict and line["amount"] == tx["amount"]:
                continue
            expected = decimal_amount(line["amount"])
            actual = decimal_amount(tx["amount"]) if tx else None
            if not conflict and expected == actual:
                continue
            reason = conflict or "amount"
            detail = {"amount": "与流水金额不符", "missing_link": "找不到对应来源，可能漏记或已解除关联",
                      "account": "与流水资金账户不符", "direction": "与流水资金方向不符"}[reason]
            difference = abs(expected - actual) if reason == "amount" else expected
            accounts = sorted({row[k] for row in (line, tx) for k in ("account_id", "to_account_id") if row.get(k)})
            extra = {}
            if tx and tx_day(tx) != line["day"]:
                extra["transaction_day"] = tx_day(tx)
            if reason in ("account", "direction"):
                for prefix, row in (("expected", line), ("actual", tx)):
                    extra[prefix + "_flow"] = {k: row[k] for k in ("type", "source_type", "account_id", "to_account_id") if row.get(k)}
            # Two overlapping exports may cover the very same missing order.
            identity = f"{provider}:{line['source_id']}" if line["source_id"] else f"{key}:{line['line']}"
            add("statement_mismatch", {"occurred_at": line["day"], "amount": float(difference)},
                label + detail, "核对原件、已关联流水和更正记录，避免重复补记", identity=identity,
                facts={**source, "line": line["line"], "day": line["day"], "account_ids": accounts,
                       "reason": reason, "ids": ids, **extra,
                       "expected_amount": float(expected), "actual_amount": float(actual) if tx else None})


def balance_comparison(observation):
    """Compare a recorded pair, never today's book balance to an older observation."""
    if observation.get("unavailable"):
        return None, "旧余额记录金额格式无效，无法核对"
    status = observation.get("status")
    if not observation["scope_confirmed"] or str(status or "").startswith("conditional"):
        return None, "确认余额与账面余额的范围尚未核实"
    book, difference = observation["book_balance_at_observation"], observation["book_difference"]
    reported = decimal_amount(observation["amount"])
    if book is None and difference is None:
        return None, "缺少确认当时的账面余额或差额"
    book = decimal_amount(book) if book is not None else reported + decimal_amount(difference)
    delta = book - reported
    if difference is not None and decimal_amount(difference) != delta:
        return None, "确认记录中的金额和差额不一致，需核对原始记录"
    return {"day": observation["date"], "book_balance": float(book), "reported_balance": float(reported),
            "book_minus_reported": float(delta)}, None


def _balance_findings(ledger, add):
    observed = latest_observations(ledger)
    for account in ledger.get("accounts", []):
        observation = observed.get(account["id"])
        if not observation or observation.get("status") in ("reconciled", "resolved", "matched"):
            continue
        pair, _ = balance_comparison(observation)
        if not pair or not pair["book_minus_reported"]:
            continue
        amount = abs(pair["book_minus_reported"])
        direction = "高" if pair["book_minus_reported"] > 0 else "低"
        detail = f"{pair['day']} {account['name']}当时账面比确认余额{direction} {format_money(amount, ledger['currency'])}"
        if not account.get("opening_confirmed"):
            detail += "，期初尚未确认"
        add("balance_difference", {"occurred_at": pair["day"], "amount": amount}, detail,
            "核对确认日的资金范围、期初和流水，差额本身不能证明漏记", identity=account["id"],
            facts={**pair, "account_ids": [account["id"]], "opening_confirmed": bool(account.get("opening_confirmed"))})


def build_review_queue(ledger, *, include_handled=False, scan="legacy"):
    """Derive the review queue from current ledger state.

    Items are keyed by finding type + transaction id so repeated runs are
    idempotent, and a resolved item is not recreated by a later scan.
    """
    transactions = [tx for tx in ledger.get("transactions") or [] if isinstance(tx, dict)]
    items = []
    seen = set()
    by_id = {tx.get("id"): tx for tx in transactions}
    by_reference = defaultdict(list)

    def add(code, tx, detail, action, *, facts=None, identity=None):
        key = f"{code}:{identity or tx.get('id')}"
        if key in seen:
            return
        seen.add(key)
        items.append(
            {
                "key": key,
                "code": code,
                "transaction_id": tx.get("id"),
                "occurred_at": tx.get("occurred_at"),
                "amount": tx.get("amount"),
                "merchant": tx.get("merchant"),
                "note": tx.get("note"),
                "detail": detail,
                "action": action,
                "status": "open",
                **({"facts": facts} if facts else {}),
            }
        )

    for tx in transactions:
        for reference in source_ids(tx):
            by_reference[reference].append(tx.get("id"))
        category = tx.get("category")
        tx_type = tx.get("type")
        if isinstance(category, str) and category in INCOME_ONLY_CATEGORIES and tx_type != "income":
            add("category_type_mismatch", tx, f"分类 {category} 需要收入类型，当前是 {tx_type}", "修正类型或分类")
        if tx_type == "expense" and tx.get("advance") == "open" and not tx.get("tags"):
            continue
        if tx_type in {"expense", "income"} and counts_as(tx, tx_type):
            text = " ".join(str(tx.get(k) or "") for k in ("merchant", "note", "category", "bank_statement_summary"))
            hint = transfer_hint(text)
            if hint:
                event = "信用卡还款" if hint == "credit_repayment" else "本人账户间调拨"
                direction = "支出" if tx_type == "expense" else "收入"
                add(hint, tx, f"可能是{event}，目前计入{direction}", "核对资金两端及收支性质",
                    facts={k: tx.get(k) for k in ("id", "type", "amount", "occurred_at", "merchant", "note", "category",
                                                  "bank_statement_summary", "account_id", "to_account_id")})
        confidence = tx.get("confidence")
        try:
            low = confidence is not None and float(confidence) < 0.85
        except (TypeError, ValueError):
            low = True
        if isinstance(category, str) and category.endswith("（待分类）"):
            add("pending_category", tx, "已入账，待补充具体分类", "确认分类",
                facts={k: tx.get(k) for k in ("id", "amount", "category", "merchant", "note")})
        elif low and tx_type == "expense" and not category_confirmed(tx):
            add("low_confidence", tx, f"置信度 {confidence}，分类 {category}", "确认分类")
    for (provider, number), identities in sorted(by_reference.items()):
        if len(identities) < 2:
            continue
        ids = sorted(set(identities))
        if len(ids) > 1:
            _source_conflict(add, by_id, f"{provider}:{number}", f"{provider} 同一来源单号", ids,
                             {"provider": provider, "transaction_id": number})
    _statement_findings(ledger, by_id, by_reference, add)
    _balance_findings(ledger, add)
    for refund in unmatched_refunds(transactions, transactions, limit=None):
        source = by_id.get(refund.get("id"))
        if source:
            add("unmatched_refund", source, "没有找到可对应的原单", "指定原单或确认是独立退款")
    from ledger_core.services.findings import reconcile, insight_candidate
    from ledger_core.domain.metrics import account_balances
    from ledger_insight import build_findings
    for finding in build_findings(ledger, balances=account_balances(ledger), scan=scan):
        if finding.get('severity') in {'alert', 'warn'} or finding.get('kind') == 'outlier':
            items.append(insight_candidate(finding))
    queue = reconcile(ledger, items)
    return queue if include_handled else [item for item in queue if item.get("status") == "open"]
