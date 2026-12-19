"""Locations in an offline source bundle. Never recover or commit legacy journals."""
from pathlib import Path

from ..services.profile import runtime_dir, profile_path


def targets(path):
    return {"ledger": Path(path), "profile": profile_path(path), "runtime": runtime_dir(path) / "runtime.json"}


def snapshot_dir(path):
    return runtime_dir(path) / "snapshot-queue"
