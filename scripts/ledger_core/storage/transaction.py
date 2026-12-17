"""Recoverable bundle writes for the ledger and its profile.

The fixed target allowlist prevents a tampered journal from choosing write paths.
All callers hold the ledger lock. Incomplete commits finish before the next read.
"""
import json
from pathlib import Path
from . import change_history
from .documents import read_json, atomic_write_json, write_text_secure
from ..services.profile import runtime_dir, profile_path


def targets(path):
    return {"ledger": Path(path), "profile": profile_path(path), "runtime": runtime_dir(path) / "runtime.json"}


def recover(path):
    journal = runtime_dir(path) / "pending.json"
    if not journal.exists():
        return
    bundle = read_json(journal)
    allowed = targets(path)
    if not isinstance(bundle, dict) or not bundle or not set(bundle).issubset(allowed):
        raise ValueError("Invalid pending transaction; manual recovery required")
    ledger = None
    for key, value in bundle.items():
        if not isinstance(value, str):
            raise ValueError("Invalid pending transaction payload")
        if key != "profile":
            document = json.loads(value)
            if key == "ledger":
                ledger = change_history.hydrate(path, document)
    for key, value in bundle.items():
        write_text_secure(allowed[key], value)
    journal.unlink()
    return ledger


def commit(path, bundle):
    if not set(bundle).issubset(targets(path)):
        raise ValueError("Unknown bundle target")
    journal = runtime_dir(path) / "pending.json"
    if journal.exists():
        raise ValueError("Recover the previous transaction before committing")
    if "ledger" in bundle:
        # Local saves have a document. Sync supplies the exact portable text.
        value = bundle["ledger"]
        if change_history.is_split(path):
            value = change_history.pack(path, json.loads(value) if isinstance(value, str) else value)
        elif isinstance(value, dict):
            value = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        bundle = {**bundle, "ledger": value}
    atomic_write_json(journal, bundle)
    return recover(path)
