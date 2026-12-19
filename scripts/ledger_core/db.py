"""SQLite plumbing for an explicitly selected local book. No path discovery."""

import fcntl
import hashlib
import json
import os
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import weakref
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


@contextmanager
def _checkpoint_gate(path):
    """Do not wait for readers. Commits can still append to the WAL."""
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(directory)


class _Writer(sqlite3.Connection):
    _path = None

    def protect_readers(self, path):
        # A WAL is already established. Later readers use native WAL locks.
        self._path = path
        with _checkpoint_gate(path) as clear:
            if not clear:
                self.execute("PRAGMA wal_autocheckpoint=0")

    def close(self):
        if self._path is None:
            return super().close()
        path, self._path = self._path, None
        # Exclude new inspections across last-close checkpoint and unlink.
        # If a cold reader or an opening WAL reader already holds the gate,
        # keep SQLite's WAL alive through writer close with a native read pin.
        with ExitStack() as scope:
            try:
                if not scope.enter_context(_checkpoint_gate(path)):
                    pin = scope.enter_context(closing(_open(path, True)))
                    pin.execute("BEGIN")
                    pin.execute("SELECT singleton FROM meta").fetchall()
            finally:
                super().close()


def _open(path, readonly, *, cold=False):
    require(readonly or not cold)
    mode = "ro" if readonly else "rw"
    uri = f"{path.as_uri()}?mode={mode}" + ("&immutable=1" if cold else "")
    conn = sqlite3.connect(uri, uri=True, timeout=2, isolation_level=None,
                           factory=sqlite3.Connection if readonly else _Writer)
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


def _checked(path, readonly, *, cold=False):
    conn = _open(path, readonly, cold=cold)
    try:
        # An immutable handle reports "delete" even for a WAL-format file.
        # The on-disk read/write versions are checked before that open.
        if not cold:
            require(conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal")
        meta = conn.execute("SELECT * FROM meta WHERE singleton=1").fetchone()
        require(meta is not None)
        validate_meta(meta)
        if not readonly:
            conn.protect_readers(path)
        return conn
    except BaseException:
        conn.close()
        raise


def _generation(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe_path")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _has_journal(path):
    def sidecar(suffix):
        try:
            info = os.lstat(str(path) + suffix)
        except FileNotFoundError:
            return None
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe_path")
        return info

    require(sidecar("-journal") is None, "busy")
    shm, wal = sidecar("-shm"), sidecar("-wal")
    # Never let a reader synthesize a missing WAL for an orphan index.
    require(shm is None or wal is not None, "busy")
    # Older publications may have only an empty WAL, containing no frames.
    return shm is not None or (wal is not None and wal.st_size > 0)


class _ReadCursor:
    """A cursor may outlive the initial statement or be reused across transactions."""

    def __init__(self, reader):
        self.connection = reader
        self._cursor = reader._conn.cursor()

    def execute(self, sql, parameters=()):
        conn = self.connection._current()
        if self._cursor.connection is not conn:
            self._cursor = conn.cursor()
        self._step(self._cursor.execute, sql, parameters)
        return self

    def _step(self, operation, *args):
        # A foreign checkpoint can invalidate a cursor between calls or
        # while SQLite steps it. Check even on errors and end of iteration:
        # an invalidated snapshot can otherwise look like a corrupt database.
        self.connection._check()
        try:
            return operation(*args)
        finally:
            self.connection._check()

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    def __iter__(self):
        return self

    def __next__(self):
        return self._step(next, self._cursor)

    def fetchone(self):
        return self._step(self._cursor.fetchone)

    def fetchall(self):
        return self._step(self._cursor.fetchall)

    def fetchmany(self, *args):
        return self._step(self._cursor.fetchmany, *args)


class _ColdReader:
    """Direct, checkpointed view until the first WAL. Never change a pinned view.

    The directory lease is shared across processes, also covering the gap
    between inspecting the files and SQLite opening the main database. Use
    a directory rather than the database: SQLite owns its byte-range locks.
    """

    _authorizer = None

    def __init__(self, path, conn, generation, directory):
        self._path, self._conn, self._generation = path, conn, generation
        self._release = weakref.finalize(self, os.close, directory)

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def set_authorizer(self, callback):
        self._conn.set_authorizer(callback)
        self._authorizer = callback

    def _check(self):
        # Refuse to return results if a non-cooperating process replaced
        # or checkpointed the main file underneath this particular snapshot.
        if self._release.alive:
            require(self._generation == _generation(self._path), "busy")

    def _current(self):
        self._check()
        if self._release.alive and not self._conn.in_transaction and _has_journal(self._path):
            live = _checked(self._path, True)
            try:
                if self._authorizer is not None:
                    live.set_authorizer(self._authorizer)
                self._conn.close()
            except BaseException:
                live.close()
                raise
            self._conn = live
            self._release()
        return self._conn

    def cursor(self):
        return _ReadCursor(self)

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def close(self):
        try:
            self._conn.close()
        finally:
            self._release()


def connect(path, *, readonly=False):
    path = _path(path)
    require(path.is_file() and path.stat().st_nlink == 1, "unsafe_path")
    if not readonly:
        return _checked(path, False)
    # Apple SQLite cannot open a closed WAL database with mode=ro alone;
    # other builds would create an empty WAL and shared-memory index.
    with ExitStack() as scope:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        scope.callback(os.close, directory)
        fcntl.flock(directory, fcntl.LOCK_SH)
        before = _generation(path)
        if _has_journal(path):
            return _checked(path, True)
        with path.open("rb") as stream:
            versions = stream.read(20)[18:20]
        try:
            conn = scope.enter_context(closing(_checked(path, True, cold=True)))
        finally:
            require(before == _generation(path), "busy")
        require(versions == b"\x02\x02")
        if _has_journal(path):
            return _checked(path, True)
        reader = _ColdReader(path, conn, before, directory)
        scope.pop_all()  # Reader owns the connection and lease until close or handoff.
        return reader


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
        # Only publish the checkpointed main file. Empty, persistent WALs
        # from the staging connection stay in the private staging directory.
        wal = Path(str(tmp) + "-wal")
        if wal.exists():
            require(wal.stat().st_size == 0, "backup_invalid")
        try:
            os.link(tmp, target)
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
