"""Experimental repository binding. Never register it with a production entry point."""
import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from unittest.mock import patch

import projection
from ledger_core.domain import metrics, model, validation
from ledger_core.services import analysis, checkup, history, profile, runtime
from ledger_core.storage import change_history, repository, transaction
from ledger_core.storage.documents import ledger_lock, write_text_secure

SCHEMA = """
CREATE TABLE book (id INTEGER PRIMARY KEY CHECK(id=1), meta TEXT, ordering TEXT);
CREATE TABLE tx (id TEXT PRIMARY KEY, day TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE audit (seq INTEGER PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE stamp (n INTEGER NOT NULL);
INSERT INTO stamp VALUES(0);
CREATE TABLE stats (id INTEGER PRIMARY KEY CHECK(id=1), token TEXT, body TEXT, checksum TEXT);
CREATE TABLE outbox (id INTEGER PRIMARY KEY CHECK(id=1), documents TEXT NOT NULL);
"""
FILTER = "SELECT id,body FROM tx WHERE day BETWEEN ? AND ?"


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def connect(path):
    # The normal path must never silently create an empty replacement.
    db = sqlite3.connect(Path(path).as_uri() + "?mode=rw", uri=True)
    db.execute("PRAGMA synchronous=FULL")
    return db


def generation(db):
    return db.execute("SELECT n FROM stamp").fetchone()[0]


def read_book(db, *, period=None, audit=True):
    meta, ordering = db.execute("SELECT meta,ordering FROM book").fetchone()
    book = json.loads(meta)
    rows = db.execute(FILTER, period) if period else db.execute("SELECT id,body FROM tx")
    by_id = {key: json.loads(body) for key, body in rows}
    # The CLI's stable sort preserves ties. A backdated insert can change the
    # order without changing any existing row bodies.
    order = json.loads(ordering)
    book["transactions"] = [by_id[k] for k in order if not period or k in by_id]
    if (len(set(order)) != len(order) or len(book["transactions"]) != len(by_id)
            or any(k != row["id"] for k, row in by_id.items())):
        raise ValueError("Invalid transaction order or identity")
    if audit:
        book["changes"] = [json.loads(row[0]) for row in db.execute("SELECT body FROM audit ORDER BY seq")]
    return book


def lookup(db, book, rules, manifest):
    row = db.execute("SELECT token,body,checksum FROM stats").fetchone()
    if row and row[0] == projection.key(book, generation(db), rules, manifest):
        if row[2] == repository.fingerprint([row[0], row[1]]):
            return json.loads(row[1])


def cache(db, book, rules, manifest, data):
    if data is None:
        db.execute("DELETE FROM stats")
        return
    token = projection.key(book, generation(db), rules, manifest)
    body = encode(data)
    db.execute("INSERT OR REPLACE INTO stats VALUES(1,?,?,?)",
               (token, body, repository.fingerprint([token, body])))


def store(db, book, edits=None):
    meta = dict(book, transactions=[], changes=[])
    order = [t["id"] for t in book["transactions"]]
    db.execute("INSERT OR REPLACE INTO book VALUES(1,?,?)", (encode(meta), encode(order)))
    if edits is None:
        db.execute("DELETE FROM tx")
        db.execute("DELETE FROM audit")
        rows = book["transactions"]
        entries = book["changes"]
    else:
        changed = [x for x in edits if x["collection"] == "transactions"]
        db.executemany("DELETE FROM tx WHERE id=?", [(x["id"],) for x in changed if not x["after"]])
        rows = [x["after"] for x in changed if x["after"]]
        entries = book["changes"][-1:]
    db.executemany("INSERT OR REPLACE INTO tx VALUES(?,?,?)",
                   ((r["id"], r["occurred_at"][:10], encode(r)) for r in rows))
    db.executemany("INSERT INTO audit(body) VALUES(?)", ((encode(c),) for c in entries))


