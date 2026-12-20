"""The single online write boundary. Build a plan with SELECTs, then commit it once."""

from copy import deepcopy
from datetime import date, datetime, timedelta
import json
import re
import sqlite3
import time
from zoneinfo import ZoneInfo

from . import db, funds, match
from .statement import cents, work_receipt_eligible
from .errors import conflict, require, sqlite_failure

ACTIONS = {"record", "edit", "delete", "import", "link", "split", "settle", "undo",
           "account", "budget", "rule", "settings", "reconcile"}
CONTROL_KEYS = ("count", "income_cents", "expense_cents", "refund_cents", "transfer_cents")
CONFIG = ("accounts", "meta", "budgets", "merchant_rules")
TX_FIELDS = {"kind", "amount", "occurred_at", "source_tz", "date_only", "account_id", "to_account_id",
             "day_order", "source", "channel", "work_source", "merchant", "category", "note",
             "original_id", "excluded_from_totals", "refs", "allocations", "member_id",
             "link_to", "distinct_from", "currency"}
SETTINGS = {"members", "categories", "display"}


def _text(v):
    return isinstance(v, str) and bool(v.strip()) and v == v.strip() and "\0" not in v


def _pass_through(item, kind, total, *, existing=False):
    """Expand a cash receipt/payment into reported and non-reporting cents."""
    require(kind in ("income", "expense") and not item.keys() &
            {"allocations", "excluded_from_totals", "work_source", "work_receipt", "original_id"},
            "invalid_allocation")
    amount = cents(item.pop("pass_through"), allow_zero=existing)
    require(amount <= total, "invalid_amount")
    member = item.pop("member_id", None)
    require(not member or amount < total, "invalid_allocation")
    parts = []
    if amount < total:
        parts.append(dict(part="1", kind=kind, cents=total - amount, member_id=member))
    if amount:
        parts.append(dict(part="neutral", kind="neutral", cents=amount))
    item.update(allocations=parts, excluded_from_totals=int(amount == total))


def _work_receipt(item, decision, accounts):
    """Keep statement evidence intact and split only the receiving household leg."""
    require(isinstance(decision, dict) and
            decision.keys() <= {"source", "account_id", "earned", "member_id", "remainder"})
    # Previous import requests explicitly used this form to open custody.
    remainder = decision.get("remainder", "custody")
    require(remainder in ("custody", "neutral"), "invalid_allocation")
    source = decision.get("source")
    require(_text(source))
    receiver = item.get("to_account_id") if item["kind"] == "transfer" else item.get("account_id")
    account = decision.get("account_id", receiver)
    require(_text(account) and (not receiver or receiver == account), "route_mismatch")
    household = accounts.get((account,))
    require(household and not household["archived"] and household["role"] == "household"
            and household["type"] not in ("credit", "credit_card"), "route_mismatch")
    total = cents(item.get("amount"))
    earned = cents(decision.get("earned"), allow_zero=True)
    require(earned <= total, "invalid_amount")
    original = item.pop("member_id", None)
    member = decision.get("member_id", original)
    require(not original or member == original, "invalid_allocation")
    require(earned or not decision.get("member_id"), "invalid_allocation")
    parts = []
    if earned:
        parts.append(dict(part="earned", kind="earned", cents=earned, member_id=member))
    if earned < total:
        parts.append(dict(part=remainder, kind=remainder, cents=total - earned))
    item.pop("to_account_id", None)
    item.update(kind="income", account_id=account, work_source=source, excluded_from_totals=1, allocations=parts)


def _receipt_parts(parts):
    # Part IDs may differ on a previously recorded receipt.
    return sorted((a["kind"], a["cents"], a.get("member_id") or "") for a in parts)


def _day(v):
    require(isinstance(v, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v), "invalid_time")
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise ValueError("invalid_time", {}) from None


def _delta(after, before):
    if isinstance(after, dict):
        return {k: _delta(after.get(k, {} if isinstance(before.get(k), dict) else 0),
                          before.get(k, {} if isinstance(after.get(k), dict) else 0))
                for k in sorted(before.keys() | after.keys())}
    return after - before


def _empty(op_id, rev):
    return dict(op_id=op_id, revision=rev, saved=False, replayed=False, rows=[], balance_delta={},
                allocation_delta={}, stats_delta={}, conflicts=[], dispositions=[], result_hash=None)


def _envelope(req, dry, allow_direct):
    mode = req.get("mode")
    require(type(dry) is bool and type(allow_direct) is bool and req.get("dry_run", dry) is dry, "invalid_mode")
    require(mode in ("preview", "confirm", "direct") and (mode == "preview") == dry
            and (mode == "direct") == allow_direct, "invalid_mode")
    action = req.get("action")
    require(action in ACTIONS and _text(req.get("book_id")) and _text(req.get("op_id")))
    require(type(req.get("expected_revision")) is int and 0 <= req["expected_revision"] < db.MAX_INT)
    if mode == "confirm":
        require(req.get("confirm") is True, "confirmation_required")
        require(_text(req.get("result_hash")), "result_hash_required")
    else:
        require("confirm" not in req and (not dry or "result_hash" not in req), "invalid_mode")
        if mode == "direct":
            require(action not in ("delete", "undo"), "confirmation_required")
            require("result_hash" not in req or _text(req["result_hash"]), "result_hash_required")
    allowed = {"book_id", "op_id", "expected_revision", "action", "mode", "confirm", "result_hash", "dry_run"}
    if action in ("delete", "undo"):
        target = "tx_id" if action == "delete" else "target_op_id"
        require(_text(req.get(target)))
        allowed.add(target)
    else:
        require(isinstance(req.get("items"), list) and req["items"] and
                all(isinstance(i, dict) for i in req["items"]))
        allowed.add("items")
        if action == "import":
            allowed.update(("controls", "file_hash"))
            require(_text(req.get("file_hash")) and re.fullmatch("[0-9a-f]{64}", req["file_hash"])
                    and isinstance(req.get("controls"), dict))
    require(req.keys() <= allowed)


def _replay(conn, operation):
    receipt = json.loads(operation["receipt"])
    undone = conn.execute("SELECT op_id FROM operations WHERE undo_of=?", (operation["op_id"],)).fetchone()
    ids = {r["id"] for r in receipt["rows"] if "id" in r and "kind" in r}
    ids.update(c["key"][0] for c in json.loads(operation["changes"]) if c["table"] == "transactions")
    deleted = [op["op_id"] for op, tx in _deletions(conn) if tx["id"] in ids]
    return dict(receipt, replayed=True, current_revision=db.revision(conn),
                undone_by=undone[0] if undone else None, deleted_by=deleted)


def _deletions(conn):
    for op in conn.execute("""SELECT op_id,receipt FROM operations d WHERE action='delete'
                             AND NOT EXISTS (SELECT 1 FROM operations u WHERE u.undo_of=d.op_id)
                             ORDER BY revision"""):
        yield op, json.loads(op["receipt"])["rows"][0]


