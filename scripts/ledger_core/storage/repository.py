"""Revision checked JSON persistence. Reads never initialize files."""
import hashlib
import json
import uuid
import copy
import subprocess
from pathlib import Path

from .documents import ledger_lock
from ..domain import work_funds
from ..domain.validation import validate
from ..domain.model import empty_ledger, normalize_ledger, now_iso
from ..services import profile, runtime
from . import change_history, transaction


class ConflictError(ValueError):
    pass


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Ledger(dict):
    """Transient read token is an attribute and never persisted as user data."""


def write_token(ledger):
    """Bind a short record request to the selected book and its rules."""
    return fingerprint([ledger.location, ledger.get("ledger_id"), ledger["revision"], ledger.file_digest,
                        ledger.profile_token, ledger.runtime_token])


def load(path, currency="CNY", create=True, *, read_only=False, current_only=False):
    path = Path(path)
    if not path.exists() and not create and not (profile.runtime_dir(path) / "pending.json").exists():
        raise FileNotFoundError(path)
    def read():
        # Current-state readers do not consume historical before/after rows.
        # The portable path retains its canonical token for existing proposals.
        current = read_only or current_only
        digest = None
        if current and path.exists():
            payload = path.read_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            raw = json.loads(payload)
            if read_only:
                change_history.verify(path, raw)
        else:
            raw = change_history.read(path) if path.exists() else None
        token = digest if current else fingerprint(raw) if raw is not None else None
        ledger = Ledger(normalize_ledger(raw, currency) if raw is not None else empty_ledger(currency))
        ledger.location = str(path.resolve())
        ledger.file_digest = digest
        ledger.read_token = None if read_only else token
        ledger.read_only = read_only
        ledger.current_only = current_only
        profile.attach(ledger, path)
        runtime.attach(ledger, path)
        if not current_only and ledger.pop("review_pending", False):
            # A compact write invalidated derived projections, not user decisions.
            # The token above still covers the exact persisted document.
            from ..services.inspections import build_review_queue
            from ..services.habits import refresh_usage_profile
            ledger["review_queue"] = build_review_queue(ledger, include_handled=True)
            refresh_usage_profile(ledger)
        return ledger
    if path.exists() or (profile.runtime_dir(path) / "pending.json").exists():
        with ledger_lock(path):
            transaction.recover(path)
            return read()
    ledger = read()
    return ledger


def save(path, ledger):
    if getattr(ledger, "read_only", False):
        raise ConflictError("Read-only context; reload before writing")
    path = Path(path)
    with ledger_lock(path):
        transaction.recover(path)
        daily = getattr(ledger, "current_only", False)
        if daily:
            if ledger.location != str(path.resolve()):
                raise ConflictError("Ledger path changed since it was read")
            payload = path.read_bytes() if path.exists() else None
            digest = hashlib.sha256(payload).hexdigest() if payload is not None else None
            if digest != ledger.read_token:
                raise ConflictError("Ledger changed since it was read; reload before writing")
            current = json.loads(payload) if payload is not None else None
            if ledger.get("changes") != (current or {}).get("changes"):
                raise ConflictError("Daily writes cannot replace history")
            change_history.verify(path, current)
        else:
            if isinstance(ledger.get("changes"), dict):
                raise ConflictError("Reload the portable ledger before editing history")
            current = change_history.read(path) if path.exists() else None
        if not daily and hasattr(ledger, "read_token"):
            actual = fingerprint(current) if current is not None else None
            if actual != ledger.read_token:
                raise ConflictError("Ledger changed since it was read; reload before writing")
        elif current is not None and ledger.get("revision", 0) != current.get("revision", 0):
            raise ConflictError("Stale ledger revision")
        normalize_ledger(ledger)
        ledger.setdefault("ledger_id", (current or {}).get("ledger_id") or "ledger_" + uuid.uuid4().hex)
        ledger["revision"] = (current or {}).get("revision", 0) + 1
        ledger["updated_at"] = now_iso()
        document = profile.updated_document(ledger, path)
        if hasattr(ledger, "profile_override"):
            document = profile.render(ledger.profile_override, getattr(ledger, "profile_text", ""))
        runtime_document = runtime.document(ledger, path)
        if current is None and document is None and not profile.profile_path(path).exists():
            initial = profile.empty_profile()
            fields = profile.confirmed_fields(ledger)
            initial["defaults"]["account_id"] = fields.pop("account_id")
            initial.update(fields)
            document = profile.render(initial)
        changes = []
        for collection in ("transactions", "accounts", "budgets", "categories", "bills", "review_queue", "imports"):
            before = {r.get("id"): r for r in (current or {}).get(collection, []) if isinstance(r, dict) and r.get("id")}
            after = {r.get("id"): r for r in ledger.get(collection, []) if isinstance(r, dict) and r.get("id")}
            for key in sorted(before.keys() | after.keys()):
                if before.get(key) != after.get(key):
                    changes.append({"collection": collection, "id": key, "before": copy.deepcopy(before.get(key)), "after": copy.deepcopy(after.get(key))})
        # Verify transitions against the persisted rows before writing even a history shard.
        if (any(isinstance(a, dict) and "role" in a for book in (current or {}, ledger)
                for a in book.get("accounts", []))
                or any(isinstance(r, dict) and not work_funds.FIELDS.isdisjoint(r) for r in ledger["transactions"])):
            validate(ledger)
            undo_of = getattr(ledger, "operation", {}).get("undo_of")
            events = change_history.hydrate(path, current).get("changes", []) if undo_of else ()
            work_funds.protect_changes(ledger["transactions"], changes, undo_of=undo_of, history=events)
        change_history.append(path, ledger, {**getattr(ledger, "operation", {}),
            "id": getattr(ledger, "operation", {}).get("id") or "op_" + uuid.uuid4().hex,
            "revision": ledger["revision"], "at": ledger["updated_at"], "changes": changes})
        bundle = {"ledger": ledger, "runtime": runtime_document}
        if document is not None:
            bundle["profile"] = document
        from ..services import history
        config = history.settings(path)
        background = daily and getattr(ledger, "background_history", False) and config.get("sync") != "after-write"
        queued = ((background or getattr(ledger, "durable_history", False)) and config["mode"] != "off"
                  and (document is not None or profile.profile_path(path).is_file()))
        committed = transaction.commit(path, bundle, current_only=daily, defer_snapshot=queued)
        if hasattr(ledger, "read_token"):
            if daily:
                ledger.file_digest = ledger.read_token = hashlib.sha256(path.read_bytes()).hexdigest()
            else:
                ledger.read_token = fingerprint(ledger)
            if daily and document is None:
                # document() and updated_document() rechecked the files' digests.
                ledger.runtime_token = hashlib.sha256(runtime_document.encode()).hexdigest()
            else:
                profile.attach(ledger, path)
                runtime.attach(ledger, path)
        try:
            if queued and background:
                history.start_worker(path)
                status = {"state": "queued", "revision": ledger["revision"], "remote_synced": False}
            elif queued:
                status = history.drain(path)
                if status["state"] == "empty":  # An older worker already drained this revision.
                    status = history.record(path, committed=committed)
            else:
                status = history.record(path, committed=committed)
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            status = {"state": "pending", "message": str(exc)}
        history.queue_auto_sync(path)
        if isinstance(ledger, Ledger):
            ledger.history_status = status
