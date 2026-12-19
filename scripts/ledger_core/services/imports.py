"""Source-preserving statement plans. Parsing never writes financial records."""
import csv
import hashlib
import io
import re
from datetime import datetime
from pathlib import Path
from ..domain.money import decimal_amount, money_sum
from ..domain.sources import (CandidateIndex, distinct_sources, merchant_similarity,
                              reference_value, source_ids, transfer_hint)
from ..domain.vocabulary import VALID_METHODS
from ..storage import repository
from ..storage.documents import atomic_write_json
from .profile import runtime_dir
from . import proposals

ALIASES = {
    "date": ("occurred_at", "交易时间", "交易创建时间", "付款时间", "交易日期", "消费日期"),
    "amount": ("amount", "金额(元)", "金额（元）", "金额", "交易金额", "支出金额", "收入金额", "入账金额"),
    "direction": ("type", "收/支", "收支", "资金流向", "交易性质"),
    "merchant": ("merchant", "交易对方", "对方户名", "商户"),
    "note": ("note", "商品", "商品名称", "商品说明", "摘要", "备注", "交易说明"),
    "status": ("当前状态", "交易状态", "status"),
    "id": ("交易单号", "交易订单号", "交易号", "流水号", "source_transaction_id"),
    "method": ("支付方式", "收/付款方式", "付款方式", "method"),
}


def digest_bytes(value):
    return hashlib.sha256(value).hexdigest()


def cell(row, name):
    return next((str(row[k]).strip().strip("\t") for k in ALIASES[name] if row.get(k) not in (None, "")), "")


def source_key(source):
    identity = reference_value(source.get("transaction_id"))
    if source.get("provider") and identity:
        return (source["provider"], identity)
    return (source.get("file_hash"), source.get("row"))


