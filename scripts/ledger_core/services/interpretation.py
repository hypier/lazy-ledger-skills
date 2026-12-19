"""Natural-language event interpretation; no persistence."""
import re
from datetime import datetime
from decimal import Decimal
from ledger_core.domain import work_funds
from ledger_core.domain.model import default_currency
from ledger_core.domain.money import decimal_amount
from ledger_core.domain.metrics import tx_day, compact_candidate
from ledger_core.domain.sources import REPAYMENT_FEES, repayment_exception, source_ids, transfer_hint

from ledger_core.domain.vocabulary import (
    ACCOUNT_KEYWORDS, ADVANCE_KEYWORDS, AMOUNT_RE, CARD_SUFFIX_RE, CATEGORY_KEYWORDS,
    CHINESE_DIGITS, CLOCK_RE, DATE_TOKEN_RE, FALLBACK_MERCHANTS, INCOME_ONLY_CATEGORIES,
    KNOWN_MERCHANTS, METHOD_KEYWORDS, MISSING_AMOUNT_RE, ORIGINAL_PRICE_RE, PAID_AMOUNT_RE, QUANTITY_RE,
    RED_PACKET_EXPENSE_KEYWORDS, RED_PACKET_INCOME_KEYWORDS, REIMBURSE_EXPECTED_KEYWORDS,
    REIMBURSE_INCOME_KEYWORDS, REPAYMENT_INCOME_KEYWORDS, TAG_KEYWORDS, TOTAL_AMOUNT_RE,
    TRANSFER_VERBS, TYPE_KEYWORDS, TYPE_LABELS, TYPE_LINE_MAP,
)
from ledger_core.services.common import (apply_account_fields, apply_aliases_to_text, infer_transfer_route, parse_when, preferred_category, safe_amount, unique_tags, visible_accounts)
from ledger_core.services.habits import apply_habit_to_proposal, apply_usage_defaults, match_habit


