"""SQLite plumbing for an explicitly selected local book. No path discovery."""

import hashlib
import json
import os
from contextlib import closing, contextmanager
from pathlib import Path
import re
import sqlite3
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import require

SCHEMA_VERSION = 1
KEYS = {
    "accounts": ("id",),
    "meta": ("singleton",),
    "transactions": ("id",),
    "allocations": ("tx_id", "part"),
    "source_refs": ("namespace", "ref"),
    "budgets": ("month", "category"),
    "merchant_rules": ("match_key",),
    "balance_observations": ("scope_key", "observed_on", "revision", "seq"),
    "operations": ("revision",),
}
JSON_TYPES = {"settings": dict, "changes": list, "receipt": dict, "aliases": list, "scope_key": list}
BUSINESS = tuple(t for t in KEYS if t != "operations")
MAX_INT = 2**63 - 1


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def encode(name, value):
    return canonical(value) if name in JSON_TYPES else value


def decode(row):
    return {k: json.loads(v) if k in JSON_TYPES else v for k, v in dict(row).items() if k != "date_only"}


def key(table, row):
    return tuple(encode(k, row[k]) for k in KEYS[table])


def columns(conn):
    # table_info deliberately omits virtual columns.
    return {t: {r["name"]: (r["type"], r["notnull"]) for r in conn.execute(f"PRAGMA table_info({t})")}
            for t in KEYS}


def check_fields(spec, row, *, partial=False):
    require(isinstance(row, dict) and (row.keys() <= spec.keys() if partial else row.keys() == spec.keys()))
    for k, v in row.items():
        kind, mandatory = spec[k]
        if v is None:
            require(not mandatory)
        elif k in JSON_TYPES:
            require(isinstance(v, JSON_TYPES[k]))
        elif kind == "INTEGER":
            require(type(v) is int and -MAX_INT - 1 <= v <= MAX_INT)
        else:
            require(isinstance(v, str) and "\0" not in v)


def _insert(conn, table, row):
    # Column names always come from a checked schema, never a request.
    conn.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                 [encode(k, v) for k, v in row.items()])


def revision(conn):
    return conn.execute("SELECT coalesce(max(revision),0) FROM operations").fetchone()[0]


def validate_meta(meta):
    require(meta["singleton"] == 1 and meta["schema_version"] == SCHEMA_VERSION)
    require(isinstance(meta["book_id"], str) and meta["book_id"] and meta["book_id"].strip() == meta["book_id"])
    require(isinstance(meta["currency"], str) and re.fullmatch("[A-Z]{3}", meta["currency"]))
    try:
        ZoneInfo(meta["tz"])
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise ValueError("invalid_time", {}) from None


def _open(path, readonly):
    mode = "ro" if readonly else "rw"
    conn = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=2, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        if readonly:
            conn.execute("PRAGMA query_only=ON")
        require(conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1)
        return conn
    except BaseException:
        conn.close()
        raise


def _path(path):
    path = Path(path)
    require(path.name and ".." not in path.parts and not path.is_symlink(), "unsafe_path")
    try:
        root = path.parent.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("unsafe_path", {}) from None
    require(root == path.parent.absolute(), "unsafe_path")
    return root / path.name


def connect(path, *, readonly=False):
    path = _path(path)
    require(path.is_file() and path.stat().st_nlink == 1, "unsafe_path")
    conn = _open(path, readonly)
    try:
        require(conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal")
        meta = conn.execute("SELECT * FROM meta WHERE singleton=1").fetchone()
        require(meta is not None)
        validate_meta(meta)
        return conn
    except BaseException:
        conn.close()
        raise


@contextmanager
def transaction(conn, *, readonly=False):
    require(not conn.in_transaction, "busy")
    if not readonly:
        require(not conn.execute("PRAGMA query_only").fetchone()[0], "read_only")
    conn.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def check_integrity(conn):
    require(conn.execute("PRAGMA foreign_key_check").fetchone() is None, "invalid_reference")
    require(conn.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok", "backup_invalid")


def _unused(target):
    for suffix in ("", "-wal", "-shm", "-journal"):
        require(not os.path.lexists(str(target) + suffix), "unsafe_path")


@contextmanager
def new_database(path):
    """Stage privately and publish a closed, checkpointed DB without overwriting anything."""
    target = _path(path)
    _unused(target)
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        tmp = Path(stage) / "new.db"
        tmp.touch(mode=0o600, exist_ok=False)
        with closing(_open(tmp, False)) as conn:
            require(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal")
            conn.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
            with transaction(conn):
                yield conn
                check_integrity(conn)
            require(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0, "busy")
        _unused(target)
        # Some SQLite builds retain an empty WAL on close and require it to
        # exist for the very first mode=ro reader. Preserve SQLite's own file
        # before exposing the main database. Never copy a live WAL or shm.
        wal, published = Path(str(tmp) + "-wal"), Path(str(target) + "-wal")
        persistent = wal.exists()
        try:
            if persistent:
                require(wal.stat().st_size == 0, "backup_invalid")
                os.link(wal, published)
            try:
                os.link(tmp, target)
            except BaseException:
                if persistent and os.path.samestat(wal.stat(), published.lstat()):
                    published.unlink()
                raise
        except FileExistsError:
            raise ValueError("unsafe_path", {}) from None
        tmp.unlink()


def initialize(path, *, book_id, currency="CNY", tz="Asia/Shanghai"):
    meta = dict(singleton=1, book_id=book_id, schema_version=SCHEMA_VERSION, currency=currency,
                tz=tz, default_account_id=None, settings={})
    validate_meta(meta)
    with new_database(path) as conn:
        check_fields(columns(conn)["meta"], meta)
        _insert(conn, "meta", meta)
    return 0