def import_json(source, path, variant):
    """Read a verified portable/split JSON bundle. Destination is a new lab copy."""
    if path.exists() or profile.runtime_dir(path).exists():
        raise FileExistsError(path)
    with ledger_lock(source):
        if (profile.runtime_dir(source) / "pending.json").exists() or history.pending(source):
            raise ValueError("Finish JSON recovery and snapshots first")
        book = change_history.read(source)
        validation.validate(model.normalize_ledger(book.copy()))
        if (book.get("schema_version") != model.SCHEMA_VERSION or not book.get("ledger_id")
                or not isinstance(book.get("changes"), list)):
            raise ValueError("Use the core migration for legacy JSON first")
        rules, token, text = profile.read(source)
        _, digest = runtime.read(source, book["schema_version"])
        if not token or not digest or history.settings(source)["mode"] not in {"off", "local"}:
            raise ValueError("Only self-contained local lab bundles are supported")
        account = rules["defaults"].get("account_id")
        if account and not any(a["id"] == account and not a.get("archived") for a in book["accounts"]):
            raise ValueError("Invalid profile account")
        write_text_secure(profile.profile_path(path), text)
        write_text_secure(profile.runtime_dir(path) / "runtime.json",
                          (profile.runtime_dir(source) / "runtime.json").read_text())
    path.touch(mode=0o600, exist_ok=False)
    with closing(connect(path)) as db, db:
        db.executescript(SCHEMA)
        if variant != "scan":
            db.execute("CREATE INDEX tx_day ON tx(day)")
        for table in ("book", "tx", "audit"):
            for action in ("insert", "update", "delete"):
                db.execute(f"""CREATE TRIGGER {table}_{action} AFTER {action} ON {table}
                               BEGIN UPDATE stamp SET n=n+1; END""")
        store(db, book)
        if variant == "stats":
            cache(db, book, token, digest, projection.rebuild(book))
        if read_book(db) != book or db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Incomplete import")


def export_json(path, target):
    """Return to a fresh, stock JSON installation without changing the source."""
    if target.exists() or profile.runtime_dir(target).exists():
        raise FileExistsError(target)
    with ledger_lock(path), closing(connect(path)) as db:
        recover(path)
        raw = read_book(db)
        validation.validate(raw)
        transaction.commit(target, {"ledger": raw, "profile": profile.read(path)[2],
                                    "runtime": (profile.runtime_dir(path) / "runtime.json").read_text()})
        if change_history.read(target) != raw:
            raise ValueError("Incomplete export")


def recover(path):
    """Publish sidecars once. Never overwrite an intervening human edit."""
    with closing(connect(path)) as db:
        row = db.execute("SELECT documents FROM outbox").fetchone()
        if not row:
            return
        for key, (before, text) in json.loads(row[0]).items():
            if key not in ("profile", "runtime"):
                raise ValueError("Invalid sidecar")
            target = transaction.targets(path)[key]
            current = target.read_text()
            if current != text:
                if profile.digest(current) != before:
                    raise ValueError("Sidecar changed during recovery")
                write_text_secure(target, text)


def checkpoint(stage):
    """Fault injection point used only by the lab tests."""