def classify_event_detailed(text):
    """Decide the economic event once and say *why*.

    Returns a dict with ``event``, ``type``, ``category``, ``flags``,
    ``confidence`` and ``reasons``. Type and category are derived together so
    they cannot contradict each other, and every branch records the evidence
    that fired, which lets the assistant explain a decision instead of
    asserting it.

    ``reasons`` is a list of ``{"rule": ..., "match": ...}`` entries in firing
    order; the last one is the decisive rule.
    """
    reasons = []

    def decide(event, tx_type, category, flags=None, confidence=1.0, rule="", match=""):
        if rule:
            reasons.append({"rule": rule, "match": match})
        return {
            "event": event,
            "type": tx_type,
            "category": category,
            "flags": flags or {},
            "confidence": confidence,
            "reasons": reasons,
        }

    exception = repayment_exception(text)
    if exception in REPAYMENT_FEES:
        return decide("repayment_fee", "expense", "其他", rule="repayment_exception", match=exception)
    if exception:
        return decide("unconfirmed_repayment", None, None, confidence=0,
                      rule="repayment_exception", match=exception)
    route = infer_transfer_route(text)
    if route:
        return decide("own_account_transfer", "transfer", "转账", {}, 0.9,
                      "TRANSFER_ROUTE_RE", "->".join(str(part) for part in route if part))
    if transfer_hint(text):
        return decide("own_account_transfer", "transfer", "转账", confidence=0.8)
    for keyword in REPAYMENT_INCOME_KEYWORDS:
        if keyword in text:
            return decide("repayment_arrival", "income", "收入", {"reimburse": True}, 0.9,
                          "REPAYMENT_INCOME_KEYWORDS", keyword)
    for keyword in REIMBURSE_INCOME_KEYWORDS:
        if keyword in text:
            # Reimbursement arriving is income, and it settles an earlier advance.
            return decide("reimbursement_arrival", "income", "收入", {"reimburse": True}, 0.95,
                          "REIMBURSE_INCOME_KEYWORDS", keyword)
    for keyword in REIMBURSE_EXPECTED_KEYWORDS:
        if keyword in text:
            # "打车26，公司报销" is money going out that will come back: an
            # advance, not income. Getting this backwards moves the period total
            # in the wrong direction, which is worse than any mis-labelled row.
            return decide("advance_expected", "expense", "其他", {"advance": True}, 0.75,
                          "REIMBURSE_EXPECTED_KEYWORDS", keyword)
    for keyword in RED_PACKET_INCOME_KEYWORDS:
        if keyword in text:
            return decide("red_packet_received", "income", "红包", {}, 0.9,
                          "RED_PACKET_INCOME_KEYWORDS", keyword)
    for keyword in RED_PACKET_EXPENSE_KEYWORDS:
        if keyword in text:
            return decide("red_packet_sent", "expense", "红包", {}, 0.9,
                          "RED_PACKET_EXPENSE_KEYWORDS", keyword)
    for keyword in ADVANCE_KEYWORDS:
        if keyword in text:
            # Advance/loan: cash leaves now but is owed back, so it must not count
            # as ordinary spending.
            return decide("advance_out", "expense", "其他", {"advance": True}, 0.7,
                          "ADVANCE_KEYWORDS", keyword)
    for tx_type, keywords in TYPE_KEYWORDS.items():
        for keyword in keywords:
            if keyword in text:
                if tx_type == "income":
                    return decide("income", tx_type, ("红包" if "红包" in text else "收入"), {}, 1.0,
                                  "TYPE_KEYWORDS[income]", keyword)
                if tx_type == "transfer":
                    return decide("own_account_transfer", tx_type, "转账", {}, 1.0,
                                  "TYPE_KEYWORDS[transfer]", keyword)
                return decide(tx_type, tx_type, None, {}, 1.0, f"TYPE_KEYWORDS[{tx_type}]", keyword)
    for verb in TRANSFER_VERBS:
        if verb in text:
            return decide("own_account_transfer", "transfer", "转账", {}, 0.8, "TRANSFER_VERBS", verb)
    for category in CATEGORY_KEYWORDS:
        if category in text:
            return decide("spending", "expense", category, {}, 1.0, "CATEGORY_KEYWORDS[exact]", category)
    for category, keywords in CATEGORY_KEYWORDS.items():
        for keyword in keywords:
            if keyword in text:
                # A category-only cue such as "报销" without arrival language is an
                # advance awaiting settlement, not a finished expense.
                if category in INCOME_ONLY_CATEGORIES:
                    return decide("advance_expected", "expense", "其他", {"advance": True}, 0.7,
                                  "CATEGORY_KEYWORDS[income-only]", keyword)
                return decide("spending", "expense", category, {}, 1.0, f"CATEGORY_KEYWORDS[{category}]", keyword)
    # Nothing matched: the row is still spending, but we say so honestly.
    return decide("unknown_spending", "expense", "其他", {}, 0.6, "fallback", "no keyword matched")


def infer_type(text):
    return classify_event_detailed(text)["type"]


def infer_category(text, tx_type="expense"):
    category = classify_event_detailed(text)["category"]
    if category is None:
        category = "其他"
    if tx_type == "income":
        return "红包" if "红包" in text else "收入"
    # Never let a type/category mismatch leak out through this legacy helper.
    if category in INCOME_ONLY_CATEGORIES and tx_type != "income":
        return "其他"
    return category


def infer_method(text):
    for method, keywords in METHOD_KEYWORDS.items():
        if any(keyword in text for keyword in keywords):
            return method
    return None


def infer_account(text, method=None):
    for account, keywords in ACCOUNT_KEYWORDS.items():
        if any(keyword in text for keyword in keywords):
            return account
    return None


def infer_tags(text):
    tags = []
    for tag, keywords in TAG_KEYWORDS.items():
        if any(keyword in text for keyword in keywords):
            tags.append(tag)
    return tags


def extract_date_token(text):
    match = DATE_TOKEN_RE.search(text)
    return match.group(0) if match else None