def _deletion_index(entries, count):
    """Build the reserved keys once per plan. Old receipts may only have a count."""
    require(isinstance(entries, list) and (count is None or type(count) is int and count >= len(entries)),
            "invalid_reference")
    known, unscoped = {}, {}
    missing = (count or len(entries)) - len(entries)

    def reserve(namespace, ref, owner):
        require(known.setdefault((namespace, ref), owner) == owner, "invalid_reference")

    for entry in entries:
        require(isinstance(entry, dict) and _text(entry.get("deleted_id")) and _text(entry.get("provider")),
                "invalid_reference")
        digest, line = entry.get("file_hash"), entry.get("row")
        provider, ref, issuer = entry["provider"], entry.get("transaction_id"), entry.get("issuer")
        require((digest is None or _text(digest) and re.fullmatch("[a-f0-9]{64}", digest))
                and (line is None or type(line) is int and line > 0)
                and (ref is None or _text(ref))
                and (issuer is None or provider in ("bank", "credit") and _text(issuer)
                     and re.fullmatch(r"[^/\s]+", issuer)), "invalid_reference")
        positioned = digest and line
        if positioned:
            reserve("row/" + digest, str(line), entry["deleted_id"])
        if ref and provider in ("wechat", "alipay"):
            reserve(provider, ref, entry["deleted_id"])
        elif ref and provider in ("bank", "credit"):
            if issuer:
                reserve(provider + "/" + issuer, ref, entry["deleted_id"])
            else:
                unscoped.setdefault((provider, ref), set()).add((entry["deleted_id"], provider, ref))
        elif not positioned:
            missing += 1
    return known, unscoped, missing


def _check_initial_evidence(receipt, refs):
    coverage = receipt.get("coverage", {})
    require(isinstance(coverage, dict), "invalid_reference")
    known, _, _ = _deletion_index(receipt.get("historical_deletions", []), coverage.get("historical_deletions"))
    require(all((r["namespace"], r["ref"]) not in known for r in refs), "invalid_reference")


def _historical_deletions(conn):
    initial = conn.execute("""SELECT json_extract(receipt,'$.historical_deletions'),
                                     json_extract(receipt,'$.coverage.historical_deletions')
                              FROM operations WHERE revision=1 AND action='init'""").fetchone()
    if not initial:
        return {}, {}, 0
    return _deletion_index(json.loads(initial[0]) if initial[0] is not None else [], initial[1])


def _transfer_sides(conn):
    sides = {}
    for record, in conn.execute("""SELECT json_extract(receipt,'$.transfer_sides') FROM operations o
                                   WHERE action='import' AND NOT EXISTS
                                   (SELECT 1 FROM operations u WHERE u.undo_of=o.op_id)
                                   ORDER BY revision"""):
        if record:
            for ns, ref, side in json.loads(record):
                sides.setdefault((ns, ref), set()).add(side)
    return sides


def _successors(conn, revision):
    for op in conn.execute("""SELECT op_id,changes FROM operations o
                    WHERE revision>? AND action NOT IN ('undo','init')
                    AND NOT EXISTS (SELECT 1 FROM operations u WHERE u.undo_of=o.op_id)
                    ORDER BY revision DESC""", (revision,)):
        yield op["op_id"], json.loads(op["changes"])


def _scope(scope):
    if isinstance(scope, str):
        scope = json.loads(scope)
    require(isinstance(scope, list) and len(scope) == 2 and scope[0] in ("account", "group")
            and isinstance(scope[1], list) and scope[1] and all(map(_text, scope[1])), "invalid_reference")
    ids = sorted(set(scope[1]))
    require((scope[0] == "account") == (len(ids) == 1), "invalid_reference")
    return [scope[0], ids]


def _validate(snapshot):
    """Non-financial references and configuration. C owns the entire allocation matrix."""
    meta, = snapshot["meta"]
    db.validate_meta(meta)
    settings = meta["settings"]
    require(settings.keys() <= SETTINGS)
    members = settings.get("members", {})
    require(isinstance(members, dict) and all(map(_text, members)))
    require(isinstance(settings.get("categories", {}), dict) and isinstance(settings.get("display", {}), dict))
    funds.category_parents(settings)
    accounts = {a["id"]: a for a in snapshot["accounts"]}
    for a in accounts.values():
        require(all(_text(a[k]) for k in ("id", "name", "type")) and a["role"] in ("household", "work"))
        require(a["owner_id"] is None or a["owner_id"] in members, "invalid_reference")
        require(a["archived"] in (0, 1) and a["opening_confirmed"] in (0, 1))
    active = {i for i, a in accounts.items() if not a["archived"]}
    default = meta["default_account_id"]
    require(default is None or default in active, "dependency_exists")
    aliases = set()
    for rule in snapshot["merchant_rules"]:
        if rule["expires_on"] is not None:
            _day(rule["expires_on"])
        require(rule["enabled"] in (0, 1) and rule["kind"] in (None, "expense", "income", "refund"))
        require(rule["fixed_cents"] is None or rule["fixed_cents"] > 0, "invalid_amount")
        if rule["account_id"] is not None:
            require(rule["account_id"] in (active if rule["enabled"] else accounts), "dependency_exists")
        for alias in [rule["match_key"], *rule["aliases"]]:
            require(_text(alias) and alias.casefold() not in aliases, "invalid_reference")
            aliases.add(alias.casefold())
    for b in snapshot["budgets"]:
        if b["month"]:
            _day(b["month"] + "-01")
        require(b["cents"] > 0, "invalid_amount")
    for o in snapshot["balance_observations"]:
        _day(o["observed_on"])
        scope = _scope(o["scope_key"])
        require(scope == o["scope_key"] and set(scope[1]) <= accounts.keys(), "invalid_reference")
    tx_ids = {tx["id"] for tx in snapshot["transactions"]}
    parts = {(a["tx_id"], a["part"]) for a in snapshot["allocations"]}
    for tx in snapshot["transactions"]:
        require(_text(tx["id"]) and _text(tx["source"]))
        require(tx["day_order"] is None or tx["day_order"] > 0, "invalid_order", tx_id=tx["id"])
        require(tx["original_id"] is None or tx["original_id"] in tx_ids, "invalid_reference", tx_id=tx["id"])
        require(all(tx[k] is None or tx[k] in accounts for k in ("account_id", "to_account_id")),
                "invalid_reference", tx_id=tx["id"])
    for a in snapshot["allocations"]:
        require(_text(a["part"]) and (a["member_id"] is None or a["member_id"] in members),
                "invalid_reference", tx_id=a["tx_id"], part=a["part"])
        require(a["tx_id"] in tx_ids and ((a["parent_tx"], a["parent_part"]) in parts or
                (a["parent_tx"] is None and a["parent_part"] is None)), "invalid_reference",
                tx_id=a["tx_id"], part=a["part"])
    for r in snapshot["source_refs"]:
        require(_text(r["namespace"]) and _text(r["ref"]) and r["tx_id"] in tx_ids, "invalid_reference")
    funds.validate(snapshot)


def _where(table):
    return " AND ".join(k + "=?" for k in db.KEYS[table])


