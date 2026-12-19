"""Statement evidence, canonical time and duplicate decisions. No storage access."""
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .domain.sources import reference_value
from .statement import cents, read_statement

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ISO = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2})"
    r"(?:[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]{1,6}))?)?"
    r"(Z|[+-][0-9]{2}:?[0-9]{2})?)?"
)
_PLATFORM = {"wechat", "alipay"}
_ORDERS = {"wechat_order", "alipay_order"}
_CARD = {"bank", "credit"}
_RELATIVE = {"今天": 0, "今早": 0, "今晚": 0, "昨天": 1, "昨晚": 1, "昨夜": 1,
             "昨早": 1, "前天": 2, "前晚": 2}


def _absolute(value, zone):
    if _ISO.fullmatch(value):
        return value
    today = datetime.now(zone).date()
    if value in _RELATIVE:
        return (today - timedelta(days=_RELATIVE[value])).isoformat()
    week = re.fullmatch(r"(上|这?个?)周([一二三四五六日天])", value)
    if week:
        target = "一二三四五六日".index(week[2].replace("天", "日"))
        delta = today.weekday() - target
        return (today - timedelta(days=delta + 7 if week[1] == "上" else delta % 7)).isoformat()
    month = re.fullmatch(r"([0-9]{1,2})(?:月|[/-])([0-9]{1,2})[日号]?", value)
    if month:
        parsed = date(today.year, int(month[1]), int(month[2]))
        if parsed > today + timedelta(days=1):
            parsed = parsed.replace(year=today.year - 1)
        return parsed.isoformat()
    if re.fullmatch(r"[0-9]{8}", value):
        return f"{value[:4]}-{value[4:6]}-{value[6:]}"
    raise ValueError


def _zone(name):
    if not isinstance(name, str) or not name or name.startswith(("/", ".")) or ".." in name:
        raise ValueError
    if name == "Z":
        return timezone.utc
    if re.fullmatch(r"[+-][0-9]{2}:?[0-9]{2}", name):
        hours, minutes = int(name[1:3]), int(name[-2:])
        if hours > 23 or minutes > 59:
            raise ValueError
        return timezone(timedelta(minutes=(hours * 60 + minutes) * (-1 if name[0] == "-" else 1)))
    return ZoneInfo(name)


def _utc(local, zone):
    # Round-tripping both folds detects spring gaps (zero instants) and autumn
    # ambiguity (two instants). An explicit offset always defines one instant.
    instants = {local.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc) for fold in (0, 1)}
    valid = [dt for dt in instants if dt.astimezone(zone).replace(tzinfo=None) == local]
    if len(valid) != 1:
        raise ValueError
    return valid[0]


