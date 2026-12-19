"""Verify and read immutable source history for offline checks."""
import hashlib
import json
import re
from pathlib import Path

from ..services.profile import runtime_dir
from .documents import read_json


LAYOUT = "sha256-json-v1"


def directory(path):
    return runtime_dir(path) / "change-history"


def _references(document):
    value = document.get("changes") if isinstance(document, dict) else None
    if not isinstance(value, dict):
        return None
    parts = value.get("files")
    if value.get("storage") != LAYOUT or not isinstance(parts, list) or any(
        not isinstance(part, str) or not re.fullmatch(r"[0-9a-f]{64}", part) for part in parts
    ):
        raise ValueError("Invalid local change history manifest")
    return parts


def _serialize(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _verified_parts(path, parts):
    for digest in parts:
        file = directory(path) / (digest + ".json")
        try:
            payload = file.read_bytes()
        except FileNotFoundError as exc:
            raise ValueError(f"Missing local change history file: {file.name}") from exc
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError(f"Corrupt local change history file: {file.name}")
        yield payload


def verify(path, document):
    """Check immutable history without decoding old before/after rows."""
    for _ in _verified_parts(path, _references(document) or ()):
        pass


def hydrate(path, document):
    parts = _references(document)
    if parts is None:
        return document
    return {**document, "changes": [json.loads(payload) for payload in _verified_parts(path, parts)]}


def read(path):
    return hydrate(path, read_json(path))


def portable_text(path):
    text = Path(path).read_text(encoding="utf-8")
    document = json.loads(text)
    hydrated = hydrate(path, document)
    return text if hydrated is document else _serialize(hydrated)


def is_split(path):
    return directory(path).is_dir() and Path(path).is_file() and _references(read_json(path)) is not None