def _apply(conn, changes, allocations):
    # A valid swap of two settlement links cannot be applied one UPDATE at a
    # time under allocation_link. The planner has already checked the final
    # graph and ruled out dependent children. Free the moving links together
    # inside the write transaction, keeping field-level changes in the log.
    relink = {tuple(c["key"]) for c in changes if c["table"] == "allocations"
              and c["before"] and c["after"] and {"parent_tx", "parent_part"} & c["after"].keys()}
    if relink:
        conn.executemany("DELETE FROM allocations WHERE tx_id=? AND part=?", sorted(relink))
    for change in changes:
        table, key, before, after = (change[k] for k in ("table", "key", "before", "after"))
        if table == "allocations" and tuple(key) in relink:
            db._insert(conn, table, allocations[tuple(key)])
        elif before is None:
            db._insert(conn, table, after)
        elif after is None:
            conn.execute(f"DELETE FROM {table} WHERE {_where(table)}", key)
        else:
            fields = ",".join(k + "=?" for k in after)
            values = [db.encode(k, v) for k, v in after.items()]
            conn.execute(f"UPDATE {table} SET {fields} WHERE {_where(table)}", values + key)


def _diff(before, after):
    changes = []
    # Delete children before parents. Restore the default before removing an account.
    for table in db.BUSINESS:
        for key in sorted(before[table].keys() | after[table].keys()):
            old, new = before[table].get(key), after[table].get(key)
            if old == new:
                continue
            if old and new:
                fields = sorted(k for k in old if old[k] != new[k])
                old, new = ({k: row[k] for k in fields} for row in (old, new))
            changes.append(dict(table=table, key=list(key), before=old, after=new))
    def order(change):
        index = db.BUSINESS.index(change["table"])
        if change["after"] is not None:
            return index
        return len(db.BUSINESS) if change["table"] == "accounts" else -1 - index

    return sorted(changes, key=order)


def _snapshot(state):
    return {t: [rows[k] for k in sorted(rows)] for t, rows in state.items()}