def parse_file(filename, *, provider=None, currency="CNY"):
    raw = filename if isinstance(filename, bytes) else Path(filename).read_bytes()
    if len(raw) > 20 * 1024 * 1024:
        raise ValueError("Statement exceeds 20 MiB; split at source boundaries")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("Unsupported statement encoding")
    lines = text.splitlines()
    start, delimiter = None, None
    for i, line in enumerate(lines[:100]):
        for sep in ("\t", ","):
            fields = [f.strip() for f in next(csv.reader([line], delimiter=sep))]
            if any(k in fields for k in ALIASES["amount"]) and any(k in fields for k in ALIASES["date"]):
                start, delimiter = i, sep
                break
        if start is not None:
            break
    if start is None:
        raise ValueError("Unsupported statement header; provide normalized TSV or a verified converter")
    inferred = "bank" if "支出金额" in lines[start] or "收入金额" in lines[start] else "credit" if "消费日期" in lines[start] else "wechat" if "微信" in "\n".join(lines[:start + 1]) or "交易单号" in lines[start] else "alipay" if "支付宝" in text[:2000] or "交易号" in lines[start] or "交易订单号" in lines[start] else "normalized"
    provider = provider or inferred
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])), delimiter=delimiter)
    reader.fieldnames = [x.strip() for x in reader.fieldnames]
    rows, errors = [], []
    file_hash = digest_bytes(raw)
    for row in reader:
        line_number = start + reader.line_num
        if not any(str(v or "").strip() for v in row.values()):
            continue
        evidence = {"file_hash": file_hash, "row": line_number, "provider": provider,
                    "transaction_id": reference_value(cell(row, "id")) or None, "raw": row}
        try:
            if None in row:
                raise ValueError("Unexpected extra columns")
            date_text = cell(row, "date").replace("/", "-")
            occurred = datetime.fromisoformat(date_text).astimezone().isoformat(timespec="seconds")
            direction = cell(row, "direction")
            amount_text = cell(row, "amount")
            if "支出金额" in row or "收入金额" in row:
                debit, credit = (decimal_amount(re.sub(r"[¥￥,\s]", "", row.get(k) or "0")) for k in ("支出金额", "收入金额"))
                if debit < 0 or credit < 0 or (debit > 0) == (credit > 0):
                    raise ValueError("Bank row needs exactly one positive debit or credit")
                direction, amount_text = ("expense", str(debit)) if debit else ("income", str(credit))
            amount = decimal_amount(re.sub(r"[¥￥,\s]", "", amount_text))
            if amount <= 0:
                raise ValueError("Amount must be positive; use direction for sign")
            status = cell(row, "status")
            kind = {"消费": "expense", "还款": "transfer", "支出": "expense", "收入": "income", "退款": "refund", "expense": "expense", "income": "income", "refund": "refund", "transfer": "transfer"}.get(direction)
            refund_original = kind == "expense" and "退款" in status
            if "退款成功" in status and kind != "expense":
                kind = "refund"
            excluded = any(word in status for word in ("交易关闭", "已关闭", "交易失败", "已撤销", "交易取消", "已取消"))
            successes = {"支付成功", "交易成功", "退款成功", "对方已收钱", "已存入零钱", "转账成功", "收款成功", "已转账", "已收款", "还款成功", "提现已到账", "成功", "success", "completed"}
            pending = not excluded and (kind is None or refund_original or bool(status and status not in successes))
            # A debit/credit is a statement direction. It need not represent
            # household consumption/earnings. Reconcile control totals against
            # the original direction even when the event is a transfer.
            source_type = kind
            if kind in {"income", "expense"} and transfer_hint(
                " ".join((cell(row, "note"), cell(row, "merchant"), row.get("交易类型") or ""))
            ):
                kind = "transfer"
            destination = kind == "transfer" and (source_type == "income" or direction == "还款")
            candidate = {"type": kind or "expense", "amount": float(amount), "currency": row.get("currency") or currency,
                         "occurred_at": occurred, "merchant": cell(row, "merchant"), "note": cell(row, "note"),
                         "category": row.get("category") or {"income": "收入", "transfer": "转账"}.get(kind, "其他"),
                         "source": "import", "sources": [evidence],
                         "field_evidence": {key: {"kind": "source", **evidence, "original": cell(row, name)}
                                            for key, name in (("amount", "amount"), ("occurred_at", "date"), ("type", "direction"), ("merchant", "merchant"))}}
            method = cell(row, "method")
            if method in VALID_METHODS:
                candidate["method"] = method
            elif method:
                # Keep the full funding description in the source cells.
                candidate["method"] = {"零钱": "wechat", "零钱通": "wechat", "余额宝": "alipay",
                                       "现金": "cash", "银行卡": "bank", "信用卡": "card"}.get(method, "other")
            if provider in {"wechat", "alipay"}:
                candidate["payment_channel"] = provider
            if row.get("account"):
                candidate["account"] = row["account"]
            if row.get("to_account"):
                candidate["to_account"] = row["to_account"]
            # Normalized exports retain their explicit metadata; unknown fields need registration.
            for key in ("id", "related_transaction_id", "relation", "attachment", "account_id", "to_account_id"):
                if row.get(key): candidate[key] = row[key]
            if row.get("source"): candidate["source"] = row["source"]
            if row.get("confidence"): candidate["confidence"] = float(row["confidence"])
            if row.get("tags"): candidate["tags"] = [tag.strip() for tag in row["tags"].split(",") if tag.strip()]
            if row.get("excluded_from_totals"):
                candidate["excluded_from_totals"] = row["excluded_from_totals"].lower() in {"true", "1", "yes"}
            for key in row:
                if key.startswith("x_") and row[key]:
                    candidate[key] = row[key]
            rows.append({"line": line_number, "candidate": candidate, "source_type": source_type,
                         "statement_account": "to_account" if destination else "account",
                         "state": "excluded" if excluded else "review" if pending else "ready", "status": status})
        except (ValueError, TypeError, KeyError) as exc:
            errors.append({"line": line_number, "error": str(exc), "source": evidence})
    header = "\n".join(lines[:start])
    declared_count = re.search(r"共\s*(\d+)\s*笔", header)
    declared_totals = {}
    for label, kind in (("支出", "expense"), ("收入", "income"), ("退款", "refund")):
        match = re.search(label + r"[：:]\s*\d+\s*笔\s*[，,]?\s*([\d,.]+)\s*元", header)
        if match:
            declared_totals[kind] = float(decimal_amount(match.group(1).replace(",", "")))
    return {"version": 1, "file_hash": file_hash, "filename": "statement" if isinstance(filename, bytes) else Path(filename).name, "provider": provider,
            "rows": rows, "errors": errors, "declared_count": int(declared_count.group(1)) if declared_count else None,
            "declared_totals": declared_totals}


def _bind_accounts(ledger, item, account, existing):
    """Use only exact ledger identities; never replace a conflicting assignment."""
    row = item["candidate"]
    evidence = row["sources"][0]
    method = cell(evidence["raw"], "method")
    # A platform export may name a specific funding card. Generic route
    # labels such as 银行卡 do not identify an individual account.
    named_card = None
    if method and evidence["provider"] in {"wechat", "alipay"} and method not in {"银行卡", "信用卡", "储蓄卡", "借记卡"}:
        if any(a["name"] == method and a.get("type") in {"bank", "credit"} for a in ledger["accounts"]):
            named_card = method
    for field in ("account", "to_account"):
        key = field + "_id"
        supplied = account if item["statement_account"] == field else None
        values = [value for value in (row.get(key), row.get(field), supplied) if value]
        if named_card and field == "account":
            values.append(named_card)
        if not values:
            continue
        matches = [a for a in ledger["accounts"] if all(v in (a["id"], a["name"]) for v in values)]
        if len(matches) != 1:
            return "Unknown, ambiguous or inconsistent statement account"
        match = matches[0]
        prior = (existing or {}).get(key) or (existing or {}).get(field)
        if prior and prior not in (match["id"], match["name"]):
            return "Statement account conflicts with stored transaction; verify the funding account"
        row[key], row[field] = match["id"], match["name"]
        if named_card and field == "account":
            row["method"] = "card" if match["type"] == "credit" else "bank"
            row["field_evidence"][field] = {"kind": "source", "value": named_card, "original": method}
        if supplied:
            row["field_evidence"][field] = {"kind": "user", "value": supplied}
    if row["type"] == "transfer":
        route = [row.get(key) or (existing or {}).get(key) for key in ("account_id", "to_account_id")]
        if not all(route) or route[0] == route[1]:
            return "Repayment or transfer requires two confirmed, distinct accounts"
    return None