def parse_amount_line(line):
    stripped = line.replace(",", "").replace(" ", "").replace("元", "")
    stripped = stripped.replace("¥", "").replace("￥", "")
    sign = "+" if stripped.startswith("+") else ("-" if stripped.startswith("-") else None)
    if stripped[:1] in "+-":
        stripped = stripped[1:]
    if re.fullmatch(r"\d+(?:\.\d{1,2})?", stripped):
        return sign, stripped
    return None


def chinese_amount(value):
    """Convert the common short Chinese money forms used in chat."""
    if value.isdigit():
        return int(value)
    if "万" in value:
        large, small = value.split("万", 1)
        if not large or "万" in small:
            raise SystemExit("Ambiguous amount")
        return chinese_amount(large) * 10000 + (chinese_amount(small) if small else 0)
    total = 0
    current = 0
    units = {"十": 10, "百": 100, "千": 1000}
    for char in value:
        if char in CHINESE_DIGITS:
            current = CHINESE_DIGITS[char]
        elif char in units:
            total += (current or 1) * units[char]
            current = 0
        else:
            return None
    return total + current


def _transaction_time(text, date_token, without_date):
    value = parse_when(date_token)
    clock = CLOCK_RE.search(without_date)
    if not clock:
        return value
    hour = int(chinese_amount(clock["hour"]))
    if re.search(r"昨晚|今晚|前晚|昨夜|下午|傍晚|晚上|夜里", text) and hour < 12:
        hour += 12
    elif hour == 12 and "凌晨" in text:
        hour = 0
    minute = 30 if clock["half"] else int(clock["minute"] or clock["minutes"] or 0)
    try:
        return datetime.fromisoformat(value).replace(
            hour=hour, minute=minute, second=int(clock["second"] or 0)
        ).isoformat(timespec="seconds")
    except ValueError as exc:
        raise SystemExit("Invalid transaction time") from exc


def _money_tokens(text):
    # Keep character offsets stable so splitting never rewrites the user's evidence.
    masked = text
    for pattern in (DATE_TOKEN_RE, CLOCK_RE, CARD_SUFFIX_RE, QUANTITY_RE, ORIGINAL_PRICE_RE):
        masked = pattern.sub(lambda m: " " * len(m[0]), masked)
    matches = list(AMOUNT_RE.finditer(masked))
    for label in (PAID_AMOUNT_RE, TOTAL_AMOUNT_RE):
        labeled = [m for m in matches if label.search(masked[:m.start()])]
        if labeled:
            return masked, labeled
    return masked, matches


def extract_amount(text):
    cleaned, matches = _money_tokens(text)
    if not matches:
        return None, cleaned
    if len(matches) > 1:
        raise SystemExit("Multiple amounts found: " + ", ".join(m[0] for m in matches))
    match = matches[0]
    whole = match["whole"].replace(",", "")
    if not whole[0].isdigit():
        whole = chinese_amount(whole)
    jiao = chinese_amount(match["jiao"] or "0")
    fen = chinese_amount(match["fen"] or match["fen_only"] or "0")
    try:
        amount = decimal_amount(whole) + decimal_amount(10 * jiao + fen) / 100
    except ValueError as exc:
        raise SystemExit("Invalid amount") from exc
    return float(amount), AMOUNT_RE.sub(" ", cleaned)


def strip_known_tokens(text):
    for category_name, keywords in CATEGORY_KEYWORDS.items():
        text = text.replace(category_name, " ")
        for keyword in keywords:
            if keyword in KNOWN_MERCHANTS:
                continue
            text = text.replace(keyword, " ")
    for keywords in list(TYPE_KEYWORDS.values()) + list(METHOD_KEYWORDS.values()) + list(TAG_KEYWORDS.values()):
        for keyword in keywords:
            text = text.replace(keyword, " ")
    for word in ("支出", "收入", "退款", "转账", "记账", "从", "转到", "转给", "转入"):
        text = text.replace(word, " ")
    return text