class Plan:
    """Lazy before/after snapshots. No SQL mutations, including in a preview."""

    def __init__(self, conn, req, result):
        self.conn, self.req, self.result = conn, req, result
        self.action = req["action"]
        self.spec = db.columns(conn)
        self.before = {t: {} for t in db.BUSINESS}
        self.after = {t: {} for t in db.BUSINESS}
        self.loaded = set()
        self.deleted = None
        self.used_rules = []
        self.touched = set()
        self.input_rows = {}
        for t in CONFIG:
            self.load(t)
        self.meta = self.after["meta"][(1,)]
        self.today = datetime.now(ZoneInfo(self.meta["tz"])).date().isoformat()

    def load(self, table, predicate="1", params=()):
        for record in self.conn.execute(f"SELECT * FROM {table} WHERE {predicate}", params):
            row = db.decode(record)
            key = db.key(table, row)
            if key not in self.before[table]:
                self.before[table][key] = row
                self.after[table][key] = deepcopy(row)

    def fetch(self, identity):
        if identity and identity not in self.loaded:
            self.loaded.add(identity)
            self.load("transactions", "id=?", (identity,))
            self.load("allocations", "tx_id=?", (identity,))
            self.load("source_refs", "tx_id=?", (identity,))
        return self.after["transactions"].get((identity,))

    def closure(self):
        # Walk both sides, including siblings and subsequent refunds on every linked part.
        done = set()
        while self.loaded - done:
            for identity in sorted(self.loaded - done):
                done.add(identity)
                for t, field in (("transactions", "original_id"), ("allocations", "parent_tx")):
                    col = "id" if t == "transactions" else "tx_id"
                    for row in self.conn.execute(f"SELECT {col} FROM {t} WHERE {field}=?", (identity,)):
                        self.fetch(row[0])
                for state in (self.before, self.after):
                    tx = state["transactions"].get((identity,))
                    if tx:
                        self.fetch(tx["original_id"])
                    for a in self.parts(identity, state):
                        self.fetch(a["parent_tx"])

    def parts(self, identity, state=None):
        return [v for (tx, _), v in (state or self.after)["allocations"].items() if tx == identity]

    def full(self, tx):
        return dict(tx, allocations=sorted(self.parts(tx["id"]), key=lambda a: a["part"]),
                    refs=[dict(namespace=k[0], ref=k[1]) for k, v in sorted(self.after["source_refs"].items())
                          if v["tx_id"] == tx["id"]])

    def validate(self):
        # Archiving (also via undo) can strand open custody without touching a
        # transaction directly. Load only affected receipts and their chains.
        for key, account in self.after["accounts"].items():
            old = self.before["accounts"].get(key)
            if old and not old["archived"] and account["archived"]:
                for row in self.conn.execute("""SELECT DISTINCT t.id FROM transactions t
                        JOIN allocations a ON a.tx_id=t.id WHERE a.kind='custody'
                        AND (t.account_id=? OR t.to_account_id=?)""", (key[0], key[0])):
                    self.fetch(row[0])
        # Reparenting a category changes historical budget contributions, including
        # expenses recognized after the cash day. Undo must see the same population.
        previous = self.before["meta"][(1,)]["settings"]
        current = self.after["meta"][(1,)]["settings"]
        if previous.get("categories") != current.get("categories"):
            old_tree = funds.category_parents(previous)
            new_tree = funds.category_parents(current)
            changed = [key for key in old_tree.keys() | new_tree.keys()
                       if funds.category_path(key, old_tree) != funds.category_path(key, new_tree)]
            for row in self.conn.execute("SELECT id FROM transactions WHERE category IN (SELECT value FROM json_each(?))",
                                         (db.canonical(changed),)):
                self.fetch(row[0])
        self.closure()
        before, after = _snapshot(self.before), _snapshot(self.after)
        for table, rows in after.items():
            for row in rows:
                db.check_fields(self.spec[table], row)
        try:
            _validate(after)
        except ValueError as exc:
            details = conflict(exc)
            if self.action == "import" and details.get("tx_id") in self.input_rows:
                details["row"] = self.input_rows[details["tx_id"]]
                for d in self.result["dispositions"]:
                    if d["row"] == details["row"]:
                        d["status"] = "pending"
            raise ValueError(details.pop("code"), details) from None
        old, new = funds.effects(before), funds.effects(after)
        for key, name in (("balances", "balance"), ("allocations", "allocation"), ("stats", "stats")):
            self.result[name + "_delta"] = _delta(new[key], old[key])
        changes = _diff(self.before, self.after)
        if self.action == "undo":
            self.result["config_changes"] = [
                dict(c, before=self.before[c["table"]].get(tuple(c["key"])),
                     after=self.after[c["table"]].get(tuple(c["key"])))
                for c in changes if c["table"] in CONFIG or c["table"] == "balance_observations"
            ]
        business = {k: v for k, v in self.req.items() if k not in {"mode", "dry_run", "confirm", "result_hash"}}
        self.result["result_hash"] = db.digest([business, self.used_rules, before, changes, self.result])
        return changes

    def configure(self, item, index):
        item = dict(item)
        if self.action == "settings":
            require(item and item.keys() <= SETTINGS | {"default_account_id"})
            if "default_account_id" in item:
                self.meta["default_account_id"] = item.pop("default_account_id")
            if "members" in item:
                require(isinstance(item["members"], dict))
                removed = self.meta["settings"].get("members", {}).keys() - item["members"].keys()
                for member in removed:
                    require(not self.conn.execute("SELECT 1 FROM allocations WHERE member_id=? LIMIT 1",
                                                  (member,)).fetchone(), "dependency_exists")
            self.meta["settings"].update(item)
            return deepcopy(self.meta)
        if self.action == "reconcile":
            require(item.keys() == {"scope_key", "observed_on", "cents"})
            scope = _scope(item["scope_key"])
            row = dict(item, scope_key=scope, revision=self.req["expected_revision"] + 1, seq=index)
            self.after["balance_observations"][db.key("balance_observations", row)] = row
            return row

        delete = item.pop("delete", False)
        require(type(delete) is bool)
        if delete:
            require(self.req["mode"] != "direct" and item.pop("confirm", False) is True, "confirmation_required")
        if self.action == "account":
            table = "accounts"
            require(_text(item.get("id")))
            default = item.pop("default", None)
            require(default is None or type(default) is bool)
            if default or (default is False and self.meta["default_account_id"] == item["id"]):
                self.meta["default_account_id"] = item["id"] if default else None
            defaults = dict(role="household", opening_cents=0, opening_confirmed=0, archived=0,
                            owner_id=None, recon_group=None)
            for flag in ("opening_confirmed", "archived"):
                if type(item.get(flag)) is bool:
                    item[flag] = int(item[flag])
        elif self.action == "rule":
            table = "merchant_rules"
            require(delete or item.pop("confirm", False) is True, "confirmation_required")
            require(_text(item.get("match_key")))
            defaults = dict(merchant=None, category=None, aliases=[], account_id=None, fixed_cents=None,
                            method=None, kind=None, enabled=1, expires_on=None)
            if type(item.get("enabled")) is bool:
                item["enabled"] = int(item["enabled"])
        else:
            table = "budgets"
            defaults = {}
            item.setdefault("month", "")
            item.setdefault("category", "")
            if "amount" in item:
                require("cents" not in item)
                item["cents"] = cents(item.pop("amount"))
        db.check_fields(self.spec[table], item, partial=True)
        key = db.key(table, item)
        old = self.after[table].get(key)
        require((table, key) not in self.touched)
        self.touched.add((table, key))
        if table == "accounts" and old and (delete or item.get("role", old["role"]) != old["role"]):
            self.account_unused(key[0], delete)
        if delete:
            require(old and item.keys() == set(db.KEYS[table]), "invalid_reference")
            return self.after[table].pop(key)
        row = {**defaults, **(old or {}), **item}
        db.check_fields(self.spec[table], row)
        self.after[table][key] = row
        return row

    def account_unused(self, identity, removing):
        require(not self.conn.execute("SELECT 1 FROM transactions WHERE account_id=? OR to_account_id=? LIMIT 1",
                                      (identity, identity)).fetchone(), "dependency_exists")
        if removing:
            require(not self.conn.execute("""SELECT 1 FROM balance_observations o,
                        json_each(o.scope_key,'$[1]') i WHERE i.value=? LIMIT 1""", (identity,)).fetchone(),
                    "dependency_exists")

    def rule(self, item):
        name = item.get("merchant")
        if not name:
            return
        for rule in self.after["merchant_rules"].values():
            if not rule["enabled"] or (rule["expires_on"] and rule["expires_on"] < self.today):
                continue
            if name.casefold() not in {v.casefold() for v in [rule["match_key"], *rule["aliases"]]}:
                continue
            self.used_rules.append(rule)
            for key in ("category", "account_id", "kind"):
                if rule[key] is not None:
                    item.setdefault(key, rule[key])
            if rule["method"]:
                item.setdefault("channel", rule["method"])
            if rule["fixed_cents"]:
                item.setdefault("amount", _money(rule["fixed_cents"]))

    def candidates(self, row, exclude=None):
        day = _day(row["day"])
        start, end = max(1, day.toordinal() - 1), min(date.max.toordinal(), day.toordinal() + 1)
        args = (row["kind"], row["cents"], date.fromordinal(start).isoformat(), date.fromordinal(end).isoformat())
        ids = {r[0] for r in self.conn.execute(
            "SELECT id FROM transactions WHERE kind=? AND cents=? AND day BETWEEN ? AND ?", args)}
        ids.update(tx["id"] for tx in self.after["transactions"].values()
                   if tx["kind"] == row["kind"] and tx["cents"] == row["cents"]
                   and args[2] <= tx["day"] <= args[3])
        refs = {(r["namespace"], r["ref"]) for r in row["refs"]}
        for key in refs:
            ids.update(r[0] for r in self.conn.execute(
                "SELECT tx_id FROM source_refs WHERE namespace=? AND ref=?", key))
            if key in self.after["source_refs"]:
                ids.add(self.after["source_refs"][key]["tx_id"])
        if row.get("link_to"):
            ids.add(row["link_to"])
        ids.discard(exclude)
        # Group children once for the whole candidate set, even for equal-value batches.
        grouped = {i: dict(tx, refs=[], allocations=[]) for i in sorted(ids) if (tx := self.fetch(i))}
        if grouped:
            for (i, _), part in sorted(self.after["allocations"].items()):
                if i in grouped:
                    grouped[i]["allocations"].append(part)
            for (ns, ref), source in sorted(self.after["source_refs"].items()):
                if source["tx_id"] in grouped:
                    grouped[source["tx_id"]]["refs"].append(dict(namespace=ns, ref=ref))
        candidates = list(grouped.values())
        if row["kind"] == "transfer" and row.get("source_type") in ("income", "expense"):
            if not hasattr(self, "transfer_sides"):
                self.transfer_sides = _transfer_sides(self.conn)
            for candidate in candidates:
                candidate["transfer_sides"] = self.transfer_sides
        if self.deleted is None:
            self.deleted = {tx["id"]: (op["op_id"], tx) for op, tx in _deletions(self.conn)
                            if op["op_id"] != self.req.get("target_op_id")}
        for _, tx in self.deleted.values():
            if (tx["id"] == row.get("link_to")
                    or refs.intersection((r["namespace"], r["ref"]) for r in tx["refs"])
                    or ((tx["kind"], tx["cents"]) == args[:2] and args[2] <= tx["day"] <= args[3])):
                candidates.append(dict(tx, deleted=True))
        return candidates

    def match(self, row, exclude=None, restoring=False):
        if row["refs"] and self.action in ("import", "record", "link"):
            self.check_historical_deletions(row)
        candidates = self.candidates(row, exclude)
        if (self.action == "import" and row["kind"] == "transfer"
                and row.get("work_receipt_eligible") is True and work_receipt_eligible(row)):
            # A fresh parse loses the user's decision. Only the exact same file
            # and line can replay it. Normal reference, amount and route checks
            # still apply, and merge leaves the existing allocations untouched.
            source = dict(namespace="row/" + row["file_hash"], ref=str(row["row"]))
            if any(not tx.get("deleted") and tx["kind"] == "income" and tx["work_source"]
                   and tx["excluded_from_totals"] and source in tx["refs"] for tx in candidates):
                row["kind"] = "income"
                row["account_id"] = row.pop("to_account_id", None)
        result = match.match(row, candidates)
        status, target = result["status"], result.get("target_id")
        if status == "conflict" or (status != "new" and (exclude or restoring)):
            code = result.get("reason") or "likely_duplicate"
            ids = result["candidate_ids"]
            detail = dict(candidates=ids)
            if code == "deleted_match" and len(ids) == 1:
                detail.update(tx_id=ids[0], blocking_op_ids=[self.deleted[ids[0]][0]])
            raise ValueError(code, detail)
        require(status in ("new", "link", "existing"))
        if status != "new":
            require(target and self.fetch(target), "tx_not_found")
        if row.get("link_to"):
            require(target == row["link_to"] and status != "new", "source_conflict")
        # The legacy ref table is unique per namespace. If another transaction
        # owns this merchant-local number, preserve it in the receipt instead.
        if self.action in ("record", "import", "link"):
            for ref in row["refs"][:]:
                if ref["namespace"] in ("wechat_order", "alipay_order"):
                    owner = self.after["source_refs"].get(db.key("source_refs", ref))
                    if owner and owner["tx_id"] != target:
                        row["refs"].remove(ref)
                        self.result.setdefault("locators", []).append(dict(row=row.get("row"), refs=[ref["ref"]]))
        return status, target

    def references(self, identity, refs):
        for ref in refs:
            require(ref.keys() == {"namespace", "ref"} and all(map(_text, ref.values())), "invalid_reference")
            key = db.key("source_refs", ref)
            old = self.after["source_refs"].get(key)
            require(not old or old["tx_id"] == identity, "source_conflict")
            self.after["source_refs"][key] = dict(ref, tx_id=identity)

    def set_parts(self, tx, parts, member=None, *, existing=False):
        identity = tx["id"]
        if parts is None:
            kind = tx["kind"]
            if kind == "transfer":
                kind = "neutral"
            else:
                require(not tx["excluded_from_totals"], "invalid_allocation")
            parts = [dict(kind=kind, cents=tx["cents"], part="1", member_id=member)]
        else:
            require(isinstance(parts, list) and parts and member is None, "invalid_allocation")
        recognized = {}
        if existing:
            for a in self.parts(identity):
                if a["kind"] == "expense":
                    recognized[a["part"]] = a["recognized_on"]
                del self.after["allocations"][(identity, a["part"])]
        for part in parts:
            require(isinstance(part, dict) and "tx_id" not in part, "invalid_allocation")
            # Older clients omit recognition when changing a member. Only the
            # same expense part inherits its date. An explicit null clears it.
            day = recognized.get(part["part"]) if part.get("kind") == "expense" else None
            a = dict(member_id=None, parent_tx=None, parent_part=None, recognized_on=day)
            a.update(part, tx_id=identity)
            db.check_fields(self.spec["allocations"], a)
            key = db.key("allocations", a)
            require(key not in self.after["allocations"], "invalid_allocation")
            if a["parent_tx"] is not None:
                self.fetch(a["parent_tx"])
                parent = a["parent_tx"], a["parent_part"]
                require(parent in self.before["allocations"] and a["parent_tx"] not in self.touched,
                        "pay_not_found" if a["kind"] == "pay_refund" else "invalid_reference",
                        tx_id=identity, part=a["part"])
            self.after["allocations"][key] = a

    def linked(self, tx, *, incoming_only=False):
        identity = tx["id"]
        self.closure()
        for child in self.after["transactions"].values():
            if child["original_id"] == identity or (not incoming_only and child["id"] == identity
                                                   and child["original_id"]):
                self.block("refund_exists", child["id"])
        for a in self.after["allocations"].values():
            if a["parent_tx"] == identity or (not incoming_only and a["tx_id"] == identity and a["parent_tx"]):
                code = "settlement_exists" if a["kind"] in ("pay", "return") else "refund_exists"
                self.block(code, a["tx_id"], a["part"])

    def block(self, code, identity, part=None):
        blocking = []
        for op, changes in _successors(self.conn, 0):
            if op == self.req.get("target_op_id"):
                continue
            for c in changes:
                image = c["after"] or c["before"]
                if code == "undo_conflict":
                    relevant = image.get("tx_id") == identity or (c["table"] == "transactions" and c["key"] == [identity])
                elif part is not None:
                    relevant = c["table"] == "allocations" and c["key"] == [identity, part]
                else:
                    relevant = c["table"] == "transactions" and c["key"] == [identity] and "original_id" in image
                if relevant:
                    blocking.append(op)
                    break
        raise ValueError(code, dict(tx_id=identity, part=part, blocking_op_ids=blocking))

    def delete(self):
        identity = self.req["tx_id"]
        tx = self.fetch(identity)
        require(tx, "tx_not_found", tx_id=identity)
        self.linked(tx)
        row = self.full(tx)
        self.result["rows"].append(row)
        for ref in row["refs"]:
            del self.after["source_refs"][db.key("source_refs", ref)]
        for a in row["allocations"]:
            del self.after["allocations"][db.key("allocations", a)]
        del self.after["transactions"][(identity,)]

    def normalize(self, item):
        require(item.pop("currency", self.meta["currency"]) == self.meta["currency"], "invalid_amount")
        if "distinct_from" in item:
            ids = item["distinct_from"]
            require(isinstance(ids, list) and ids and all(map(_text, ids)) and "link_to" not in item)
        if "link_to" in item:
            require(_text(item["link_to"]))
        require(isinstance(item.get("refs", []), list), "invalid_reference")
        for ref in item.get("refs", []):
            require(isinstance(ref, dict) and ref.keys() == {"namespace", "ref"}, "invalid_reference")
            if isinstance(ref["namespace"], str) and ref["namespace"].startswith("row/"):
                require(self.action == "import" and ref["namespace"] == "row/" + self.req["file_hash"]
                        and ref["ref"] == str(item["row"]), "invalid_reference")
        row = match.normalize(item, tz=self.meta["tz"])
        # Derived values are evidence for locating a source row, never unique keys.
        locators = [r["ref"] for r in row["refs"] if r["namespace"] == "derived"]
        if locators:
            self.result.setdefault("locators", []).append(dict(row=item.get("row"), refs=locators))
            row["refs"] = [r for r in row["refs"] if r["namespace"] != "derived"]
        return row

    def check_historical_deletions(self, row):
        if not hasattr(self, "historical"):
            self.historical = _historical_deletions(self.conn)
            self.uncertain_deletions = set()
        known, unscoped, missing = self.historical
        uncertain = set()
        for r in row["refs"]:
            ns, ref = r["namespace"], r["ref"]
            deleted = known.get((ns, ref))
            if deleted:
                raise ValueError("deleted_match", dict(tx_id=deleted, blocking_op_ids=["init"]))
            uncertain.update(unscoped.get((ns.split("/", 1)[0], ref), ()))
        self.uncertain_deletions.update(uncertain)
        if self.action != "import":
            missing = 0
        elif uncertain:
            self.result.setdefault("historical_deletion_rows", []).append(row["row"])
        if missing or self.uncertain_deletions:
            self.result["historical_deletions_unverified"] = missing + len(self.uncertain_deletions)
            require(self.req["mode"] != "direct", "confirmation_required")

    def record(self, item, index):
        importing = self.action == "import"
        work_receipt = "work_receipt" in item
        passthrough = "pass_through" in item
        if passthrough:
            require(not work_receipt, "invalid_allocation")
        if importing:
            require(item.keys() <= TX_FIELDS | {"row", "file_hash", "skip", "source_cancelled",
                                               "source_type", "provider", "work_receipt_eligible", "work_receipt",
                                               "pass_through"})
            require(item.get("file_hash", self.req["file_hash"]) == self.req["file_hash"], "control_mismatch")
            item["file_hash"] = self.req["file_hash"]
            if work_receipt:
                require(item.get("work_receipt_eligible") is True and work_receipt_eligible(item), "route_mismatch")
                _work_receipt(item, item.pop("work_receipt"), self.after["accounts"])
            cancelled = item.get("source_cancelled", False)
            require(type(cancelled) is bool)
            if cancelled:
                return "cancelled", None
            skip = item.pop("skip", False)
            require(type(skip) is bool)
        else:
            require(item.keys() <= TX_FIELDS | {"pass_through"})
            self.rule(item)
            # Only explicitly manual input opts into household routing. A
            # missing source on legacy requests carries no routing evidence.
            if ("account_id" not in item and item.get("source") == "manual"
                    and item.get("kind") in ("expense", "income") and not item.get("work_source")
                    and not item.get("link_to") and not item.get("excluded_from_totals")):
                default = self.after["accounts"].get((self.meta["default_account_id"],))
                if default and default["role"] == "household" and not default["archived"]:
                    item["account_id"] = default["id"]
            skip = False
        item.setdefault("source", "import" if importing else "manual")
        if passthrough:
            _pass_through(item, item.get("kind"), cents(item.get("amount")))
        row = self.normalize(item)
        if importing:
            source_kind = item.get("source_type", row.get("source_type", row["kind"]))
            require(source_kind in ("income", "expense", "refund", "transfer"), "control_mismatch")
            self.totals[source_kind + "_cents"] += row["cents"]
            source = dict(namespace="row/" + self.req["file_hash"], ref=str(item["row"]))
            if source not in row["refs"]:
                row["refs"].append(source)
            if skip:
                return "skipped", None
        status, target = self.match(row)
        if importing and row["kind"] == "transfer" and source_kind in ("income", "expense"):
            for r in row["refs"]:
                ns, ref = r["namespace"], r["ref"]
                if ns.startswith("bank/") and source_kind not in self.transfer_sides.get((ns, ref), ()):
                    self.transfer_sides.setdefault((ns, ref), set()).add(source_kind)
                    self.result.setdefault("transfer_sides", []).append([ns, ref, source_kind])
        if status != "new":
            if work_receipt or passthrough:
                # Linking adds evidence only. Never silently discard a different split.
                previous = self.fetch(target)
                require(previous["work_source"] == row.get("work_source")
                        and previous["excluded_from_totals"] == row["excluded_from_totals"]
                        and _receipt_parts(self.parts(target)) == _receipt_parts(row["allocations"]),
                        "source_conflict", candidates=[target])
            return self.merge(target, row, status)
        identity = "tx_" + db.digest([self.req["op_id"], index])[:32]
        require(not self.fetch(identity), "source_conflict")
        tx = dict.fromkeys(self.spec["transactions"])
        tx.update({k: row[k] for k in tx if k in row})
        tx["id"] = identity
        tx["source"] = row.get("source") or item["source"]
        tx["excluded_from_totals"] = _flag(item.get("excluded_from_totals", tx["kind"] == "transfer"))
        if tx["original_id"]:
            require(self.fetch(tx["original_id"]) and (tx["original_id"],) in self.before["transactions"],
                    "invalid_reference")
        self.active_accounts(tx)
        self.after["transactions"][(identity,)] = tx
        self.set_parts(tx, item.get("allocations"), item.get("member_id"))
        self.references(identity, row["refs"])
        return "new", self.full(tx)

    def active_accounts(self, tx):
        for k in ("account_id", "to_account_id"):
            if tx[k] is not None:
                a = self.after["accounts"].get((tx[k],))
                require(a and not a["archived"], "invalid_reference", tx_id=tx["id"])

    def merge(self, identity, row, status):
        tx = self.fetch(identity)
        before = self.full(dict(tx))
        if status == "link":
            patch = dict(match.link_patch(row, deepcopy(before)))
            refs = patch.pop("refs", [])
            require(patch.keys() <= {"source", "channel", "day", "at_us", "precision",
                                     "merchant", "account_id", "to_account_id"}, "source_conflict")
            tx.update(patch)
            self.references(identity, refs)
        self.active_accounts(tx)
        after = self.full(tx)
        return ("link" if before != after else "existing"), after

    def change(self, item):
        identity = item.pop("tx_id")
        require(_text(identity) and identity not in self.touched)
        self.touched.add(identity)
        tx = self.fetch(identity)
        if not tx and self.action == "link":
            for op, deleted in _deletions(self.conn):
                require(deleted["id"] != identity, "deleted_match", tx_id=identity, blocking_op_ids=[op["op_id"]])
        require(tx, "tx_not_found", tx_id=identity)
        self.active_accounts(tx)
        if self.action in ("split", "settle"):
            self.linked(tx, incoming_only=True)
            parts = self.parts(identity)
            if self.action == "split" and "pass_through" in item:
                # A shortcut must never silently discard a prior allocation or link.
                require(item.keys() == {"pass_through"} and not tx["original_id"] and not tx["work_source"]
                        and len(parts) == len({a["kind"] for a in parts})
                        and all(a["kind"] in (tx["kind"], "neutral") and not a["member_id"]
                                and not a["recognized_on"] and not a["parent_tx"] for a in parts),
                        "invalid_allocation")
                _pass_through(item, tx["kind"], tx["cents"], existing=True)
            require(item.keys() <= {"allocations", "excluded_from_totals", "work_source", "original_id",
                                    "previous_allocations", "evidence", "day_order"})
            if tx["original_id"] or any(a["parent_tx"] for a in parts):
                require(self.action == "settle" and self.req["mode"] != "direct", "confirmation_required")
                previous = item.get("previous_allocations")
                require(_text(item.get("evidence")) and isinstance(previous, list)
                        and all(isinstance(a, dict) for a in previous), "confirmation_required")
                # The form sends the complete before-image without the redundant
                # transaction ID. If supplied explicitly it must match as well.
                supplied = [{"tx_id": identity, **a} for a in previous]
                require(db.canonical(supplied) == db.canonical(sorted(parts, key=lambda a: a["part"])),
                        "confirmation_required")
                require(all(a.get("kind") != "neutral" for a in item["allocations"]), "invalid_allocation")
                self.result.setdefault("corrections", []).append(dict(tx_id=identity, evidence=item["evidence"]))
            if self.action == "settle":
                require(any(a.get("parent_tx") for a in item["allocations"]), "invalid_allocation")
            for k in ("work_source", "original_id", "day_order"):
                if k in item:
                    tx[k] = item[k]
            if "excluded_from_totals" in item:
                tx["excluded_from_totals"] = _flag(item["excluded_from_totals"])
            self.set_parts(tx, item["allocations"], existing=True)
            return self.action, self.full(tx)

        if self.action == "link":
            require(item.keys() <= {"refs", "occurred_at", "source_tz", "date_only", "account_id", "to_account_id",
                                    "source", "channel", "merchant", "amount", "kind", "currency"})
            require(item.get("refs") or item.get("occurred_at") or item.get("account_id"))
            row = self.normalize(_as_item(tx, self.meta["tz"], item) | {"link_to": identity})
            status, _ = self.match(row)
            return self.merge(identity, row, status)

        require(item and item.keys() <= TX_FIELDS - {"allocations", "original_id", "link_to", "refs"})
        require(not item.keys() & {"date_only", "source_tz"} or "occurred_at" in item, "invalid_time")
        if item.keys() - {"merchant", "category", "note", "channel", "distinct_from"}:
            self.linked(tx)
        row = self.normalize(_as_item(tx, self.meta["tz"], item))
        row["refs"] = self.full(tx)["refs"]
        self.match(row, exclude=identity)
        for k in tx.keys() & item.keys():
            tx[k] = row.get(k, item[k])
        if "excluded_from_totals" in item:
            tx["excluded_from_totals"] = _flag(item["excluded_from_totals"])
        if "occurred_at" in item:
            for k in ("day", "at_us", "precision"):
                tx[k] = row[k]
        if "amount" in item or "member_id" in item or "kind" in item:
            parts = self.parts(identity)
            require(len(parts) == 1, "invalid_allocation")
            part, = parts
            if part["kind"] == "neutral":
                require(self.before["transactions"][(identity,)]["kind"] == tx["kind"]
                        and tx["kind"] in ("income", "expense", "transfer")
                        and not tx["work_source"] and "member_id" not in item, "invalid_allocation")
            else:
                require(tx["kind"] != "transfer" and part["kind"] in ("income", "expense", "refund"),
                        "invalid_allocation")
                part["kind"] = tx["kind"]
            tx["cents"] = part["cents"] = row["cents"]
            if "member_id" in item:
                part["member_id"] = item["member_id"]
        self.active_accounts(tx)
        return "edit", self.full(tx)

    def items(self):
        importing = self.action == "import"
        self.totals = dict.fromkeys(CONTROL_KEYS, 0)
        numbers = set()
        for i, original in enumerate(self.req["items"]):
            item = deepcopy(original)
            n = item.get("row") if importing else i + 1
            try:
                if importing:
                    require(type(n) is int and n > 0 and n not in numbers, "control_mismatch")
                    numbers.add(n)
                if self.action in ("record", "import"):
                    status, row = self.record(item, i)
                elif self.action in ("edit", "split", "settle", "link"):
                    status, row = self.change(item)
                else:
                    row = self.configure(item, i)
                    status = self.action
                if row:
                    self.result["rows"].append(deepcopy(row))
                disposition = dict(row=n, status=status)
                if row and row.get("id"):
                    disposition["id"] = row["id"]
                    self.input_rows[row["id"]] = n
            except (ValueError, KeyError, AttributeError, IndexError, TypeError, OverflowError) as exc:
                self.result["conflicts"].append(conflict(exc, row=n))
                disposition = dict(row=n, status="pending")
                if not importing:
                    return
            self.result["dispositions"].append(disposition)
        if importing:
            controls = self.req["controls"]
            self.totals["count"] = len(numbers)
            unchecked = [k for k in CONTROL_KEYS if controls.get(k) is None]
            self.result.update(unchecked=unchecked, controls=self.totals, file_hash=self.req["file_hash"])
            if not self.result["conflicts"]:
                require(controls.keys() <= self.totals.keys() and
                        all(k in unchecked or (type(v) is int and self.totals[k] == v)
                            for k, v in controls.items()), "control_mismatch")

    def undo(self):
        target = self.req["target_op_id"]
        op = self.conn.execute("""SELECT * FROM operations WHERE op_id=? AND action NOT IN ('init','undo')
                               AND NOT EXISTS (SELECT 1 FROM operations WHERE undo_of=?)""",
                               (target, target)).fetchone()
        require(op, "undo_conflict")
        changes = json.loads(op["changes"])
        restoring = op["action"] == "delete"
        affected, refs_changed = set(), set()
        for c in changes:
            table, key = c["table"], tuple(c["key"])
            if table in ("transactions", "allocations", "source_refs"):
                identity = (c["after"] or c["before"])["tx_id"] if table == "source_refs" else key[0]
                self.fetch(identity)
                affected.add(identity)
                if table == "source_refs":
                    self.load(table, _where(table), key)
                    refs_changed.add(identity)
            elif table == "balance_observations":
                self.load(table, _where(table), key)
        self.closure()
        if not restoring and affected:
            for deleted, row in _deletions(self.conn):
                require(row["id"] not in affected, "undo_conflict", tx_id=row["id"],
                        blocking_op_ids=[deleted["op_id"]])
        if op["action"] == "split":
            # A split concerns the whole receipt even if only earned attribution
            # changed and the linked custody part is absent from the field diff.
            for identity in sorted(affected):
                tx = self.fetch(identity)
                if tx:
                    self.linked(tx, incoming_only=True)
        self.undo_dependencies(changes, op["revision"])
        for c in reversed(changes):
            table, key, old, new = c["table"], tuple(c["key"]), c["before"], c["after"]
            current = self.after[table].get(key)
            if new is None:
                require(not current, "undo_conflict")
                self.after[table][key] = old
            else:
                require(current and all(current[k] == v for k, v in new.items()), "undo_conflict")
                if old is None:
                    if table == "accounts":
                        self.account_unused(key[0], True)
                    del self.after[table][key]
                else:
                    if table == "accounts" and "role" in old:
                        self.account_unused(key[0], False)
                    if table == "meta" and "settings" in old:
                        removed = current["settings"].get("members", {}).keys() - old["settings"].get("members", {}).keys()
                        for member in removed:
                            require(not self.conn.execute("SELECT 1 FROM allocations WHERE member_id=? LIMIT 1",
                                                          (member,)).fetchone(), "dependency_exists")
                    current.update(old)
        for identity in sorted(affected):
            tx = self.fetch(identity)
            if tx:
                row = self.full(tx)
                # Match the complete post-undo image, including all remaining
                # evidence, only when undo can change an identity decision.
                if (restoring or identity in refs_changed or match.identity_changed(
                        dict(self.before["transactions"][(identity,)], refs=row["refs"]), row)):
                    self.active_accounts(tx)
                    self.match(row, exclude=identity, restoring=True)
                self.result["rows"].append(row)
            else:
                if self.parts(identity) or any(v["tx_id"] == identity for v in self.after["source_refs"].values()):
                    self.block("undo_conflict", identity)
                self.result["rows"].append(dict(id=identity, removed=True))
        self.result["target_op_id"] = target

    def undo_dependencies(self, changes, revision):
        if not changes:
            return
        # A refund can be followed by a sibling payment, with no FK between the two.
        parents = set()
        for c in changes:
            if c["table"] == "transactions" and c["before"] is None:
                tx = self.fetch(c["key"][0])
                if tx:
                    self.linked(tx, incoming_only=True)
            if c["table"] != "allocations":
                continue
            tx, part = c["key"]
            for child in self.after["allocations"].values():
                if (child["parent_tx"], child["parent_part"]) == (tx, part):
                    code = "settlement_exists" if child["kind"] in ("pay", "return") else "refund_exists"
                    self.block(code, child["tx_id"], child["part"])
            a = self.after["allocations"].get((tx, part))
            while a and a["parent_tx"]:
                parent = a["parent_tx"], a["parent_part"]
                if parent in parents:
                    break
                parents.add(parent)
                a = self.after["allocations"].get(parent)
        # A later writer may have changed a value and then changed it back.
        # Compare live operation fields, not just the current row image.
        fields = {(c["table"], tuple(c["key"])): (c["after"] or c["before"]).keys() for c in changes}
        blocking = []
        for op, later in _successors(self.conn, revision):
            for change in later:
                changed = fields.get((change["table"], tuple(change["key"])))
                if changed and not changed.isdisjoint(change["after"] or change["before"]):
                    blocking.append(op)
                    break
                if not parents or change["table"] != "allocations":
                    continue
                a = self.after["allocations"].get(tuple(change["key"]))
                if a and (a["parent_tx"], a["parent_part"]) in parents:
                    blocking.append(op)
                    break
        require(not blocking, "undo_conflict", blocking_op_ids=blocking)


