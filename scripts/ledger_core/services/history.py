"""Read the offline source status only. The SQLite writer has no Git lifecycle."""
import json

from . import profile
from ..storage.documents import _retired


def location(path):
    return profile.runtime_dir(path) / "history"


def settings(path):
    target = profile.runtime_dir(path) / "git-local.json"
    value = json.loads(target.read_text()) if target.exists() else {"mode": "off"}
    if not isinstance(value, dict) or value.get("mode") not in {"off", "local", "remote"}:
        raise ValueError("Invalid local Git settings")
    return value


def sync_status(path):
    target = profile.runtime_dir(path) / 'sync-local.json'
    return json.loads(target.read_text()) if target.exists() else {'state':'never_synced'}


git = configure = start_worker = drain = record = restore = _retired
sync = queue_auto_sync = flush_auto_sync = _retired
