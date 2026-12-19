"""Read-only access to the source format for offline checks."""
import json
from pathlib import Path


def read_json(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _retired(*args, **kwargs):
    raise ValueError("read_only", {})


# Fail closed for legacy adapters, including attempts to create lock files.
atomic_write_json = write_text_secure = ledger_lock = _retired