def _flag(v):
    require(type(v) in (bool, int) and v in (0, 1))
    return int(v)


def _money(cents):
    return f"{cents // 100}.{cents % 100:02d}"


def _as_item(tx, tz, fields):
    # Editing a partial row still goes through the same normalizer and matcher.
    item = {k: tx[k] for k in TX_FIELDS & tx.keys() if tx[k] is not None}
    item["amount"] = _money(tx["cents"])
    precision = tx["precision"]
    if precision == -2:
        item["occurred_at"] = tx["day"]
    else:
        stamp = datetime(1970, 1, 1, tzinfo=ZoneInfo("UTC")) + timedelta(microseconds=tx["at_us"])
        text = stamp.astimezone(ZoneInfo(tz)).isoformat(timespec="minutes" if precision == -1 else "microseconds")
        if precision >= 0:
            text = text[:19 + (precision + 1 if precision else 0)] + text[26:]
        item["occurred_at"] = text
    if "occurred_at" not in fields:
        item["date_only"] = precision == -2
    return {**item, **fields}


def _log(conn, request_hash, changes, result, action, undo_of=None):
    db._insert(conn, "operations", dict(op_id=result["op_id"], revision=result["revision"],
              action=action, committed_us=time.time_ns() // 1000, request_hash=request_hash,
              undo_of=undo_of, changes=changes, receipt=result))