def _time(item, tz, *, relative):
    try:
        book = _zone(tz)
        source = _zone(item["source_tz"]) if "source_tz" in item else book
        value = item["occurred_at"]
        parts = _ISO.fullmatch(_absolute(value, book) if relative else value)
        if not parts:
            raise ValueError
        day, hour, minute, second, fraction, offset = parts.groups()
        parsed = date.fromisoformat(day)
        if "date_only" in item and item["date_only"] is not (hour is None):
            raise ValueError
        if hour is None:
            return day, None, -2
        precision = -1 if second is None else len(fraction or "")
        local = datetime(parsed.year, parsed.month, parsed.day, int(hour), int(minute),
                         int(second or "0"), int((fraction or "").ljust(6, "0")))
        utc = _utc(local, _zone(offset) if offset else source)
        delta = utc - _EPOCH
        at_us = (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
        if precision == -1 and at_us % 60000000:
            raise ValueError
        return utc.astimezone(book).date().isoformat(), at_us, precision
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        raise ValueError("invalid_time", {}) from None


def _refs(refs):
    if not isinstance(refs, list):
        raise ValueError("invalid_reference", {})
    result = []
    seen = {}
    for item in refs:
        if not isinstance(item, dict) or item.keys() != {"namespace", "ref"}:
            raise ValueError("invalid_reference", {})
        namespace, value = item["namespace"], item["ref"]
        if not isinstance(namespace, str) or (value is not None and not isinstance(value, str)):
            raise ValueError("invalid_reference", {})
        value = reference_value(value)
        if not value:
            continue
        is_row = namespace.startswith("row/")
        if is_row:
            if not re.fullmatch(r"row/[a-f0-9]{64}", namespace) or not re.fullmatch(r"[1-9][0-9]*", value):
                raise ValueError("invalid_reference", {})
        elif (namespace not in {"wechat", "wechat_order", "alipay", "alipay_order", "derived"}
              and not re.fullmatch(r"(?:bank|credit)/[^/\s]+", namespace)):
            raise ValueError("invalid_reference", {})
        if not is_row and namespace != "derived" and namespace in seen and seen[namespace] != value:
            raise ValueError("source_conflict", {})
        seen[namespace] = value
        pair = {"namespace": namespace, "ref": value}
        if pair not in result:
            result.append(pair)
    # Merchant order numbers can recur at unrelated stores. Without the
    # platform transaction ID retain the order as a non-unique locator.
    for pair in result:
        namespace = pair["namespace"]
        if namespace in _ORDERS and namespace.removesuffix("_order") not in seen:
            pair["namespace"] = "derived"
    return result


def parse_statement(path, *, provider, options=None):
    """Return request items and independent source controls. Only read the supplied file.

    options.issuer names the scope of bank/card serials. account_id denotes
    the statement account, and accounts can resolve exact source labels.
    source_tz is for offset-free timestamps. Unspecified controls are null.
    """
    result = read_statement(path, provider, {} if options is None else options)
    for item in result["items"]:
        try:
            # Only check the syntax here. The book zone is injected at write time.
            _time(item, "UTC", relative=False)
            item["refs"] = _refs(item["refs"])
        except ValueError as error:
            raise ValueError(error.args[0], {"row": item["row"]}) from None
    return result


def _decisions(item):
    distinct = item.get("distinct_from", [])
    link = item.get("link_to")
    if (not isinstance(distinct, list)
            or any(not isinstance(key, str) or not key.strip() for key in distinct)
            or ("link_to" in item and (not isinstance(link, str) or not link.strip()))
            or link in distinct):
        raise ValueError("invalid_request", {})


def normalize(item, *, tz):
    """Keep statement evidence and per-row decisions alongside transaction columns."""
    if not isinstance(item, dict) or {"at_us", "precision", "day", "cents", "deleted"} & item.keys():
        raise ValueError("invalid_request", {})
    if item.get("kind") not in ("income", "expense", "refund", "transfer"):
        raise ValueError("invalid_request", {})
    for key in ("source", "channel", "account_id", "to_account_id", "merchant", "note"):
        if item.get(key) is not None and not isinstance(item[key], str):
            raise ValueError("invalid_request", {})
    _decisions(item)
    row = dict(item)
    row["cents"] = cents(row.pop("amount", None))
    row["day"], row["at_us"], row["precision"] = _time(item, tz, relative=True)
    row.pop("occurred_at")
    row.pop("date_only", None)
    row["refs"] = _refs(row.get("refs", []))
    if not isinstance(row.setdefault("allocations", []), list) or not all(
            isinstance(part, dict) for part in row["allocations"]):
        raise ValueError("invalid_allocation", {})
    return row


def _channel(row):
    channel = row.get("channel") or row.get("source")
    if channel in _PLATFORM or channel in _CARD:
        return channel
    for ref in row.get("refs", []):
        provider = ref["namespace"].split("/", 1)[0]
        if provider in _PLATFORM or provider in _CARD:
            return provider
    return channel


def _proxy(row):
    if _channel(row) not in _CARD:
        return None
    text = " ".join(row.get(key) or "" for key in ("merchant", "note"))
    if "支付宝" in text:
        return "alipay"
    if re.search(r"微信(?:支付|代扣|[\s\-－]|$)|财付通|代扣.*微信", text):
        return "wechat"
    return None


def identity_changed(before, after):
    """Compare transaction fields that affect candidate matching. Refs are checked separately."""
    fields = ("kind", "cents", "account_id", "to_account_id", "day", "at_us", "precision",
              "source", "channel", "work_source", "original_id")
    return any(before.get(k) != after.get(k) for k in fields) or _proxy(before) != _proxy(after)


def _end(row):
    precision = row["precision"]
    return row["at_us"] + (60000000 if precision == -1 else 10 ** (6 - precision))


def _compatible_time(left, right):
    if left["precision"] >= -1 and right["precision"] >= -1:
        return left["at_us"] < _end(right) and right["at_us"] < _end(left)
    if left["day"] == right["day"]:
        return True
    # Only a bank posting day can extend the search to a neighbouring day.
    for card, payment in ((left, right), (right, left)):
        if card["precision"] == -2 and _channel(card) in _CARD and _channel(payment) in _PLATFORM:
            return abs((date.fromisoformat(left["day"]) - date.fromisoformat(right["day"])).days) == 1
    return False


def _compatible_cash(left, right):
    if left["kind"] != right["kind"] or left["cents"] != right["cents"]:
        return False
    return all(not left.get(key) or not right.get(key) or left[key] == right[key]
               for key in ("account_id", "to_account_id", "currency"))


def _identities(row):
    # File rows prove replay only. Two different positions cannot disprove
    # duplication. A derived locator proves neither identity nor separation.
    return {(r["namespace"], r["ref"]) for r in row.get("refs", []) if r["namespace"] != "derived"}


def _authorities(identities):
    result = {}
    for ns, value in identities:
        if not ns.startswith("row/"):
            result.setdefault(ns, set()).add(value)
    return result


def _separate(row, other, authorities, existing, shared):
    for ns in authorities.keys() & existing.keys():
        if authorities[ns] & existing[ns]:
            continue
        # A single transfer can have a debit serial and a credit serial at
        # the same bank. Only a human can pair them. Never accept a third
        # serial or use this exception to replace evidence on a shared row.
        side = row.get("source_type")
        if (not shared and row["kind"] == other["kind"] == "transfer" and ns.startswith("bank/")
                and side in ("income", "expense") and len(existing[ns]) == 1):
            token = ns, next(iter(existing[ns]))
            previous = other.get("transfer_sides", {}).get(token, {other.get("source_type")})
            if side not in previous:
                continue
        return True
    return False


def link_patch(row, target):
    """Changed evidence for a successful match, never a new cash movement.

    refs, if present, is the complete union. The caller owns transaction IDs,
    application, revalidation and undo. Do not replace existing allocations.
    """
    patch = {}
    additions = [ref for ref in row.get("refs", []) if ref not in target.get("refs", [])]
    if additions:
        patch["refs"] = [*target.get("refs", []), *additions]
    for key in ("account_id", "to_account_id"):
        if row.get(key) and not target.get(key):
            patch[key] = row[key]
    platform = _channel(row)
    promote = platform in _PLATFORM and (
        _channel(target) not in _PLATFORM or (row.get("channel") == platform and not target.get("channel"))
    )
    if promote:
        patch["channel"] = platform
    if (row["precision"] > target["precision"] or
            (promote and row["precision"] == target["precision"] == -2 and row["day"] != target["day"])):
        patch.update({key: row[key] for key in ("day", "at_us", "precision")})
    return patch


def _result(status, reason=None, candidates=(), target=None):
    return {"status": status, "target_id": target, "candidate_ids": sorted(set(candidates)),
            "reason": reason}


def match(row, candidates):
    """Classify one canonical row against the caller's transaction snapshot.

    Supply every reference owner (regardless of amount or day), explicit target,
    same-kind/same-cents neighbours within one local day, and prior batch rows.
    Active delete before-images carry deleted=True. Only the caller may skip a
    row or exclude a deletion being undone.
    """
    _decisions(row)
    if row.get("source_cancelled"):
        raise ValueError("invalid_request", {})
    link = row.get("link_to")
    distinct = set(row.get("distinct_from", []))
    identities = _identities(row)
    authorities = _authorities(identities)
    hits = []
    weak = []
    for other in candidates:
        prior = _identities(other)
        # Merchant numbers can corroborate a platform ID but cannot establish
        # shared ownership across stores, including legacy standalone orders.
        shared = {token for token in identities & prior if token[0] not in _ORDERS}
        requested = link == other["id"]
        if not shared and not requested and not _compatible_cash(row, other):
            continue
        existing = _authorities(prior)
        separate = _separate(row, other, authorities, existing, shared)
        if shared or requested:
            # Even an explicit user decision may not split an occupied
            # reference or conflate independent authoritative numbers.
            compatible = (not separate and _compatible_cash(row, other) and _compatible_time(row, other)
                          and all(not row.get(k) or not other.get(k) or row[k] == other[k]
                                  for k in ("original_id", "work_source")))
            hits.append((other, compatible))
        elif not separate and other["id"] not in distinct and _compatible_time(row, other):
            weak.append(other["id"])

    if hits:
        ids = [other["id"] for other, _ in hits]
        if len(hits) != 1:
            return _result("conflict", "source_conflict", ids)
        target, compatible = hits[0]
        key = target["id"]
        if target.get("deleted"):
            return _result("conflict", "deleted_match", ids)
        if not compatible or key in distinct or (link and key != link):
            return _result("conflict", "source_conflict", ids)
        proxy = _proxy(row)
        if proxy and _channel(target) != proxy:
            reason = "source_conflict" if _channel(target) in _PLATFORM else "likely_duplicate"
            return _result("conflict", reason, ids)
        status = "link" if link_patch(row, target) else "existing"
        return _result(status, candidates=ids, target=key)
    if link:
        return _result("conflict", "tx_not_found", [link])
    if weak or _proxy(row):
        return _result("conflict", "likely_duplicate", weak)
    return _result("new")
