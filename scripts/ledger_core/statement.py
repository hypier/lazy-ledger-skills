"""Pure adapters for local CSV and TSV statements. No ledger or profile access."""
import csv
import hashlib
import io
import re
from pathlib import Path

from .domain.sources import REFERENCE_FIELDS, REPAYMENT_FEES, reference_value, repayment_exception, transfer_hint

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


def cell(row, name):
    return next((str(row[k]).strip().strip("\t") for k in ALIASES[name] if row.get(k) not in (None, "")), "")


def classify(row, direction, status):
    kind = {"消费": "expense", "还款": "transfer", "支出": "expense", "收入": "income", "退款": "refund",
            "expense": "expense", "income": "income", "refund": "refund", "transfer": "transfer"}.get(direction)
    refund_original = kind == "expense" and "退款" in status
    if "退款成功" in status and kind != "expense":
        kind = "refund"
    excluded = any(word in status for word in ("交易关闭", "已关闭", "交易失败", "已撤销", "交易取消", "已取消"))
    successes = {"支付成功", "交易成功", "退款成功", "对方已收钱", "已存入零钱", "转账成功", "收款成功",
                 "已转账", "已收款", "还款成功", "提现已到账", "成功", "success", "completed"}
    # A debit/credit is a statement direction. It need not represent
    # household consumption/earnings. Reconcile control totals against
    # the original direction even when the event is a transfer.
    split_amount = "支出金额" in row or "收入金额" in row
    source_type = direction if split_amount else kind
    nature = row.get("交易性质")
    description = " ".join((cell(row, "note"), cell(row, "merchant"), row.get("交易类型") or "",
                            nature or "", direction or ""))
    exception = repayment_exception(description)
    pending = not excluded and (kind is None or refund_original or bool(status and status not in successes))
    if nature in ("退款", "refund"):
        pending |= not excluded and kind == "expense"
        kind = "refund"
    elif exception:
        # A repayment heading can also cover separately charged fees. An
        # ambiguous reversal or failed payment needs review, never principal.
        pending |= not excluded and (exception not in REPAYMENT_FEES or source_type != "expense")
    elif kind in {"income", "expense"} and (nature in ("还款", "transfer") or transfer_hint(description)):
        kind = "transfer"
    destination = kind == "transfer" and (source_type == "income" or direction == "还款")
    return kind, source_type, destination, excluded, pending


_LIMIT = 20 * 1024 * 1024
_PROVIDERS = {"wechat", "alipay", "bank", "credit", "normalized"}
_POSTING_DATES = ("记账日期", "入账日期", "记账时间", "入账时间")
_LABELS = {"收入": "income", "支出": "expense", "退款": "refund", "转账": "transfer"}
_OPTIONS = {"issuer", "account_id", "to_account_id", "source_tz", "currency",
            "expected_count", "expected_total", "controls", "confirmed_image", "accounts"}


