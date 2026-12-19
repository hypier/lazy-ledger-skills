"""Deterministic nine-table backup and exclusive publication to trusted output roots."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat

from . import db, write
from .errors import require

FORMAT = "lazy-ledger-sqlite-v1"
DIR_FLAGS = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
MOVEMENT = {"transactions", "allocations", "source_refs"}
CHANGE_TABLES = {
    "record": MOVEMENT, "import": MOVEMENT, "delete": MOVEMENT,
    "link": {"transactions", "source_refs"},
    "edit": {"transactions", "allocations"}, "split": {"transactions", "allocations"},
    "settle": {"transactions", "allocations"}, "reconcile": {"balance_observations"},
    "settings": {"meta"}, "account": {"accounts", "meta"}, "rule": {"merchant_rules"},
    "budget": {"budgets"}, "init": set(), "undo": set(db.BUSINESS),
}


@contextmanager
def _directory(root):
    path = Path(root)
    require(path.is_absolute() and ".." not in path.parts and path != Path("/"), "unsafe_path")
    fd = os.open("/", DIR_FLAGS)
    try:
        for part in path.parts[1:]:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        require(path.resolve(strict=True) == path and os.path.samestat(os.fstat(fd), path.stat()), "unsafe_path")
        yield fd
    finally:
        os.close(fd)


def _publish(root, name, data):
    # link(2), unlike replace/rename, fails if even a dangling symlink occupies the name.
    require(isinstance(name, str) and name not in ("", ".", "..") and
            not any(c in name for c in "/\\:\0") and not name.startswith("."), "unsafe_path")
    tmp = ".pending-" + secrets.token_hex(16)
    try:
        with _directory(root) as fd:
            out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                with os.fdopen(out, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                    st = os.fstat(f.fileno())
                    require(st.st_nlink == 1 and os.path.samestat(st, os.stat(tmp, dir_fd=fd, follow_symlinks=False)),
                            "unsafe_path")
                    os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            finally:
                os.unlink(tmp, dir_fd=fd)
            os.fsync(fd)
    except (OSError, TypeError):
        raise ValueError("unsafe_path", {}) from None
    return Path(root) / name


def write_report(output_dir, filename, content):
    """output_dir is a dedicated root supplied at startup. Only filename is user input."""
    require(isinstance(filename, str) and Path(filename).suffix.lower() in
            {".html", ".txt", ".md", ".json", ".csv", ".tsv"}, "unsafe_path")
    require(isinstance(content, (str, bytes)))
    return _publish(output_dir, filename, content.encode() if isinstance(content, str) else content)


def _export(conn):
    tables = {t: [db.decode(row) for row in conn.execute(f"SELECT * FROM {t} ORDER BY {','.join(keys)}")]
              for t, keys in db.KEYS.items()}
    payload = dict(format=FORMAT, book_id=tables["meta"][0]["book_id"], revision=db.revision(conn),
                   counts={t: len(rows) for t, rows in tables.items()}, tables=tables)
    return db.canonical(dict(payload, sha256=db.digest(payload))).encode()


def backup(conn, output_dir):
    database = Path(conn.execute("PRAGMA database_list").fetchone()["file"])
    require(Path(output_dir).absolute() not in database.parents, "unsafe_path")
    with db.transaction(conn, readonly=True):
        data = _export(conn)
        name = f"ledger-{db.revision(conn)}-{secrets.token_hex(8)}.json"
    return _publish(output_dir, name, data)


def _read(json_path):
    path = Path(json_path).absolute()
    try:
        with _directory(path.parent) as fd:
            handle = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(handle, "rb") as f:
                st = os.fstat(handle)
                require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "unsafe_path")
                return f.read()
    except OSError:
        raise ValueError("unsafe_path", {}) from None


def _check_change(spec, c):
    require(c.keys() == {"table", "key", "before", "after"})
    t = c["table"]
    require(t in db.BUSINESS and isinstance(c["key"], list) and len(c["key"]) == len(db.KEYS[t]))
    old, new = c["before"], c["after"]
    if old is None or new is None:
        require(t != "meta")
        row = old if new is None else new
        db.check_fields(spec[t], row)
        require(list(db.key(t, row)) == c["key"])
    else:
        require(old and old.keys() == new.keys() and old.keys().isdisjoint(db.KEYS[t]))
        require(t not in ("source_refs", "balance_observations"))
        if t == "meta":
            require(old.keys() <= {"settings", "default_account_id"})
        db.check_fields(spec[t], old, partial=True)
        db.check_fields(spec[t], new, partial=True)


def _check_delete(op):
    tx, = op["receipt"]["rows"]
    transaction = {k: v for k, v in tx.items() if k not in ("refs", "allocations")}
    refs = [dict(ref, tx_id=tx["id"]) for ref in tx["refs"]]
    require(all(c["after"] is None for c in op["changes"]))
    for t, rows in (("transactions", [transaction]), ("allocations", tx["allocations"]), ("source_refs", refs)):
        images = [c["before"] for c in op["changes"] if c["table"] == t]
        require(sorted(rows, key=db.canonical) == sorted(images, key=db.canonical))
        if t != "transactions":
            require(all(r["tx_id"] == tx["id"] for r in rows))


def _check_history(tables, spec):
    """Walk the log backwards against its business images. Never execute file-supplied commands."""
    by_id = {}
    undone = set()
    for rev, op in enumerate(tables["operations"], 1):
        action, receipt = op["action"], op["receipt"]
        require(op["revision"] == rev and op["op_id"] and re.fullmatch("[0-9a-f]{64}", op["request_hash"]))
        require(action in write.ACTIONS or (action == "init" and rev == 1 and not op["changes"]))
        require(receipt["op_id"] == op["op_id"] and receipt["revision"] == rev and receipt["saved"] is True)
        if action != "init":
            require(receipt["replayed"] is False and receipt["conflicts"] == [] and
                    re.fullmatch("[0-9a-f]{64}", receipt["result_hash"]))
        seen = set()
        for c in op["changes"]:
            _check_change(spec, c)
            key = (c["table"], tuple(c["key"]))
            require(c["table"] in CHANGE_TABLES[action] and key not in seen)
            seen.add(key)
            if action == "reconcile":
                require(c["before"] is None and c["after"]["revision"] == rev)
            if action in ("import", "record", "link"):
                require(c["after"] is not None)
        if action == "undo":
            target = op["undo_of"]
            require(target in by_id and by_id[target]["action"] not in ("init", "undo") and target not in undone)
            inverse = [dict(c, before=c["after"], after=c["before"]) for c in by_id[target]["changes"]]
            require(sorted(inverse, key=db.canonical) == sorted(op["changes"], key=db.canonical))
            undone.add(target)
        if action == "delete":
            _check_delete(op)
        if "transfer_sides" in receipt:
            require(action == "import" and isinstance(receipt["transfer_sides"], list))
            refs = {(r["namespace"], r["ref"]) for tx in receipt["rows"] if tx["kind"] == "transfer"
                    for r in tx["refs"]}
            for triple in receipt["transfer_sides"]:
                require(isinstance(triple, list) and len(triple) == 3)
                namespace, ref, side = triple
                require(namespace.startswith("bank/") and (namespace, ref) in refs and side in ("income", "expense"))
        by_id[op["op_id"]] = op
    state = {t: {db.key(t, r): dict(r) for r in tables[t]} for t in db.BUSINESS}
    for op in reversed(tables["operations"]):
        for c in reversed(op["changes"]):
            rows = state[c["table"]]
            key, old, new = tuple(c["key"]), c["before"], c["after"]
            if new is None:
                require(key not in rows)
                rows[key] = dict(old)
            elif old is None:
                require(rows.pop(key) == new)
            else:
                require(all(rows[key][k] == v for k, v in new.items()))
                rows[key].update(old)
    if not tables["operations"] or tables["operations"][0]["action"] != "init":
        require(all(not rows for t, rows in state.items() if t != "meta"))
        require(state["meta"][(1,)]["default_account_id"] is None and not state["meta"][(1,)]["settings"])
    else:
        write._validate(write._snapshot(state))
        write._check_initial_evidence(tables["operations"][0]["receipt"], state["source_refs"].values())


def restore(json_path, new_db_path):
    raw = _read(json_path)
    try:
        payload = json.loads(raw)
        require(payload.pop("sha256") == db.digest(payload) and payload["format"] == FORMAT)
        tables = payload["tables"]
        require(tables.keys() == db.KEYS.keys() and len(tables["meta"]) == 1)
        require(payload["book_id"] == tables["meta"][0]["book_id"])
        require(payload["counts"] == {t: len(rows) for t, rows in tables.items()})
        require(payload["revision"] == len(tables["operations"]))
        with db.new_database(new_db_path) as conn:
            conn.execute("PRAGMA defer_foreign_keys=ON")
            spec = db.columns(conn)
            for t, rows in tables.items():
                require(isinstance(rows, list))
                for row in rows:
                    db.check_fields(spec[t], row)
                    db._insert(conn, t, row)
            _check_history(tables, spec)
            write._validate({t: tables[t] for t in db.BUSINESS})
            db.check_integrity(conn)
            require(_export(conn) == raw)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, sqlite3.Error, OverflowError,
            RecursionError) as exc:
        if exc.args and exc.args[0] == "unsafe_path":
            raise
        raise ValueError("backup_invalid", {}) from None
    return payload["revision"]