def infer_merchant(cleaned_text, category, original_text=""):
    haystack = f"{cleaned_text} {original_text}"
    for merchant in KNOWN_MERCHANTS:
        if merchant in haystack:
            return merchant
    text = strip_known_tokens(MISSING_AMOUNT_RE.sub(" ", cleaned_text))
    text = re.sub(r"[，,。；;:：()（）\[\]【】]", " ", text)
    parts = [part.strip() for part in text.split() if part.strip()]
    parts = [part for part in parts if part != category]
    # A single leftover character is a fragment of the original phrase (给, 的,
    # 买), not a merchant name; prefer the fallback list over it.
    parts = [part for part in parts if len(part) > 1 and part not in {
        "买了", "花了", "用了", "一共", "合计", "总计", "实付", "的卡", "付了", "付的",
        "早上", "晚上", "上午", "下午",
    }]
    if parts:
        return parts[0]
    for merchant in FALLBACK_MERCHANTS:
        if merchant in original_text:
            return merchant
    return None


def split_line_by_amounts(line):
    line = line.strip()
    if not line:
        return []
    _, matches = _money_tokens(line)
    matches = sorted([*matches, *MISSING_AMOUNT_RE.finditer(line)], key=lambda m: m.start())
    if len(matches) <= 1:
        return [line]
    date_token = extract_date_token(line[:matches[0].start()])
    items = []
    start = 0
    for index, match in enumerate(matches):
        end = len(line)
        if index < len(matches) - 1:
            between = line[match.end():matches[index + 1].start()]
            separator = re.search("[，,]", between)
            end = match.end() + (separator.end() if separator else 0)
        piece = line[start:end].strip(" ，,")
        start = end
        if piece:
            if date_token and not extract_date_token(piece):
                piece = f"{date_token} {piece}"
            items.append(piece)
    return items or [line]


def split_text_items(text):
    chunks = [chunk.strip() for chunk in re.split(r"[\n；;]+", text) if chunk.strip()]
    items = []
    for chunk in chunks:
        items.extend(split_line_by_amounts(chunk))
    return items


def is_date_line(line):
    token = extract_date_token(line)
    if not token:
        return False
    remainder = line.replace(token, "").strip()
    remainder = re.sub(r"[\sT:：-]", "", remainder)
    return remainder == "" or bool(re.fullmatch(r"\d{2}", remainder))


