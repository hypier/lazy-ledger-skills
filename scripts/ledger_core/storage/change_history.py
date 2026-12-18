"""Store local operation history in immutable files and read it as one ledger."""
import hashlib
import json
import re
from pathlib import Path

from ..services.profile import runtime_dir
from .documents import read_json, write_text_secure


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


def _store_part(root, change):
    text = _serialize(change)
    payload = text.encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    file = root / (digest + ".json")
    if not file.is_file() or file.read_bytes() != payload:
        write_text_secure(file, text)
    return digest


def append(path, document, change):
    """Append to a verified manifest or an ordinary in-document log."""
    parts = _references(document)
    if parts is None:
        document.setdefault("changes", []).append(change)
    else:
        parts.append(_store_part(directory(path), change))


def pack(path, document):
    """Write immutable parts before publishing any references to them."""
    if "changes" not in document:
        return _serialize(document)
    if not isinstance(document["changes"], list):
        raise ValueError("Ledger changes must be a list before splitting")
    root = directory(path)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    parts = [_store_part(root, change) for change in document["changes"]]
    return _serialize({**document, "changes": {"storage": LAYOUT, "files": parts}})


def split(path):
    """Switch the local format while holding the recovered ledger lock."""
    file = Path(path)
    before = file.stat().st_size
    document = read_json(file)
    if not isinstance(document, dict):
        raise ValueError("Ledger JSON root must be an object")
    parts = _references(document)
    applied = parts is None and "changes" in document
    if applied:
        write_text_secure(file, pack(file, document))
    elif parts is not None:
        hydrate(file, document)
    return {
        "applied": applied,
        "files": len(document["changes"]) if applied else len(parts or []),
        "directory": str(directory(file).resolve()),
        "before_bytes": before,
        "after_bytes": file.stat().st_size,
    }
