"""Validate v2 source evidence, including the original synthetic test envelope. No current ledger or configuration discovery."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo

FORMAT = "lazy-ledger-v2-synthetic-1"
DIGEST = re.compile("[0-9a-f]{64}")
TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.(\d{1,6}))?)?(?:Z|[+-]\d\d:\d\d)?)?")
TYPES = ("income", "expense", "refund", "transfer")
PROVIDERS = {"wechat", "wechat_order", "alipay", "credit", "bank", "normalized", "csv", "derived"}
LEGACY_REFS = {"wechat_transaction_id": "wechat", "wechat_merchant_order_id": "wechat_order",
               "alipay_transaction_id": "alipay", "bank_statement_ref": "bank",
               "credit_statement_ref": "credit", "derived_ref": "derived"}
OBSERVED = {"user-confirmed-balance-observation", "user-confirmed-cash-balance"}


class Rejected(ValueError):
    """Only constant checks and ordinal positions may reach stdout."""
    def __init__(self, check, code="invalid_request", **details):
        super().__init__(code, {"check": check, **details})


def require(ok, check, code="invalid_request", **details):
    if not ok:
        raise Rejected(check, code, **details)


@contextmanager
def checked_input():
    """Convert malformed documents and v2 exceptions without disclosing their payloads."""
    try:
        yield
    except Rejected:
        raise
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError, AttributeError, RecursionError,
            OSError, SystemExit):
        raise Rejected("legacy_input") from None


def text(s):
    require(isinstance(s, str) and s.strip() and s == s.strip() and "\0" not in s, "text")
    return s


def flag(b):
    require(type(b) is bool, "boolean")
    return int(b)


def cents(value, *, signed=False):
    require(type(value) in (int, str, Decimal) and re.fullmatch(r"-?\d+(?:\.\d+)?", str(value)),
            "decimal", "invalid_amount")
    amount = Decimal(value)
    require(amount.copy_abs() < 10**17 and amount == amount.quantize(Decimal(".01"))
            and (signed or amount > 0), "cents", "invalid_amount")
    n = int(amount * 100)
    require(abs(n) < 2**63, "overflow", "invalid_amount")
    return n


def day(value):
    require(date.fromisoformat(value).isoformat() == value, "day")
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def timestamp(value, tz):
    match = TIMESTAMP.fullmatch(value)
    require(match, "time")
    if len(value) == 10:
        return day(value), None, -2
    # Python 3.9 fromisoformat accepts only 3 or 6 digits. Keep the source
    # precision below even when the parser requires trailing zeroes.
    if match[1]:
        value = value[:match.start(1)] + match[1].ljust(6, "0") + value[match.end(1):]
    when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=tz)
        require(when.utcoffset() == when.replace(fold=1).utcoffset(), "local_time")
    delta = when.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    us = (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
    precision = len(match[1] or "") if value[16:17] == ":" else -1
    return when.astimezone(tz).date().isoformat(), us, precision


def evidence_time(row, fact, tz):
    raw = row["occurred_at"]
    original = row.get("field_evidence", {}).get("occurred_at", {}).get("original")
    value = fact.get("time") or (original and original.replace("/", "-"))
    if value is None:
        ambiguous = raw[11:19] in ("00:00:00", "12:00:00") or (
            row["source"] == "import" and timestamp(raw, tz)[2] == 0)
        require(len(raw) == 10 or not ambiguous or row.get("date_only") is True, "time_evidence")
        value = raw[:10] if row.get("date_only") is True else raw
    result = timestamp(value, tz)
    saved = timestamp(raw, tz)
    require(result[0] == saved[0], "time_day")
    if result[1] is not None and saved[1] is not None:
        require(result[1] == saved[1] or saved[2] == 0 and result[2] > 0
                and result[1] // 1000000 == saved[1] // 1000000, "time_conflict")
    if original and fact.get("time"):
        require(timestamp(original.replace("/", "-"), tz) == result, "original_time")
    if "date_only" in row:
        require(flag(row["date_only"]) == int(result[1] is None), "time_precision")
    return result


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "duplicate_key")
    return dict(pairs)


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_float=Decimal,
                      parse_constant=lambda _: require(False, "nonfinite"))


def explicit(path, *, new=False):
    path = Path(path)
    require(path.is_absolute() and ".." not in path.parts and path.parent.is_dir()
            and path.parent.resolve() == path.parent and not path.is_symlink(), "path", "unsafe_path")
    if new:
        require(all(not os.path.lexists(str(path) + s) for s in ("", "-wal", "-shm", "-journal")),
                "destination", "unsafe_path")
    else:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "file", "unsafe_path")
    return path


def read_verified(path, sha256, check):
    try:
        path = explicit(path)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "file", "unsafe_path")
            raw = stream.read()
    except OSError:
        raise Rejected(check + "_unavailable") from None
    require(hashlib.sha256(raw).hexdigest() == sha256, check + "_digest", "control_mismatch")
    return raw


def read_package(path, sha256):
    pkg = decode(read_verified(path, sha256, "package"))
    require("ledger_id" not in pkg, "native_manifest_required")
    require(set(pkg) == {"format", "book_id", "tz", "ledger", "profile", "runtime", "history", "confirmed"}
            and pkg["format"] == FORMAT, "format")
    validate_book(pkg["ledger"], pkg["book_id"], pkg["history"])
    return pkg


def validate_book(book, book_id, history, *, native=False):
    require(text(book_id) != text(book["ledger_id"]) and type(book["schema_version"]) is int
            and book["schema_version"] == 2 and type(book["store_version"]) is int
            and book["store"] == "lazy-ledger-docs" and book["store_version"] == 1
            and type(book["revision"]) is int and book["revision"] >= 0
            and re.fullmatch("[A-Z]{3}", book["currency"]), "identity")
    for key in ("accounts", "transactions", "categories", "budgets", "habits", "bills", "review_queue"):
        require(isinstance(book[key], list), "collection")
    operations = book.get("operations", {}) if native else book["operations"]
    require(isinstance(book.get("imports", []), list) and isinstance(operations, dict)
            and all(isinstance(v, dict) and isinstance(v["result"], dict)
                    and DIGEST.fullmatch(v["request_hash"]) for v in operations.values()), "operations")
    changes = book.get("changes", []) if native else book["changes"]
    if isinstance(changes, dict):
        require(isinstance(history, dict) and changes["storage"] == "sha256-json-v1"
                and isinstance(changes["files"], list) and len(changes["files"]) == len(history)
                and set(changes["files"]) == set(history), "history_manifest")
        for key in changes["files"]:
            require(hashlib.sha256(history[key].encode()).hexdigest() == key
                    and isinstance(decode(history[key]), dict), "history_digest", "control_mismatch")
    else:
        require(isinstance(changes, list) and all(isinstance(v, dict) for v in changes)
                and history == {}, "history")


def refs(row, domains):
    def pair(provider, value, issuer=None):
        require(provider in PROVIDERS, "provider")
        if value is None or str(value).strip().lower() in {"", "-", "--", "/", "无", "n/a", "null", "none"}:
            return None
        require(isinstance(value, str), "reference", "invalid_reference")
        if provider in ("bank", "credit"):
            # Resolve against the original source ID, before merging a statement
            # line into a platform purchase. The payment account is not an issuer.
            confirmed = domains.get(row["id"], {}).get(provider)
            require(isinstance(confirmed, str) and confirmed.strip() == confirmed and confirmed
                    and re.fullmatch(r"[^/\s]+", confirmed) and issuer in (None, confirmed), "issuer", "invalid_reference")
            provider += "/" + text(confirmed)
        if provider in ("derived", "normalized", "csv"):
            return None  # weak locator remains in the archive, never a unique key
        return provider, text(value.strip())

    result = {pair(provider, row.get(field)) for field, provider in LEGACY_REFS.items()}
    for item in row.get("sources", []):
        provider = item["provider"]
        strong = pair(provider, item.get("transaction_id"), item.get("issuer"))
        result.add(strong)
        if provider in ("bank", "credit"):
            result.add(pair(provider, item.get("raw", {}).get(provider + "_statement_ref"), item.get("issuer")))
        if item.get("file_hash") or item.get("row") is not None:
            require(DIGEST.fullmatch(item["file_hash"]) and type(item["row"]) is int
                    and item["row"] > 0, "row_reference", "invalid_reference")
            result.add(("row/" + item["file_hash"], str(item["row"])))
        else:
            require(strong or provider == "derived", "missing_reference", "invalid_reference")
    return result - {None}


def controls(entries, owners, rows, historical=None, fees=None, archived=None):
    result = []
    index = defaultdict(set)
    for (ns, ref), owner in owners.items():
        index[ns.split("/")[0], ref].add(owner)
    for entry in entries:
        provider = entry["provider"]
        if provider in OBSERVED:
            continue
        require(provider in PROVIDERS and DIGEST.fullmatch(entry["file_hash"]), "import_source")
        states = Counter()
        totals = Counter()
        lines = {}
        for item in entry["reconciliation"]:
            kind = item["source_type"]
            amount = cents(item["amount"])
            state = item["state"]
            number = item["line"]
            require(kind in TYPES and state in ("existing", "new", "linked", "excluded")
                    and type(number) is int and number > 0 and number not in lines, "disposition")
            owner = owners.get(("row/" + entry["file_hash"], str(number)))
            deleted = (archived or {}).get((entry["file_hash"], number))
            if deleted:
                prior, evidence = deleted
                require(owner is None and prior["id"] not in rows and state != "excluded"
                        and item.get("source_id") == evidence.get("transaction_id")
                        and (not item.get("source_id") or provider in ("normalized", "csv", "derived")
                             or not index[provider, item["source_id"]])
                        and (state != "new" or item["day"] == prior["occurred_at"][:10]),
                        "historical_deletion", "control_mismatch")
                owner = prior["id"]
            elif item.get("source_id") and provider not in ("normalized", "csv", "derived"):
                candidates = index[provider, item["source_id"]]
                if owner is None and len(candidates) == 1:
                    owner, = candidates
                if state != "excluded":
                    require(owner in candidates, "source_owner", "control_mismatch")
            if state == "excluded":
                require(owner is None, "excluded_row", "control_mismatch")
            else:
                targets = [rows.get(owner), (historical or {}).get((entry["file_hash"], number))]
                fee = (fees or {}).get((entry["file_hash"], number), {})
                if deleted:
                    targets = [prior]
                require((deleted or owner in rows) and any(target and cents(target["amount"]) + fee.get("charge", 0) == amount
                        and target["type"] == item["type"]
                        and all(target.get(k) == item[k] for k in ("account_id", "to_account_id")
                                if item.get(k)) for target in targets), "destination", "control_mismatch")
            lines[number] = [state, owner, kind, amount]
            totals[kind] += amount
            states[state] += 1
        require(type(entry["count"]) is int and len(lines) == entry["count"]
                and sum(totals.values()) == cents(entry["source_total"], signed=True),
                "source_totals", "control_mismatch")
        require(all(int(ref) in lines for ns, ref in owners if ns == "row/" + entry["file_hash"]),
                "unreported_row", "control_mismatch")
        coverage = entry["coverage"]
        if lines:
            start = day((coverage.get("min") or coverage["start"])[:10])
            end = day((coverage.get("max") or coverage["end"])[:10])
            require(all(start <= day(i["day"]) <= end for i in entry["reconciliation"]), "coverage")
        result.append(dict(provider=provider, file_hash=entry["file_hash"], count=len(lines),
                           completeness=entry.get("completeness", "rows_only"), total_cents=sum(totals.values()),
                           coverage=coverage, states=dict(states), directions=dict(totals),
                           lines={str(n): v for n, v in lines.items()}))
    require(len({v["file_hash"] for v in result}) == len(result), "duplicate_import")
    return result


class Source:
    """Confirmed source facts shared by both readers. No new-side allocations or balances."""
    def __init__(self, pkg, sha256, old):
        metrics, basis, _, profile, runtime = old
        self.pkg = pkg
        self.book = b = pkg["ledger"]
        self.profile = profile.validate(pkg["profile"])
        self.tz = ZoneInfo(text(pkg["tz"]))
        fields = runtime.validate(pkg["runtime"], 2)["custom_fields"]
        require("x_member" not in fields or fields["x_member"]["type"] == "string", "member_field")
        self.facts = facts = pkg["confirmed"]
        self.members = facts["members"]
        require(isinstance(self.members, dict) and not {"untagged", "unassigned"} & self.members.keys()
                and all(text(k) and text(v) for k, v in self.members.items()), "members")
        for key, member in facts["member_ids"].items():
            require(text(key) and member in self.members and (key not in self.members or member == key),
                    "member_mapping")
        self.changes = {}
        self.accounts = {}
        self.names = defaultdict(list)
        for a in b["accounts"]:
            key = text(a["id"])
            require(key not in self.accounts and a.get("currency", b["currency"]) == b["currency"], "account")
            confirmed = facts["accounts"][key]
            role = confirmed["role"]
            require(a.get("role", "household") in ("work", "household")
                    and role in ("work", "household") and (key != "acc_icbc_work" or role == "work")
                    and confirmed["owner_id"] in (None, *self.members), "account_confirmation")
            if a.get("role", "household") != role:
                self.change("role", key, a.get("role", "household"), role)
            if a.get("owner_id"):
                require(self.member(a["owner_id"]) == confirmed["owner_id"], "owner")
            if a.get("archived"):
                self.change("archive", key, "hidden", "include_history")
            self.accounts[key] = a
            self.names[text(a["name"])].append(key)
        require(set(self.accounts) == set(facts["accounts"]), "account_set")
        self.sources = facts["work_sources"]
        for key, account in self.sources.items():
            require(text(key) and (account is None or self.role(account) == "work"), "work_source")
        self.parents = metrics.category_parent_map(b)
        require(len(metrics.category_entries(b)) == len(b["categories"]), "categories")
        for child in self.parents:
            seen = set()
            while child in self.parents:
                require(child not in seen, "category_cycle")
                seen.add(child)
                child = self.parents[child]

        self.rows = {}
        self.times = {}
        self.work = {}
        self.rules = {}
        self.alias = dict(b.get("identity_aliases", {}))
        merge = facts.get("merge", {})
        require(not self.alias.keys() & merge.keys(), "alias_conflict")
        self.alias.update(merge)
        for key in self.alias:
            target, seen = key, set()
            while target in self.alias:
                require(target not in seen, "alias_cycle")
                seen.add(target)
                target = self.alias[target]
            self.alias[key] = text(target)
        self.owners = {}
        for index, original in enumerate(b["transactions"], 1):
            r = self.source_row(original, index)
            key = text(r["id"])
            require(key not in self.rows and r["type"] in TYPES and r.get("currency", b["currency"]) == b["currency"]
                    and r["source"] in ("text", "image", "voice", "manual", "import"), "transaction", row=index)
            cents(r["amount"])
            flag(r.get("excluded_from_totals", False))
            flag(r.get("balance_effect", True))
            fact = self.fact(key)
            self.times[key] = evidence_time(r, fact, self.tz)
            if self.times[key][0] != r["occurred_at"][:10]:
                self.change("day", key, r["occurred_at"][:10], self.times[key][0])
            for field in ("account", "to_account"):
                account = self.account(r, field)
                if account:
                    r[field + "_id"] = account
            src, dest = r.get("account_id"), r.get("to_account_id")
            require((r["type"] == "transfer" and src and dest and src != dest)
                    or (r["type"] != "transfer" and dest is None), "route")
            for field in ("related_transaction_id", "writeoff_transaction_id"):
                if r.get(field):
                    r[field] = self.resolve(r[field])
            for field, target in (("custody_settlements", "incoming_id"), ("advance_settlements", "transaction_id")):
                if field in r:
                    require(isinstance(r[field], list) and r[field], "empty_links")
                    r[field] = [{**link, target: self.resolve(link[target])} for link in r[field]]
            if "splits" in r:
                require(isinstance(r["splits"], list) and r["splits"], "splits")
            self.rows[key] = r
            for token in refs(r, facts.get("issuer_domains", {})):
                owner = self.resolve(key)
                require(self.owners.setdefault(token, owner) == owner, "reference_conflict", "invalid_reference",
                        row=index)
        require(set(self.alias.values()) <= self.rows.keys() and set(self.alias) & self.rows.keys() == set(merge)
                and set(facts["rows"]) <= self.rows.keys(), "alias_target")
        for key in merge:
            card = self.rows.pop(key)
            platform = self.rows[self.resolve(key)]
            require(platform.get("payment_channel") in {"wechat", "alipay"}
                    and any(ns.startswith(("bank/", "credit/"))
                            for ns, _ in refs(card, facts.get("issuer_domains", {})))
                    and card.get("account_id") == platform.get("account_id") and card.get("account_id")
                    and card["type"] == platform["type"] != "transfer"
                    and cents(card["amount"]) == cents(platform["amount"])
                    and not any(card.get(f) for f in ("splits", "custody_settlements", "advance", "relation",
                                                      "related_transaction_id", "work_source"))
                    and not self.fact(key).get("work_source")
                    and card.get("balance_effect", True) and (not card.get("x_member")
                    or self.member(card["x_member"]) == self.member(platform.get("x_member")))
                    and abs((date.fromisoformat(self.times[key][0]) -
                             date.fromisoformat(self.times[platform["id"]][0])).days) <= 1, "merge")
            self.change("merge", key, key, platform["id"])
        self.losses = {}
        self.repaid = set()
        self._advances()
        for key, r in self.rows.items():
            fact = self.fact(key)
            work = fact.get("work_source")
            require(set(fact) <= {"work_source", "refund", "return", "neutral", "day_order", "time"}
                    and (work is None or work in self.sources), "work_source")
            if "return" in fact:
                require(flag(fact["return"]) and r["type"] == "expense" and r.get("custody_settlements"),
                        "return_evidence")
            if "neutral" in fact:
                require(flag(fact["neutral"]) and r.get("excluded_from_totals") and not r.get("splits"),
                        "neutral_evidence")
            self.work[key] = work
            if r.get("work_source"):
                require(r["work_source"] == work, "source_conflict")
            rule = basis.matching_rule(r, self.profile.get("reporting"))
            if rule:
                require(work and not fact.get("neutral"), "adjustment_source")
                self.rules[key] = rule
            if r.get("category") == "工作收入" and r["type"] == "income":
                require(work, "income_source")
            if r.get("splits") and r["type"] == "income":
                self.change("external", key, "direct", "split")
            if r["type"] == "refund" and fact.get("refund"):
                recovered = sum(cents(v["amount"]) for v in fact["refund"] if v["part"].startswith("pay/"))
                if recovered:
                    self.change("refund", key, 0, recovered)
        missing = set(self.changes) - set(facts.get("changes", []))
        require(not missing and set(self.changes) == set(facts.get("changes", [])),
                "confirmation", "control_mismatch",
                differences=[{"kind": k.split(":", 1)[0], "index": i}
                             for i, k in enumerate(self.changes, 1) if k in missing])
        ids = {k: self.losses.get(self.resolve(k), self.resolve(k)) for k in self.rows.keys() | self.alias.keys()}
        self.receipt = dict(source_ledger_id=b["ledger_id"], source_revision=b["revision"], package_sha256=sha256,
                            id_map=ids, corrections=self.changes,
                            imports=controls(pkg.get("statements", b.get("imports", [])), self.owners, self.rows,
                                             pkg.get("historical"), pkg.get("fees"), pkg.get("archived")))

    def source_row(self, original, index):
        return dict(original)

    def change(self, kind, key, before, after):
        self.changes[kind + ":" + key] = [before, after]

    def fact(self, key):
        return self.facts["rows"].get(key, {})

    def role(self, account):
        return self.facts["accounts"][account]["role"] if account is not None else None

    def member(self, raw, *, work=False):
        if raw is None or (work and raw == "未分配"):
            return None
        value = self.facts["member_ids"].get(text(raw), raw)
        require(value in self.members, "member", "invalid_reference")
        return value

    def account(self, row, field="account"):
        key = row.get(field + "_id")
        name = row.get(field)
        if key is None and name:
            require(len(self.names[name]) == 1, "account_name", "invalid_reference")
            key, = self.names[name]
        if key is not None:
            require(key in self.accounts and (not name or self.accounts[key]["name"] == name),
                    "account_id", "invalid_reference")
        return key

    def resolve(self, key):
        return self.alias.get(key, key)

    def _advances(self):
        def ordered(first, second):
            a, b = self.times[first], self.times[second]
            if a[0] != b[0]:
                return a[0] < b[0]
            if a[1] is not None and b[1] is not None:
                return a[1] <= b[1]
            x, y = self.fact(first).get("day_order"), self.fact(second).get("day_order")
            return x and y and x < y

        for key, row in self.rows.items():
            state = row.get("advance")
            require(state in (None, "settled", "written_off"), "open_advance")
            if not state:
                require(not any(row.get(f) for f in ("advance_settlements", "writeoff_transaction_id",
                                                     "written_off_amount")), "unexpected_advance")
                continue
            require(row["type"] == "expense" and not row.get("relation"), "advance")
            left = cents(row["amount"])
            for link in row.get("advance_settlements", []):
                child = link["transaction_id"]
                income = self.rows[child]
                require(child not in self.repaid and income["type"] == "income"
                        and income["relation"] in ("repayment", "reimbursement")
                        and income["related_transaction_id"] == key and cents(income["amount"]) == cents(link["amount"])
                        and ordered(key, child), "advance_link")
                left -= cents(link["amount"])
                self.repaid.add(child)
            loss = row.get("writeoff_transaction_id")
            if loss:
                item = self.rows[loss]
                require(state == "written_off" and item["relation"] == "writeoff" and item["type"] == "expense"
                        and item["related_transaction_id"] == key and item["balance_effect"] is False
                        and cents(item["amount"]) == cents(row["written_off_amount"]) == left
                        and ordered(key, loss) and not item.get("excluded_from_totals")
                        and all(ordered(link["transaction_id"], loss) for link in row.get("advance_settlements", []))
                        and loss not in self.owners.values(), "writeoff")
                self.losses[loss] = key
            elif state == "settled":
                require(not row.get("written_off_amount") and (not left or not row.get("advance_settlements")),
                        "settled")
            else:
                require(not row.get("advance_settlements") and cents(row.get("written_off_amount", row["amount"]))
                        == left, "legacy_loss")
        for key, row in self.rows.items():
            rel = row.get("relation")
            require((row.get("balance_effect") is False) == (key in self.losses)
                    and ((rel in ("repayment", "reimbursement")) == (key in self.repaid))
                    and ((rel == "writeoff") == (key in self.losses))
                    and (not row.get("related_transaction_id") or
                         row["related_transaction_id"] in self.rows and row["related_transaction_id"] != key)
                    and (not rel or row.get("related_transaction_id"))
                    and (rel is None or rel in ("refund", "repayment", "reimbursement", "writeoff"))
                    and (not row.get("related_transaction_id") or rel or row["type"] == "refund"), "relation")
            if rel == "refund":
                require(row["type"] == "refund", "refund_type")

    def settings(self):
        default = self.profile["defaults"].get("account_id")
        prefs = self.book.get("preferences", {}) if self.facts.get("preferences") is True else {}
        if prefs.get("default_account_id"):
            require(default in (None, prefs["default_account_id"]), "default_conflict")
            default = default or prefs["default_account_id"]
        require(default is None or not self.accounts[default].get("archived"), "default_account")
        return default, {"members": self.members, "categories": self.parents,
                         "display": self.profile.get("presentation", {})}

    def merchant_rules(self):
        categories, aliases = {}, {}
        preferences = self.book.get("preferences", {}) if self.facts.get("preferences") is True else {}
        for config in (self.profile, preferences):
            for field, target in (("merchant_categories", categories), ("merchant_aliases", aliases)):
                for key, value in config.get(field, {}).items():
                    require(target.setdefault(text(key), text(value)) == value, "rule_conflict")
        habits = {}
        for item in self.profile["habits"] + [h for h in self.book["habits"] if h.get("source") == "manual"]:
            key = text(item["phrase"])
            price = item.get("amount")
            locked = flag(item.get("amount_locked", False))
            enabled = flag(item.get("enabled", True))
            if price is not None and not locked:
                enabled = 0
            account = self.account(item)
            require(not enabled or not account or not self.accounts[account].get("archived"), "rule_account")
            rule = dict(account_id=account, fixed_cents=cents(price) if locked else None,
                        enabled=enabled, kind=item.get("type"), method=item.get("method"),
                        expires_on=day(item["expires_on"]) if item.get("expires_on") is not None else None,
                        merchant=item.get("merchant") or key, category=item.get("category"))
            require(rule["kind"] in (None, "income", "expense", "refund")
                    and habits.setdefault(key, rule) == rule, "habit_conflict")
        result = {}
        occupied = set()
        for key in sorted(categories.keys() | habits.keys() | set(aliases.values())):
            rule = habits.get(key, dict(merchant=key, enabled=1, account_id=None, fixed_cents=None,
                                        method=None, kind=None, expires_on=None, category=None))
            if key in categories:
                require(rule["category"] in (None, categories[key]), "category_conflict")
                rule["category"] = categories[key]
            rule["aliases"] = sorted(a for a, target in aliases.items() if target == key)
            for name in [key, *rule["aliases"]]:
                normalized = "".join(name.casefold().split())
                require(normalized not in occupied, "alias_conflict")
                occupied.add(normalized)
            result[key] = rule
        return result

    def observations(self):
        result = []
        for entry in self.book.get("imports", []):
            if entry["provider"] not in OBSERVED:
                continue
            recorded = timestamp(entry["recorded_at"], self.tz)[1]
            require(recorded is not None and entry["observations"], "recorded")
            for item in entry["observations"]:
                account = item["account_id"]
                require(account in self.accounts and item.get("scope_confirmed",
                        entry.get("user_confirmed_scopes")) is True, "observation_confirmation")
                values = {}
                for field in ("reported_balance", "confirmed_cash_balance"):
                    if field not in item:
                        continue
                    scope = item.get("cash_scope" if field == "confirmed_cash_balance" else "scope")
                    if field == "confirmed_cash_balance" and scope is None and "reported_balance" not in item:
                        scope = item.get("scope")
                    require(scope, "scope")
                    ids = [account] if scope == "account" else self.facts["scopes"][scope]
                    require(isinstance(ids, list) and account in ids and len(ids) == len(set(ids))
                            and set(ids) <= self.accounts.keys(), "scope_accounts")
                    key = canonical(["account" if len(ids) == 1 else "group", sorted(ids)])
                    amount = cents(item[field], signed=True)
                    require(values.setdefault(key, amount) == amount, "scope_conflict")
                require(values, "missing_balance")
                result.extend((recorded, key, day(entry["observed_on"]), n) for key, n in values.items())
        return [v[1:] for v in sorted(result, key=lambda v: v[0])]
