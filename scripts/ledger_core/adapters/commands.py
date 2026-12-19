"""Shared, side-effect-free boundary for the local CLI and loopback HTTP server."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import re
import stat
import tempfile

MAX_BODY_BYTES = 5_000_000
VIEWS = ("transactions", "summary", "accounts", "members", "work_funds", "budget", "reconcile")
FILTERS = ("start", "end", "account_id", "member_id", "category", "offset", "limit")
ACTIONS = {"record", "edit", "delete", "import", "link", "split", "settle", "undo",
           "account", "budget", "rule", "settings", "reconcile"}
CODES = set("""
invalid_mode confirmation_required result_hash_required result_mismatch stale_revision
op_id_conflict invalid_time invalid_allocation likely_duplicate source_conflict deleted_match
tx_not_found settlement_exists refund_exists undo_conflict route_mismatch invalid_order
settlement_exceeded pay_not_found refund_exceeded invalid_request invalid_amount
invalid_reference control_mismatch dependency_exists busy unsafe_path read_only backup_invalid
""".split())


def reject(code="invalid_request"):
    raise ValueError(code, {})


def failure(error):
    """Do not expose parser, database, filesystem or exception text."""
    code = "invalid_request"
    details = {}
    if isinstance(error, ValueError) and error.args and isinstance(error.args[0], str) and error.args[0] in CODES:
        code = error.args[0]
        if len(error.args) == 2 and isinstance(error.args[1], dict):
            details = error.args[1]
    conflict = {"code": code}
    for key in ("row", "tx_id", "part", "candidates", "blocking_op_ids"):
        if key in details:
            conflict[key] = details[key]
    return {"saved": False, "replayed": False, "conflicts": [conflict]}


def isolated_db(path, *, new=False):
    """Only an explicit database inside a private local scratch directory.

    Accept macOS system /tmp and /var aliases, but no user-controlled symlinks.
    Never resolve an arbitrary CLI path to see whether it might point into scratch.
    """
    raw = str(path)
    if not re.fullmatch(r"/(?:private/)?(?:tmp|var/folders/[^/]+/[^/]+/T)/.+", raw):
        reject("unsafe_path")
    db = Path(raw)
    if (db.suffix not in (".db", ".sqlite", ".sqlite3") or str(db) != raw or
            set(p.lower() for p in db.parts) & {"..", "data", "ledgers", "default", "lazy-ledger", ".lazy-ledger",
                                               ".agents", ".codex", "skills", "backups", "reports"}):
        reject("unsafe_path")
    try:
        if os.uname().sysname == "Darwin" and db.parts[1] in ("tmp", "var"):
            db = Path("/private") / db.relative_to("/")
        for folder in reversed(db.parents):
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode):
                reject("unsafe_path")
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            reject("unsafe_path")
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                info = Path(str(db) + suffix).lstat()
            except FileNotFoundError:
                if not new and not suffix:
                    reject("unsafe_path")
                continue
            if new or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                reject("unsafe_path")
    except OSError:
        reject("unsafe_path")
    return db


def _object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        reject()
    return value


def decode(raw):
    if len(raw) > MAX_BODY_BYTES:
        reject()
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=lambda _: reject())
    if not isinstance(value, dict):
        reject()
    return value


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _check_fields(value):
    if isinstance(value, dict):
        # The kernel owns the detailed action-specific field lists.
        if value.keys() & {"path", "file", "db", "db_path", "sql", "output", "output_dir", "filename",
                           "table", "tables", "changes", "inverse", "undo_of", "allow_direct", "direct",
                           "skip_validation", "allow_duplicate", "force", "proposal", "profile"}:
            reject()
        for child in value.values():
            _check_fields(child)
    elif isinstance(value, list):
        for child in value:
            _check_fields(child)


def write_request(path, body, *, direct=False):
    """Only the CLI passes its explicit --direct capability. Never infer it."""
    if not isinstance(body, dict):
        reject()
    req = body.copy()
    dry_run = req.pop("dry_run", None)
    mode = req.get("mode")
    if (type(dry_run) is not bool or mode not in ("preview", "confirm", "direct") or
            dry_run != (mode == "preview") or direct is not (mode == "direct")):
        reject("invalid_mode")
    if mode == "confirm":
        if req.get("confirm") is not True:
            reject("confirmation_required")
    elif "confirm" in req or (dry_run and "result_hash" in req):
        reject("invalid_mode")
    if (mode == "confirm" or "result_hash" in req) and not _nonempty(req.get("result_hash")):
        reject("result_hash_required")
    action = req.get("action")
    revision = req.get("expected_revision")
    if (not _nonempty(req.get("book_id")) or not _nonempty(req.get("op_id")) or
            type(revision) is not int or revision < 0 or not _nonempty(action) or action not in ACTIONS):
        reject()
    if direct and action in {"delete", "undo"}:
        reject("confirmation_required")
    keys = {"mode", "action", "book_id", "op_id", "expected_revision", "result_hash", "confirm"}
    target = {"delete": "tx_id", "undo": "target_op_id"}.get(action)
    if target:
        keys.add(target)
        if not _nonempty(req.get(target)):
            reject()
    else:
        keys.add("items")
        items = req.get("items")
        if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
            reject()
        for item in items:
            if action in {"edit", "link", "split", "settle"} and not _nonempty(item.get("tx_id")):
                reject()
            if (action == "rule" or item.get("delete")) and item.get("confirm") is not True:
                reject("confirmation_required")
            if direct and (item.get("delete") or "previous_allocations" in item or item.get("unlink")):
                reject("confirmation_required")
            if "previous_allocations" in item and not _nonempty(item.get("evidence")):
                reject("invalid_reference")
        if action == "import":
            keys.update(("file_hash", "controls"))
            if (not _nonempty(req.get("file_hash")) or not re.fullmatch(r"[a-f0-9]{64}", req["file_hash"])
                    or not isinstance(req.get("controls"), dict)):
                reject()
            if any(type(item.get("row")) is not int or item["row"] < 1 for item in items):
                reject()
    if req.keys() - keys:
        reject()
    _check_fields(req)
    database = isolated_db(path)
    from ledger_core import db, write
    with closing(db.connect(database, readonly=dry_run)) as conn:
        return write.write(req, dry_run, conn=conn, allow_direct=direct)


def query_request(path, filters):
    if filters.get("view") not in VIEWS or filters.keys() - {"view", *FILTERS}:
        reject()
    filters = filters.copy()
    for name in ("offset", "limit"):
        if name in filters:
            if not re.fullmatch(r"[0-9]+", str(filters[name])):
                reject()
            filters[name] = int(filters[name])
    database = isolated_db(path)
    from ledger_core import db, query
    with closing(db.connect(database, readonly=True)) as conn:
        return query.query(conn, filters)


def read_sql(path, sql):
    database = isolated_db(path)
    from ledger_core import db, query
    with closing(db.connect(database, readonly=True)) as conn:
        return query.read_sql(conn, sql)


def parse_request(path, raw, *, provider, format, options=None):
    database = isolated_db(path)
    if not raw or len(raw) > MAX_BODY_BYTES or format not in ("csv", "tsv", "xlsx", "json"):
        reject()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", provider):
        reject()
    if options is not None:
        if not isinstance(options, dict) or options.keys() - {"issuer", "account_id", "accounts", "source_tz"}:
            reject()
        for k, v in options.items():
            if k == "accounts":
                if not isinstance(v, dict) or not all(_nonempty(key) and _nonempty(val) for key, val in v.items()):
                    reject()
            elif not _nonempty(v):
                reject()
    from ledger_core import match
    # Neither client supplies a filename. The parser sees a private, short-lived file.
    with tempfile.TemporaryDirectory(dir=database.parent) as folder:
        source = Path(folder) / ("statement." + format)
        with source.open("xb") as output:
            output.write(raw)
        return match.parse_statement(source, provider=provider, options=options)