def write(req, dry_run, *, conn, allow_direct=False):
    result = _empty(None, None)
    try:
        require(isinstance(req, dict))
        _envelope(req, dry_run, allow_direct)
        result["op_id"] = req["op_id"]
        request_hash = db.digest(dict(req, dry_run=dry_run))
        with db.transaction(conn, readonly=dry_run):
            require(conn.execute("SELECT book_id FROM meta").fetchone()[0] == req["book_id"])
            rev = result["revision"] = db.revision(conn)
            previous = conn.execute("SELECT * FROM operations WHERE op_id=?", (req["op_id"],)).fetchone()
            if previous:
                require(not dry_run and previous["request_hash"] == request_hash, "op_id_conflict")
                return _replay(conn, previous)
            require(req["expected_revision"] == rev, "stale_revision")
            plan = Plan(conn, req, result)
            if req["action"] == "delete":
                plan.delete()
            elif req["action"] == "undo":
                plan.undo()
            else:
                plan.items()
            if result["conflicts"]:
                return result
            changes = plan.validate()
            if dry_run:
                return result
            require(req.get("result_hash", result["result_hash"]) == result["result_hash"], "result_mismatch")
            _apply(conn, changes, plan.after["allocations"])
            saved = dict(result, revision=rev + 1, saved=True)
            _log(conn, request_hash, changes, saved, req["action"], req.get("target_op_id"))
        return saved
    except sqlite3.Error as exc:
        result["conflicts"].append({"code": sqlite_failure(exc)})
    except (ValueError, KeyError, TypeError, OverflowError, IndexError, AttributeError, RecursionError) as exc:
        result["conflicts"].append(conflict(exc))
    result["result_hash"] = None
    return result