class Adapter:
    """Patch only within one single-threaded experiment, preserving core save/diff and Git."""

    def __init__(self, path, variant, view=None, period=None):
        self.path = path
        self.stats = variant == "stats"
        self.view = view
        self.period = period
        self.last = None
        self.original_record = history.record
        self.original_save = repository.save

    def check(self, path):
        if Path(path) != self.path or history.settings(path)["mode"] not in {"local", "off"}:
            raise ValueError("Outside the selected local experiment")

    def raw(self, path):
        self.check(path)
        with closing(connect(self.path)) as db:
            self.previous = read_book(db)
            return self.previous

    def load(self, path, currency="CNY", create=True, *, read_only=False, current_only=False):
        self.check(path)
        with ledger_lock(path), closing(connect(self.path)) as db:
            recover(path)
            short = read_only or self.view in {"summary", "list", "checkup", "month-check"}
            book = read_book(db, audit=not short, period=self.period if self.view == "list" else None)
            token = None if short else repository.fingerprint(book)
            ledger = repository.Ledger(model.normalize_ledger(book, currency))
            ledger.location = str(self.path)
            ledger.file_digest = repository.fingerprint([generation(db), book["ledger_id"]])
            ledger.read_token = token
            ledger.read_only = short
            # Use the core's portable save, including its canonical conflict check.
            ledger.current_only = False
            ledger.daily = current_only
            profile.attach(ledger, self.path)
            runtime.attach(ledger, self.path)
            self.last = ledger
            self.result = None
            if self.stats and self.view in {"summary", "checkup", "month-check"}:
                self.result = lookup(db, ledger, ledger.profile_token, ledger.runtime_token)
            return ledger

    def save(self, path, ledger):
        self.check(path)
        if ledger.location != str(self.path) or getattr(ledger, "background_history", False):
            raise ValueError("Requires the original local path and synchronous snapshots")
        with ledger_lock(path), closing(connect(self.path)) as db:
            if db.execute("SELECT 1 FROM outbox").fetchone():
                raise ValueError("Retry history save before another write")
            self.original_save(path, ledger)
            ledger.file_digest = repository.fingerprint([generation(db), ledger["ledger_id"]])

    def commit(self, path, bundle, *, current_only=False, defer_snapshot=False):
        self.check(path)
        if defer_snapshot or current_only:
            raise ValueError("Portable synchronous path required")
        book = bundle["ledger"]
        if book["ledger_id"] != self.previous["ledger_id"]:
            raise ValueError("Ledger identity changed")
        edits = book["changes"][-1]["changes"]
        reset = book["changes"][:-1] != self.previous["changes"]
        if reset and book.daily:
            raise repository.ConflictError("Daily writes cannot replace history")
        docs = {"runtime": [book.runtime_token, bundle["runtime"]],
                "profile": [book.profile_token, bundle.get("profile", book.profile_text)]}
        with closing(connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            result = None
            if self.stats and not reset:
                result = lookup(db, self.previous, book.profile_token, book.runtime_token)
            store(db, book, None if reset else edits)
            if self.stats:
                rules = profile.digest(bundle["profile"]) if "profile" in bundle else book.profile_token
                cache(db, book, rules, profile.digest(bundle["runtime"]), projection.update(result, book, edits))
            db.execute("INSERT INTO outbox VALUES(1,?)", (encode(docs),))
            checkpoint("before_commit")
        checkpoint("after_commit")
        recover(path)
        # repository.save immediately re-attaches profile defaults to the live
        # preferences. Git must receive the exact pre-attachment document.
        return dict(book, preferences=book["preferences"].copy())

    def record(self, path, *, committed=None):
        self.check(path)
        with ledger_lock(path), closing(connect(self.path)) as db:
            recover(path)
            status = self.original_record(path, committed=committed or read_book(db))
            checkpoint("after_snapshot")
            db.execute("DELETE FROM outbox")
            db.commit()
            return status

    def pending(self, path):
        self.check(path)
        with closing(connect(self.path)) as db:
            return db.execute("SELECT 1 FROM outbox").fetchone() is not None

    def balances(self, ledger):
        if self.result is not None and ledger is self.last:
            return projection.balances(ledger, self.result)
        return projection.account_balances(ledger)

    def trend(self, rows, end_date=None, months=6):
        if self.result is not None and rows is self.last["transactions"]:
            return projection.trend(self.result, end_date, months)
        return projection.month_trend(rows, end_date, months)

    @contextmanager
    def bind(self):
        with ExitStack() as stack:
            if self.view == "context":
                stack.enter_context(patch.object(history, "pending", self.pending))
            for obj, name, func in [
                (repository, "load", self.load), (repository, "save", self.save),
                (transaction, "commit", self.commit), (transaction, "recover", recover),
                (change_history, "read", self.raw), (history, "record", self.record),
                (metrics, "account_balances", self.balances), (analysis, "account_balances", self.balances),
                (checkup, "account_balances", self.balances), (analysis, "month_trend", self.trend),
            ]:
                stack.enter_context(patch.object(obj, name, func))
            yield self


def rebuild(path):
    with ledger_lock(path), closing(connect(path)) as db, db:
        recover(path)
        book = read_book(db)
        validation.validate(book)
        cache(db, book, profile.read(path)[1], runtime.read(path, book["schema_version"])[1],
              projection.rebuild(book))