def prepare(path, filename, *, provider=None, account=None, expected_count=None, expected_total=None, links=None, distinct=None, confirmed_image=False):
    ledger = repository.load(path, create=False)
    report, operations = reconcile(ledger, filename, provider=provider, account=account, expected_count=expected_count,
                                   expected_total=expected_total, links=links, distinct=distinct, confirmed_image=confirmed_image)
    source = report["source"]
    if report["ready"]:
        report["proposal"] = proposals.prepare(path, {"reason": "Import " + source["filename"], "operations": operations,
                                                       "evidence": {"file_hash": source["file_hash"], "provider": source["provider"]}},
                                                expected_context=proposals.context_token(ledger))
    target = runtime_dir(path) / "work" / "imports" / (source["file_hash"] + ".json")
    atomic_write_json(target, report)
    return report


def reconcile(ledger, filename, *, provider=None, account=None, expected_count=None, expected_total=None,
              links=None, distinct=None, confirmed_image=False):
    """Plan an import using existing source identities and the selected statement controls."""
    source = parse_file(filename, provider=provider, currency=ledger["currency"])
    links, distinct = links or {}, set(distinct or [])
    seen, conflicts = {}, set()
    by_id = {row["id"]: row for row in ledger["transactions"]}
    index = CandidateIndex(ledger["transactions"])
    for row in ledger["transactions"]:
        identities = source_ids(row) | {source_key(evidence) for evidence in row.get("sources", [])}
        for identity in identities:
            if identity in seen and seen[identity]["id"] != row["id"]:
                conflicts.add(identity)
            seen[identity] = row
    operations, dispositions, review = [], [], []
    updates = {}
    for item in source["rows"]:
        row, line = item["candidate"], item["line"]
        if row.get("source") == "image" and not confirmed_image:
            review.append({"line": line, "reason": "Image extraction needs user confirmation before importing"})
            continue
        if item["state"] != "ready":
            dispositions.append({"line": line, "state": item["state"], "status": item["status"]})
            if item["state"] == "review":
                review.append({"line": line, "source": row["sources"][0], "reason": "Unsupported or unfinished source event"})
            continue
        evidence = row["sources"][0]
        if source_key(evidence) in conflicts:
            review.append({"line": line, "source": evidence, "reason": "This source identifies multiple stored transactions"})
            continue
        existing = seen.get(source_key(evidence))
        linked = links.get(str(line))
        if linked:
            if existing and existing["id"] != linked:
                review.append({"line": line, "source": evidence, "reason": "This source already belongs to a different transaction"})
                continue
            existing = by_id.get(linked)
            if not existing:
                raise ValueError("Explicit source link points to a missing transaction")
            if linked in updates or distinct_sources(existing, row):
                review.append({"line": line, "source": evidence, "reason": "Distinct source orders cannot share this transaction", "id": linked})
                continue
        conflict = _bind_accounts(ledger, item, account, existing)
        if conflict:
            review.append({"line": line, "source": evidence, "reason": conflict,
                           "id": existing["id"] if existing else None, "statement_account": item["statement_account"]})
            continue
        if existing:
            same = all(existing.get(k, ledger["currency"] if k == "currency" else None) == row.get(k) for k in ("amount", "currency", "type"))
            if not same:
                review.append({"line": line, "reason": "Source identity conflicts with stored financial values", "id": existing["id"]})
                continue
            additions = {key: row[key] for key in ("account_id", "to_account_id") if row.get(key) and not existing.get(key)}
            if linked and (additions or evidence not in existing.get("sources", [])):
                update = {**existing, **additions, "sources": list(existing.get("sources", []))}
                if evidence not in update["sources"]:
                    update["sources"].append(evidence)
                updates[linked] = update
                seen[source_key(evidence)] = update
                dispositions.append({"line": line, "state": "linked", "id": existing["id"]})
            else:
                dispositions.append({"line": line, "state": "existing", "id": existing["id"]})
            continue
        candidates = []
        for _, tx in index.nearby(row):
            if distinct_sources(tx, row):
                continue
            if merchant_similarity(tx, row) >= 0.82 or (
                tx.get("occurred_at", "")[:10] == row["occurred_at"][:10] and not tx.get("merchant") and not row["merchant"]
            ):
                candidates.append(tx["id"])
        if candidates and str(line) not in distinct:
            review.append({"line": line, "reason": "Possible overlapping source; link or mark as a distinct purchase", "candidates": candidates})
            continue
        if isinstance(filename, bytes) and not row.get("id"):
            # The same preview and apply must name the same source row.
            key = repository.fingerprint([ledger["ledger_id"], source["file_hash"], line])
            row["id"] = "tx_" + row["occurred_at"][:10].replace("-", "") + "_" + key[:20]
        row = proposals.normalize_row(ledger, row)
        operations.append({"action": "add", "after": row})
        seen[source_key(evidence)] = row
        dispositions.append({"line": line, "state": "new", "id": row["id"]})
    operations.extend({"action": "update", "id": key, "after": row} for key, row in updates.items())
    count = len(source["rows"]) + len(source["errors"])
    total = money_sum(item["candidate"]["amount"] for item in source["rows"])
    mismatches = []
    expected_count = expected_count if expected_count is not None else source["declared_count"]
    if expected_count is not None and count != expected_count:
        mismatches.append({"kind": "count", "expected": expected_count, "actual": count})
    if expected_total is not None and decimal_amount(expected_total) != decimal_amount(total):
        mismatches.append({"kind": "total", "expected": expected_total, "actual": total})
    for kind, expected in source["declared_totals"].items():
        actual = money_sum(item["candidate"]["amount"] for item in source["rows"] if item["source_type"] == kind and item["state"] != "excluded")
        if decimal_amount(expected) != decimal_amount(actual):
            mismatches.append({"kind": kind, "expected": expected, "actual": actual})
    from ..domain.model import now_iso
    from .generative_ui import transaction
    report = {"preview_version": 1, "context": proposals.context_token(ledger), "currency": ledger["currency"],
              "generated_at": now_iso(),
              "preview_rows": [{"line": r["line"], **transaction(r["candidate"])} for r in source["rows"]],
              "source": {k: v for k, v in source.items() if k != "rows"}, "count": count, "source_total": total,
              "dispositions": dispositions, "review": review, "mismatches": mismatches,
              "ready": not source["errors"] and not review and not mismatches}
    if report["ready"]:
        record_id = "import_" + source["file_hash"]
        if not any(r.get("id") == record_id for r in ledger.get("imports", [])):
            # The statement total includes excluded and previously imported
            # lines. Keep their disposition, not a second copy of raw cells.
            # Source identities remain stable when devices unify local row IDs.
            evidence = []
            for item, disposition in zip(source["rows"], dispositions):
                row = item["candidate"]
                evidence.append({"line": item["line"], "state": disposition["state"],
                                 "amount": row["amount"], "day": row["occurred_at"][:10],
                                 "type": row["type"], "source_type": item["source_type"],
                                 "source_id": row["sources"][0].get("transaction_id"),
                                 **{k: row[k] for k in ("account_id", "to_account_id") if row.get(k)}})
            operations.append({"action": "add", "collection": "imports", "after": {"id": record_id,
                "file_hash": source["file_hash"], "provider": source["provider"], "count": count,
                "reconciliation": evidence,
                "source_total": total, "coverage": {"min": min((r["candidate"]["occurred_at"] for r in source["rows"]), default=None), "max": max((r["candidate"]["occurred_at"] for r in source["rows"]), default=None)},
                "completeness": "source_totals_checked" if expected_count is not None or source["declared_totals"] or expected_total is not None else "rows_only"}})
    return report, operations


def import_legacy(path, filename, *, currency=None, allow_duplicate=False, confirmed_image=False):
    """Compatibility entry uses the same reconciliation and commit engine."""
    from ..storage.documents import ledger_lock
    with ledger_lock(path):
        if not Path(path).exists():
            repository.save(path, repository.load(path, currency=currency or "CNY"))
        distinct = [str(r["line"]) for r in parse_file(filename)["rows"]] if allow_duplicate else []
        report = prepare(path, filename, distinct=distinct, confirmed_image=confirmed_image)
        if not report["ready"]:
            raise ValueError("Import needs review; use import prepare to inspect errors, overlaps and source totals")
        receipt = proposals.commit(path, report["proposal"])
        ids = [op["id"] for op in report["proposal"]["operations"] if op["action"] == "add" and op.get("collection", "transactions") == "transactions"]
        return {"input": str(filename), "added": len(ids), "ids": ids, "receipt": receipt}