def _ordered(rows, table):
    """Topological order for the two self-referencing tables during migration."""
    pending = {db.key(table, r): r for r in rows}
    require(len(pending) == len(rows), "invalid_reference")
    while pending:
        ready = []
        for key, row in pending.items():
            parent = ((row["original_id"],) if table == "transactions"
                      else (row["parent_tx"], row["parent_part"]))
            if parent not in pending:
                ready.append(key)
        require(ready, "invalid_reference")
        for key in ready:
            yield pending.pop(key)


def load_initial(path, tables, *, receipt):
    """Offline-only initial import. There is no mutation path to an existing book."""
    require(isinstance(tables, dict) and tables.keys() <= set(db.BUSINESS) and
            isinstance(receipt, dict) and len(tables.get("meta", [])) == 1)
    tables = deepcopy(tables)
    try:
        with db.new_database(path) as conn:
            spec = db.columns(conn)
            for t in db.BUSINESS:
                rows = tables.setdefault(t, [])
                require(isinstance(rows, list))
                for row in rows:
                    for k in row.keys() & db.JSON_TYPES.keys():
                        if isinstance(row[k], str):
                            row[k] = json.loads(row[k])
                    db.check_fields(spec[t], row)
                    if t == "balance_observations":
                        require(row["revision"] == 1)
                if t in ("transactions", "allocations"):
                    rows = _ordered(rows, t)
                for row in rows:
                    db._insert(conn, t, row)
            _validate(tables)
            _check_initial_evidence(receipt, tables["source_refs"])
            result = dict(receipt, op_id="init", revision=1, saved=True, replayed=False)
            _log(conn, db.digest([tables, receipt]), [], result, "init")
    except (sqlite3.Error, KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("invalid_request", {}) from exc
    return 1
