"""Recoverable ledger bundles. All writes hold the ledger lock.

A deferred snapshot uses the journal itself as the durable queue entry. Only
after every business target is installed is the journal atomically renamed.
"""
import hashlib
import json
from pathlib import Path
from . import change_history
from .documents import read_json, atomic_write_json, write_text_secure
from ..services.profile import runtime_dir, profile_path


def targets(path):
    return {"ledger": Path(path), "profile": profile_path(path), "runtime": runtime_dir(path) / "runtime.json"}


def snapshot_dir(path):
    return runtime_dir(path) / "snapshot-queue"


def _install(path, journal, bundle, ledger):
    allowed = targets(path)
    for key, value in bundle.items():
        if key != "snapshot_profile":
            write_text_secure(allowed[key], value)
    if "snapshot_profile" in bundle:
        root = snapshot_dir(path)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        digest = hashlib.sha256(journal.read_bytes()).hexdigest()
        journal.replace(root / f"{ledger['revision']:020d}-{digest}.json")
    else:
        journal.unlink()
    return ledger


def recover(path):
    journal = runtime_dir(path) / "pending.json"
    if not journal.exists():
        return
    bundle = read_json(journal)
    allowed = targets(path)
    if not isinstance(bundle, dict) or not bundle or not set(bundle) <= (set(allowed) | {"snapshot_profile"}):
        raise ValueError("Invalid pending transaction; manual recovery required")
    ledger = None
    for key, value in bundle.items():
        if not isinstance(value, str):
            raise ValueError("Invalid pending transaction payload")
        if key in ("runtime", "ledger"):
            document = json.loads(value)
            if key == "ledger":
                ledger = change_history.hydrate(path, document)
    if "snapshot_profile" in bundle and ("runtime" not in bundle or not isinstance(ledger, dict)
            or type(ledger.get("revision")) is not int or ledger["revision"] < 0
            or bundle.get("profile", bundle["snapshot_profile"]) != bundle["snapshot_profile"]):
        raise ValueError("Invalid pending snapshot")
    return _install(path, journal, bundle, ledger)


def commit(path, bundle, *, current_only=False, defer_snapshot=False):
    if not set(bundle).issubset(targets(path)):
        raise ValueError("Unknown bundle target")
    journal = runtime_dir(path) / "pending.json"
    if journal.exists():
        raise ValueError("Recover the previous transaction before committing")
    if "ledger" in bundle:
        # Local saves have a document. Sync supplies the exact portable text.
        value = bundle["ledger"]
        if current_only:
            # Repository verified the manifest, appended one immutable shard,
            # and still holds the lock. Recovery from disk always revalidates.
            ledger = value
            if isinstance(value.get("changes"), dict):
                value = json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"
            else:
                value = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        elif change_history.is_split(path):
            value = change_history.pack(path, json.loads(value) if isinstance(value, str) else value)
        elif isinstance(value, dict):
            value = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        bundle = {**bundle, "ledger": value}
    if defer_snapshot:
        if "profile" in bundle:
            bundle["snapshot_profile"] = bundle["profile"]
        elif current_only and getattr(ledger, "profile_token", None):
            # Queue the same verified profile that supplied the transaction rules.
            bundle["snapshot_profile"] = ledger.profile_text
        else:
            bundle["snapshot_profile"] = profile_path(path).read_text(encoding="utf-8")
    atomic_write_json(journal, bundle)
    if current_only:
        return _install(path, journal, bundle, ledger)
    return recover(path)