def cents(value, *, allow_zero=False):
    """Convert an unsigned decimal string exactly, independent of decimal context."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value):
        raise ValueError("invalid_amount", {})
    whole, _, fraction = value.partition(".")
    digits = (whole + fraction.ljust(2, "0")).lstrip("0") or "0"
    if len(digits) > 19 or int(digits) > 2**63 - 1 or (digits == "0" and not allow_zero):
        raise ValueError("invalid_amount", {})
    return int(digits)


def _money(text):
    # Disallow broken thousands separators rather than silently shifting digits.
    text = re.sub(r"^[¥￥]\s*", "", text.strip())
    if "," in text and not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,2})?", text):
        raise ValueError("invalid_amount", {})
    return cents(text.replace(",", ""), allow_zero=True)


def _read(path):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(_LIMIT + 1)
    except (OSError, TypeError, ValueError):
        raise ValueError("unsafe_path", {}) from None
    if len(raw) <= _LIMIT and b"\x00" not in raw:
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                return raw.decode(encoding), hashlib.sha256(raw).hexdigest()
            except UnicodeDecodeError:
                pass
    raise ValueError("invalid_request", {})


def _layout(lines, provider):
    for start, line in enumerate(lines[:100]):
        for delimiter in ("\t", ","):
            fields = [s.strip() for s in next(csv.reader([line], delimiter=delimiter))]
            if not set(fields).intersection(ALIASES["amount"]) or not set(fields).intersection(
                    ALIASES["date"] + _POSTING_DATES):
                continue
            if len(set(fields)) != len(fields):
                raise ValueError("invalid_request", {"row": start + 1})
            header = "".join(lines[:start])
            if not provider:
                if "支出金额" in fields or "收入金额" in fields:
                    provider = "bank"
                elif "消费日期" in fields or set(fields).intersection(_POSTING_DATES):
                    provider = "credit"
                elif "微信" in header or "交易单号" in fields:
                    provider = "wechat"
                elif "支付宝" in header or "交易号" in fields or "交易订单号" in fields:
                    provider = "alipay"
                else:
                    provider = "normalized"
            if provider not in _PROVIDERS:
                raise ValueError("invalid_request", {})
            return header, fields, delimiter, start + 1, provider
    raise ValueError("invalid_request", {})


def _direction(row):
    if "支出金额" in row or "收入金额" in row:
        debit, credit = (_money(row.get(key) or "0") for key in ("支出金额", "收入金额"))
        if bool(debit) == bool(credit):
            raise ValueError("invalid_amount", {})
        return ("expense", debit) if debit else ("income", credit)
    return row.get("kind") or cell(row, "direction"), _money(cell(row, "amount"))


def _accounts(row, options, provider, destination):
    """Use confirmed IDs or a unique exact name supplied by the caller."""
    result = {}
    accounts = options.get("accounts", [])
    statement_side = "to_account" if destination else "account"
    for name in ("account", "to_account"):
        key = name + "_id"
        supplied = options.get("account_id") if name == statement_side else None
        ids = {value for value in (row.get(key), supplied) if value}
        if name == "to_account" and options.get(key):
            ids.add(options[key])
        labels = [row[name]] if row.get(name) else []
        if name == "account" and provider in ("wechat", "alipay"):
            method = cell(row, "method")
            if method and method not in {"银行卡", "信用卡", "储蓄卡", "借记卡"} and any(
                    a.get("name") == method and a.get("type") in ("bank", "credit") for a in accounts):
                labels.append(method)
        for label in labels:
            matches = [a["id"] for a in accounts if label in (a.get("name"), a["id"])]
            if len(matches) != 1:
                raise ValueError("invalid_reference", {})
            ids.add(matches[0])
        if len(ids) > 1:
            raise ValueError("route_mismatch", {})
        if ids:
            result[key] = ids.pop()
    return result


def _refs(row, provider, options, kind, digest, number):
    refs = []

    def add(namespace, value):
        value = reference_value(value)
        if not value:
            return
        if namespace in ("bank", "credit"):
            # The issuer's actual uniqueness scope must be explicit. A funding
            # account or the last digits of a card do not establish that scope.
            issuer = options.get("issuer")
            if not issuer:
                raise ValueError("invalid_reference", {"field": "issuer"})
            namespace += "/" + issuer
        refs.append({"namespace": namespace, "ref": value})

    for field, namespace in REFERENCE_FIELDS.items():
        add(namespace, row.get(field))
    identity = cell(row, "id")
    if kind == "refund":
        identity = row.get("退款单号") or row.get("退款交易号") or identity
    add(provider if provider != "normalized" else "derived", identity)
    if provider in ("wechat", "alipay") and kind != "refund":
        add(provider + "_order", row.get("商户单号") or row.get("商家订单号") or row.get("商户订单号"))
    if not any(ref["namespace"] != "derived" for ref in refs):
        add("row/" + digest, number)
    return refs


def work_receipt_eligible(item, *, description=""):
    """Only a receiving leg can be reclassified as an external work receipt."""
    if (item.get("source_type") != "income" or item.get("source_cancelled") or item.get("skip")
            or item.get("original_id") or item.get("allocations") or item.get("work_source")
            or item.get("channel") == "credit" or item.get("provider") == "credit"
            or any(ref["namespace"].startswith("credit/") for ref in item.get("refs", []))):
        return False
    text = " ".join((item.get("note") or "", item.get("merchant") or "", description))
    if re.search(r"还款|退款|refund|repayment", re.sub(r"\s+", "", text), re.I) or transfer_hint(text) == "credit_repayment":
        return False
    return ((item.get("kind") == "income" and not item.get("to_account_id"))
            or (item.get("kind") == "transfer" and not item.get("account_id")))


def _item(row, number, provider, options, digest):
    direction, value = _direction(row)
    if not value:
        raise ValueError("invalid_amount", {})
    kind, source_type, destination, cancelled, pending = classify(row, direction, cell(row, "status"))
    if pending or (row.get("source") == "image" and not options.get("confirmed_image")):
        raise ValueError("confirmation_required", {})
    occurred = cell(row, "date")
    if not occurred:
        # A bank posting time never establishes a consumption instant.
        posted = next((row[k] for k in _POSTING_DATES if row.get(k)), "")
        occurred = re.split(r"[ T]", posted, maxsplit=1)[0]
    occurred = occurred.replace("/", "-")
    item = {"row": number, "source": "import", "kind": kind, "source_type": source_type,
            "occurred_at": occurred, "date_only": len(occurred) == 10,
            "amount": f"{value // 100}.{value % 100:02d}",
            "merchant": cell(row, "merchant"), "note": cell(row, "note"),
            "refs": _refs(row, provider, options, kind, digest, number),
            **_accounts(row, options, provider, destination)}
    if provider != "normalized":
        item["channel"] = provider
    elif row.get("channel") or row.get("method"):
        item["channel"] = row.get("channel") or row["method"]
    if item.get("channel") in ("bank", "credit"):
        method = cell(row, "method")
        if re.search(r"微信|财付通|支付宝", method) and method not in item["note"]:
            item["note"] = (method + " " + item["note"]).strip()
    if cancelled:
        item["source_cancelled"] = True
    if row.get("date_only"):
        flag = row["date_only"].lower()
        if flag not in ("1", "true", "0", "false") or (flag in ("1", "true")) != item["date_only"]:
            raise ValueError("invalid_time", {})
    if row.get("source_tz") and options.get("source_tz", row["source_tz"]) != row["source_tz"]:
        raise ValueError("invalid_time", {})
    if row.get("source_tz") or options.get("source_tz"):
        item["source_tz"] = row.get("source_tz") or options["source_tz"]
    for key in ("category", "currency", "original_id", "work_source", "member_id"):
        if row.get(key):
            item[key] = row[key]
    if options.get("currency") and item.get("currency", options["currency"]) != options["currency"]:
        raise ValueError("invalid_request", {})
    if row.get("excluded_from_totals"):
        flag = row["excluded_from_totals"].lower()
        if flag not in ("1", "true", "yes", "0", "false", "no"):
            raise ValueError("invalid_request", {})
        item["excluded_from_totals"] = int(flag in ("1", "true", "yes"))
    if kind == "transfer":
        item["excluded_from_totals"] = 1
    description = " ".join((row.get("交易性质") or "", row.get("交易类型") or "", cell(row, "status")))
    if work_receipt_eligible(item, description=description):
        item["work_receipt_eligible"] = True
    return item


def _controls(header, options, items):
    # Null means undeclared. Never manufacture independent controls from detail.
    controls = {"count": None, **{kind + "_cents": None for kind in _LABELS.values()}}
    counts = {}
    actual = {key: 0 for key in controls}
    total = 0
    for item in items:
        actual["count"] += 1
        amount = cents(item["amount"])
        total += amount
        if not item.get("source_cancelled"):
            key = item["source_type"] + "_cents"
            actual[key] += amount
            counts[key] = counts.get(key, 0) + 1

    def check(key, value):
        if key not in controls or type(value) is not int or value < 0:
            raise ValueError("invalid_request", {})
        if actual[key] != value:
            raise ValueError("control_mismatch", {"field": key})
        controls[key] = value

    pattern = r"(?:(收入|支出|退款|转账)[ \t]*[：:共]|共)[ \t]*([0-9]+)[ \t]*笔"
    subtotal = re.compile(r"[ ，,\t]*(?:(?:金额|合计)[：:]?[ \t]*)?([^笔元\r\n]+)元")
    for entry in re.finditer(pattern, header):
        label, count = entry.groups()
        if len(count) > 19:
            raise ValueError("control_mismatch", {})
        if not label:
            check("count", int(count))
            continue
        key = _LABELS[label] + "_cents"
        if counts.get(key, 0) != int(count):
            raise ValueError("control_mismatch", {"field": key})
        amount = subtotal.match(header, entry.end())
        if amount:
            check(key, _money(amount[1]))
    for key, value in options.get("controls", {}).items():
        if key not in controls:
            raise ValueError("invalid_request", {})
        if value is not None:
            check(key, value)
    if options.get("expected_count") is not None:
        check("count", options["expected_count"])
    if options.get("expected_total") is not None and cents(options["expected_total"], allow_zero=True) != total:
        raise ValueError("control_mismatch", {})
    return controls


def read_statement(path, provider, options):
    if (not isinstance(options, dict) or options.keys() - _OPTIONS
            or not isinstance(options.get("controls", {}), dict)
            or type(options.get("confirmed_image", False)) is not bool
            or not isinstance(options.get("accounts", []), list)
            or not all(isinstance(a, dict) and isinstance(a.get("id"), str)
                       for a in options.get("accounts", []))
            or (provider is not None and not isinstance(provider, str))):
        raise ValueError("invalid_request", {})
    for key in ("issuer", "account_id", "to_account_id", "source_tz", "currency"):
        if key in options and (not isinstance(options[key], str) or not options[key].strip()):
            raise ValueError("invalid_request", {})
    text, digest = _read(path)
    lines = io.StringIO(text, newline="").readlines()
    items = []
    number = 1
    try:
        header, fields, delimiter, offset, provider = _layout(lines, provider)
        reader = csv.reader(lines[offset:], delimiter=delimiter, strict=True)
        while True:
            number = offset + reader.line_num + 1
            values = next(reader, None)
            if values is None:
                break
            if not any(v.strip() for v in values):
                continue
            if len(values) != len(fields):
                raise ValueError("invalid_request", {})
            row = dict(zip(fields, (v.strip() for v in values)))
            items.append(_item(row, number, provider, options, digest))
    except csv.Error:
        raise ValueError("invalid_request", {"row": number}) from None
    except ValueError as error:
        code, detail = error.args
        raise ValueError(code, {"row": number, **detail}) from None
    if not items:
        raise ValueError("invalid_request", {})
    return {"items": items, "controls": _controls(header, options, items), "file_hash": digest}
