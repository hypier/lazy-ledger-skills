"""Read current and legacy source evidence without changing stored transactions."""
import re
from collections import defaultdict
from datetime import date
from difflib import SequenceMatcher

# A merchant order number and the payment provider's transaction ID are
# different namespaces, even if the printed values happen to coincide.
REFERENCE_FIELDS = {
    "wechat_transaction_id": "wechat",
    "wechat_merchant_order_id": "wechat_order",
    "alipay_transaction_id": "alipay",
    "bank_statement_ref": "bank",
    "credit_statement_ref": "credit",
    "derived_ref": "derived",
}
REFERENCE_NAMES = {provider: name for name, provider in REFERENCE_FIELDS.items()}


def reference_value(value):
    value = str(value or "").strip()
    return "" if value.lower() in {"-", "--", "/", "无", "n/a", "null", "none"} else value


def source_ids(row):
    """An export line without a real transaction number cannot disprove a match."""
    ids = {(provider, value) for field, provider in REFERENCE_FIELDS.items()
           if (value := reference_value(row.get(field)))}
    for item in row.get("sources") or ():
        if isinstance(item, dict) and item.get("provider"):
            value = reference_value(item.get("transaction_id"))
            if value:
                ids.add((str(item["provider"]), value))
    return ids


def distinct_sources(left, right):
    """Only different authoritative IDs from the same provider separate purchases."""
    first, second = source_ids(left), source_ids(right)
    if first & second:
        return False
    return bool({p for p, _ in first} & {p for p, _ in second})


def category_confirmed(row):
    fields = row.get("field_evidence")
    category = fields.get("category") if isinstance(fields, dict) else None
    if not isinstance(category, dict) or not row.get("category") or category.get("value") != row["category"]:
        return False
    if category.get("kind") in {"user", "user_confirmed", "confirmed_rule"}:
        return True
    evidence = category.get("evidence") or {}
    return category.get("kind") == "correction" and isinstance(evidence, dict) and (
        evidence.get("user_confirmed") is True or evidence.get("kind") == "user"
    )


REPAYMENT_FEES = ("手续费", "服务费", "利息", "违约金")


def repayment_exception(text):
    """Return the evidence that this is not a completed principal payment."""
    if "还" not in text:
        return None
    compact = re.sub(r"\s+", "", text)
    if not re.search(r"还款|还了?(?:信用卡|贷记卡|花呗|白条)|(?<=卡)还了?[\u4e00-\u9fff]{1,6}信用卡", compact):
        return None
    return next((word for word in ("失败", "退回", "未成功", "已撤销", *REPAYMENT_FEES)
                 if word in compact), None)


def transfer_hint(text):
    """A reason to check the route, never an inferred destination account."""
    text = re.sub(r"\s+", "", str(text or ""))
    if repayment_exception(text) or any(word in text for word in REPAYMENT_FEES):
        return None
    if re.search(r"(信用卡|贷记卡|花呗|白条)(自动|预约|跨行)?还款|还(信用卡|贷记卡|花呗|白条)", text):
        return "credit_repayment"
    if re.search(r"(本人|自己|同名).{0,8}(调拨|划转|互转|转账|转入|转出)|内部(调拨|划转|转账)|账户(间)?调拨|微信提现|支付宝提现", text):
        return "own_transfer"
    return None


def normalized_merchant(transaction):
    value = (transaction.get("merchant") or transaction.get("bank_counterparty")
             or transaction.get("credit_statement_description") or transaction.get("note") or "")
    return re.sub(r"[\W_]+", "", str(value).lower())


def merchant_similarity(left, right):
    first, second = normalized_merchant(left), normalized_merchant(right)
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    if first in second or second in first:
        return 0.95
    return SequenceMatcher(None, first, second).ratio()


def transaction_day(transaction):
    try:
        return date.fromisoformat(str(transaction.get("occurred_at") or "")[:10])
    except ValueError:
        return None


class CandidateIndex:
    """Only compare equal cash movements within the requested posting window."""

    def __init__(self, transactions):
        self.buckets = defaultdict(lambda: defaultdict(list))
        for index, row in enumerate(transactions):
            day = transaction_day(row)
            if day:
                self.buckets[self._key(row)][day.toordinal()].append((index, row))

    @staticmethod
    def _key(row):
        try:
            amount = round(float(row.get("amount") or 0), 2)
        except (TypeError, ValueError):
            amount = None
        return row.get("type"), amount

    def nearby(self, row, window_days=1):
        day = transaction_day(row)
        key = self._key(row)
        if day is None or key[1] is None:
            return
        days = self.buckets.get(key, {})
        ordinal = day.toordinal()
        window = range(ordinal - window_days, ordinal + window_days + 1)
        # Also handle user-specified windows larger than the entire ledger.
        for number in (days if len(days) <= 2 * window_days + 1 else window):
            if number in window:
                yield from days.get(number, ())
