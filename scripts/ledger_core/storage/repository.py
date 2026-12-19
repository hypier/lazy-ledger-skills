"""Read-only source access for offline validation. No initialization, recovery or sync."""
import hashlib
import json
from pathlib import Path

from ..domain.model import normalize_ledger
from ..services import profile, runtime
from . import change_history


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


def load(path, currency="CNY", *, create=False, read_only=True, current_only=False):
    path = Path(path)
    if create or not read_only or (profile.runtime_dir(path) / "pending.json").exists():
        raise ValueError("read_only", {})
    raw = change_history.read(path)
    ledger = Ledger(normalize_ledger(raw, currency))
    ledger.location = str(path.resolve())
    ledger.file_digest = fingerprint(raw)
    ledger.read_token = ledger.file_digest
    ledger.read_only = True
    ledger.current_only = current_only
    profile.attach(ledger, path)
    runtime.attach(ledger, path)
    return ledger


def save(*args, **kwargs):
    raise ValueError("read_only", {})