def try_parse_stacked_rows(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 3:
        return None
    amount_lines = [line for line in lines if parse_amount_line(line)]
    if len(amount_lines) < 1:
        return None
    rows = []
    buf = {"merchant": None, "tx_type": None, "amount": None, "date": None, "sign": None}

    def flush():
        if buf["amount"] is None:
            return
        tx_type = buf["tx_type"]
        if not tx_type:
            tx_type = "income" if buf["sign"] == "+" else "expense"
        type_word = TYPE_LABELS.get(tx_type, "")
        parts = [buf["date"] or "", buf["merchant"] or "", buf["amount"], type_word]
        rows.append(" ".join(part for part in parts if part))
        buf.update(merchant=None, tx_type=None, amount=None, date=None, sign=None)

    for line in lines:
        if line in TYPE_LINE_MAP:
            buf["tx_type"] = TYPE_LINE_MAP[line]
            continue
        if is_date_line(line):
            buf["date"] = extract_date_token(line)
            continue
        parsed_amount = parse_amount_line(line)
        if parsed_amount is not None:
            sign, amount = parsed_amount
            if buf["amount"] is not None:
                flush()
            buf["amount"] = amount
            buf["sign"] = sign
            continue
        if buf["amount"] is not None and buf["merchant"]:
            flush()
        buf["merchant"] = line
    flush()
    if len(rows) >= 1 and len(amount_lines) >= 1:
        return rows
    return None


def parse_text_transaction(text, ledger=None, currency="CNY", source="text", confidence=None, require_amount=True):
    """Build a proposal from casual text.

    `require_amount=False` is for lookup paths such as `find`, where the caller
    only needs the merchant/category/date signals and has no amount to give.
    """
    raw_text = text.strip()
    if not raw_text:
        raise SystemExit("Text is required")
    raw_text = apply_aliases_to_text(ledger, raw_text)
    date_token = extract_date_token(raw_text)
    date_text_removed = raw_text.replace(date_token, " ", 1) if date_token else raw_text
    amount, amount_removed = extract_amount(date_text_removed)
    decision = classify_event_detailed(raw_text)
    if decision["event"] == "unconfirmed_repayment":
        raise SystemExit("还款未成功或已退回，请先核对实际扣款和退款记录")
    tx_type = decision["type"]
    event_category = decision["category"]
    event_flags = decision["flags"]
    merchant = infer_merchant(amount_removed, event_category, raw_text)
    merchant_category = preferred_category(ledger, merchant, None) if tx_type == "expense" else None
    category = merchant_category or event_category or "其他"
    if tx_type == "expense" and re.search(r"(?:转账-?转给|转账给|转给)", raw_text):
        category = "人情往来"
    # The debt instrument in a fee description does not identify the payer.
    funding_text = re.sub(r"信用卡|贷记卡|花呗|白条", "", raw_text) if decision["event"] == "repayment_fee" else raw_text
    method = infer_method(funding_text)
    account = infer_account(funding_text, method)
    tags = infer_tags(raw_text)
    habit = match_habit(ledger, raw_text, merchant)
    # Spending is the parser's default. A positive signal for a different
    # direction (refund, transfer, repayment, etc.) outranks a recurring rule.
    explicit_direction = decision["event"] not in {"spending", "unknown_spending"} or "支出" in raw_text
    if habit and explicit_direction and (tx_type != habit.get("type", "expense") or event_flags):
        habit = None
    amount_from_habit = False
    if amount is None:
        can_fill = (
            habit
            and not MISSING_AMOUNT_RE.search(raw_text)
            and habit.get("amount") is not None
            and habit.get("source") == "manual"
            and habit.get("amount_locked", False)
        )
        if can_fill:
            amount = round(float(habit["amount"]), 2)
            amount_from_habit = True
        elif require_amount:
            raise SystemExit("Amount is required")
    if confidence is None:
        confidence = 1.0
        if category == "其他":
            confidence = 0.75
        if not merchant and category == "其他":
            confidence = 0.6
        if amount_from_habit:
            confidence = min(confidence, 0.9)
    proposal = {
        "type": tx_type,
        "amount": amount,
        "currency": default_currency(currency or (ledger or {}).get("currency")),
        "category": category,
        "occurred_at": _transaction_time(raw_text, date_token, date_text_removed),
        "source": source,
        "confidence": confidence,
        "tags": tags,
        "note": raw_text,
    }
    # Say why this event was read the way it was. Without this a user who meant
    # "a taxi fare my company will reimburse" gets silently booked as income.
    proposal["event"] = {
        "name": decision["event"],
        "confidence": decision["confidence"],
        "reasons": decision["reasons"],
    }
    if decision["reasons"]:
        last = decision["reasons"][-1]
        proposal["explained_by"] = f"{last['rule']}: {last['match']}"
    if merchant:
        proposal["merchant"] = merchant
    if method:
        proposal["method"] = method
    if account:
        proposal["account"] = account
        # Remember that the account came from the sentence, not from habit: a
        # stated account is a fact and must not be second-guessed later.
        proposal["account_from_text"] = True
    if event_flags.get("advance"):
        proposal["advance"] = "open"
    suffixes = CARD_SUFFIX_RE.findall(raw_text)
    if suffixes and habit:
        habit = {k: v for k, v in habit.items() if k not in ("account", "account_id", "method")}
    apply_habit_to_proposal(proposal, habit, amount_from_habit=amount_from_habit)
    if proposal["type"] != tx_type:
        proposal["event"] = {"name": proposal["type"], "confidence": proposal["confidence"],
                             "reasons": [{"rule": "confirmed_rule", "match": habit["phrase"]}]}
        proposal["explained_by"] = "confirmed_rule: " + habit["phrase"]
    if merchant_category and proposal["category"] == merchant_category:
        proposal["_merchant_category"] = True
    if suffixes:
        # A specific card must not debit a generic card or the default wallet.
        digits = re.search(r"\d{4}", suffixes[0])[0]
        candidates = [a for a in visible_accounts(ledger or {}) if a.get("type") in {"bank", "credit"}
                      and digits in re.findall(r"(?<!\d)\d{4}(?!\d)", a["name"])]
        for key in ("account", "account_id", "method", "account_from_text"):
            proposal.pop(key, None)
        if len(suffixes) == len(candidates) == 1 and proposal["type"] != "transfer":
            proposal["account_id"] = candidates[0]["id"]
            proposal["account_from_text"] = True
            return apply_account_fields(proposal, ledger, infer_route=False)
        proposal["_unresolved_card"] = True
        proposal["account_reason"] = "卡号尾数无法唯一确定付款账户"
        return proposal
    apply_usage_defaults(proposal, ledger)
    try:
        return apply_account_fields(proposal, ledger)
    except ValueError as exc:
        if not getattr(ledger, "preview_only", False) or str(exc) not in {
                "account_confirmation_required", "transfer_accounts_required"}:
            raise
        for key in ("account", "account_id", "to_account", "to_account_id"):
            proposal.pop(key, None)
        proposal["_unresolved_card"] = True
        proposal["account_reason"] = "账户无法唯一确定，请填写明确账户。"
        return proposal


def work_split_draft(text):
    """An amount-only explanation is one incomplete transfer, never three cash events."""
    if not re.search(r"走账|代管(?!费)|待转款", text):
        return None
    phrase = re.sub(r"\s+", "", text)
    amount = r"(\d+(?:\.\d+)?)(万?)元?"
    match = re.fullmatch(amount + r"(?:里面|其中)" + amount + r"(?:是)?(?:工作所得|收入)[，,、]?"
                         + amount + r"(?:是)?(?:走账|代管|待转款)[。.]?", phrase)
    if not match:
        if re.search(r"里面|其中|拆分|收入|工作所得", phrase) and len(re.findall(r"\d+", phrase)) > 1:
            raise ValueError("请用一笔转账填写账户、时间和拆分明细，或在已有原单上拆分。")
        return None
    values = match.groups()
    total, income, custody = (Decimal(x) * (10000 if unit else 1) for x, unit in zip(values[::2], values[1::2]))
    draft = {"type": "transfer", "amount": total, "splits": [
        {"id": "income", "kind": "income", "amount": income},
        {"id": "custody", "kind": "custody", "amount": custody},
    ]}
    work_funds.checked_splits(draft)
    work_funds.normalize(draft, {})
    return {**draft, "amount": float(total), "needs_account": True, "needs_confirmation": True}


def parse_text_transactions(text, ledger=None, currency="CNY", source="text", *, require_amount=True):
    raw_text = (text or "").strip()
    if not raw_text:
        raise SystemExit("Text is required")
    aliased = apply_aliases_to_text(ledger, raw_text)
    if work_split_draft(aliased):
        raise ValueError("请先确认原单或转账两端和时间，再使用拆分明细。")
    stacked = try_parse_stacked_rows(aliased)
    if stacked:
        items = stacked
        item_source = source if source != "text" else "import"
        confidence = 0.9
    else:
        items = split_text_items(aliased)
        item_source = source
        confidence = None
    return [
        parse_text_transaction(item, ledger=ledger, currency=currency, source=item_source,
                               confidence=confidence, require_amount=require_amount)
        for item in items
    ]


def normalized_text(value):
    return re.sub(r"\s+", "", str(value or "")).lower()


def likely_duplicate_candidates(transactions, tx):
    candidates = []
    if not isinstance(tx, dict):
        return candidates
    references = source_ids(tx)
    providers = {provider for provider, _ in references}
    tx_amount = round(safe_amount(tx.get("amount")), 2)
    tx_merchant = normalized_text(tx.get("merchant"))
    tx_note = normalized_text(tx.get("note"))
    for existing in transactions:
        if not isinstance(existing, dict):
            continue
        if references:
            other = source_ids(existing)
            if references & other:
                candidates.append(compact_candidate(existing))
                continue
            if any(provider in providers for provider, _ in other):
                continue
        if tx.get("type") and existing.get("type") and tx.get("type") != existing.get("type"):
            continue
        existing_amount = round(safe_amount(existing.get("amount")), 2)
        if existing_amount != tx_amount:
            continue
        if tx_day(existing) != tx_day(tx):
            continue
        existing_merchant = normalized_text(existing.get("merchant"))
        existing_note = normalized_text(existing.get("note"))
        same_merchant = tx_merchant and existing_merchant and tx_merchant == existing_merchant
        same_note = tx_note and existing_note and (tx_note == existing_note or tx_note in existing_note or existing_note in tx_note)
        same_attachment = tx.get("attachment") and tx.get("attachment") == existing.get("attachment")
        if same_merchant or same_note or same_attachment:
            candidates.append(compact_candidate(existing))
    return candidates


def merge_overrides(proposal, args):
    merged = dict(proposal)
    if args.type:
        if args.type != merged["type"]:
            if merged.get("_habit", {}).get("amount_from_habit") and args.amount is None:
                raise SystemExit("An explicit amount is required when changing direction")
            merged["category"] = {"income": "收入", "transfer": "转账"}.get(args.type, "其他")
            merged.pop("advance", None)
            merged.pop("to_account", None)
            merged.pop("to_account_id", None)
            merged.pop("_merchant_category", None)
            if args.type == "transfer" and merged.get("account_reason"):
                for key in ("account", "account_id", "method", "account_reason"):
                    merged.pop(key, None)
        merged["type"] = args.type
    if args.category:
        merged["category"] = args.category
    if args.merchant is not None:
        merged["merchant"] = args.merchant
    if args.note is not None:
        merged["note"] = args.note
    if args.account is not None or args.method:
        if args.account is not None:
            merged.pop("_unresolved_card", None)
        merged.pop("account_id", None)
        merged.pop("account_reason", None)
        merged["method"] = args.method
        merged["account"] = args.account
    if getattr(args, "related_transaction_id", None) is not None:
        merged["related_transaction_id"] = args.related_transaction_id
    if getattr(args, "relation", None) is not None:
        merged["relation"] = args.relation
    if getattr(args, "to_account", None):
        merged.pop("to_account_id", None)
        merged["to_account"] = args.to_account
    if args.tags:
        merged["tags"] = unique_tags(merged.get("tags"), args.tags)
    if args.date or args.occurred_at:
        merged["occurred_at"] = parse_when(args.date or args.occurred_at)
    if args.amount is not None:
        merged["amount"] = args.amount
    if "_habit" in merged:
        used = merged["_habit"]
        fields = [name for name in used["fields"]
                  if getattr(args, "account" if name == "account_id" else name, None) is None
                  and merged.get(name) == proposal.get(name)]
        if fields:
            merged["_habit"] = {**used, "fields": fields, "amount_from_habit": "amount" in fields}
        else:
            merged.pop("_habit")
    if args.source:
        merged["source"] = args.source
    if args.confidence is not None:
        merged["confidence"] = args.confidence
    if getattr(args, "exclude_from_totals", False) or getattr(args, "not_mine", False):
        merged["excluded_from_totals"] = True
    if getattr(args, "include_in_totals", False):
        merged.pop("excluded_from_totals", None)
    if getattr(args, "advance", None):
        merged["advance"] = args.advance
    elif getattr(args, "not_mine", False):
        # Fronting money for someone else is not a receivable in the ledger's
        # sense: it is simply not the user's spending, so it must not also be
        # listed as an open advance.
        merged.pop("advance", None)
    return merged
