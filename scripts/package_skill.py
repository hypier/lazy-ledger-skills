#!/usr/bin/env python3
"""Validate and package the Lazy Ledger skill.

Ship only the fixed SQLite application, skill guidance and workbench resources.
Never enumerate private directories or use a checkout as an implicit file list.

Usage:
    python3 scripts/package_skill.py                 # validate + package to dist/
    python3 scripts/package_skill.py --validate-only # checks only, writes nothing
    python3 scripts/package_skill.py ./dist          # custom output directory
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import stat
import sys
import zipfile
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n", re.S)
SCALAR_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$", re.M)
REF_LINK_RE = re.compile(r"\]\((references/[^)#]+)(?:#[^)]*)?\)")
REQUIRED_META = ("name", "description")
# Every file is required. Adding files in the checkout never expands the package.
WORKBENCH = ("workbench.js", "workbench.css")
REQUIRED = {
    "SKILL.md", "scripts/ledger", "scripts/ledger_tool.py", "scripts/ledger_server.py",
    *("scripts/ledger_core/" + name for name in (
        "__init__.py", "schema.sql", "db.py", "errors.py", "write.py", "backup.py",
        "funds.py", "query.py", "match.py", "statement.py", "domain/__init__.py",
        "domain/sources.py", "adapters/__init__.py", "adapters/commands.py",
    )),
    *("references/" + name + ".md" for name in (
        "analysis", "bookkeeping-rules", "budget", "habits", "history", "html-report",
        "image-batch-import", "ledger-schema", "present", "proactive-review",
        "reconcile-imports", "record", "request", "runtime",
    )),
    *("assets/openui/" + name for name in (*WORKBENCH, "build.json", "THIRD_PARTY_LICENSES.txt")),
}


class ValidationError(Exception):
    pass


def read_frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    match = FRONTMATTER_RE.match(text)
    if not match:
        raise ValidationError("SKILL.md is missing YAML frontmatter (--- ... ---)")
    return dict(SCALAR_RE.findall(match.group(1)))


def load_ignore_patterns(skill_dir=SKILL_DIR) -> list[str]:
    ignore_file = skill_dir / ".skillignore"
    if not ignore_file.exists():
        raise ValidationError(".skillignore is missing; refusing to package runtime data")
    patterns = []
    for raw in ignore_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            patterns.append(line)
    return patterns


def is_ignored(rel_path: str, patterns: list[str]) -> bool:
    parts = rel_path.split("/")
    for raw in patterns:
        pat = raw.rstrip("/")
        if not pat:
            continue
        if rel_path == pat or rel_path.startswith(pat + "/"):
            return True
        # A bare directory name anywhere in the path, e.g. `__pycache__/`.
        if any(seg == pat for seg in parts[:-1]):
            return True
        if any(ch in pat for ch in "*?["):
            if fnmatch.fnmatch(rel_path, pat) or fnmatch.fnmatch(parts[-1], pat):
                return True
            for i in range(1, len(parts)):
                if fnmatch.fnmatch("/".join(parts[:i]), pat):
                    return True
    return False


def _source(root: Path, rel: str) -> Path:
    """Reject linked inputs, including a directory hiding a linked subtree."""
    path = root
    try:
        for part in Path(rel).parts:
            path = path / part
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise ValidationError(f"unsafe package link: {rel}")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValidationError(f"unsafe package file: {rel}")
    except OSError as exc:
        raise ValidationError(f"missing required package file: {rel}") from exc
    return path


def _manifest(skill_dir: Path) -> dict:
    """The source build also describes optional renderers outside this package."""
    try:
        root = skill_dir / "assets/openui"
        manifest = json.loads((root / "build.json").read_text(encoding="utf-8"))
        hashes = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in WORKBENCH}
        for name, digest in hashes.items():
            if manifest["sha256"][name] != digest:
                raise ValueError("stale " + name)
        dependencies = {k: manifest["dependencies"][k] for k in ("react", "react-dom", "scheduler")}
        return {"dependencies": dependencies, "sha256": hashes}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ValidationError("OpenUI assets need rebuilding: " + str(exc)) from exc


def validate(skill_dir: Path) -> tuple[str, list[str]]:
    """Return (skill_name, packaged_relative_paths)."""
    if skill_dir.is_symlink():
        raise ValidationError("unsafe package root link")
    _source(skill_dir, ".skillignore")
    patterns = load_ignore_patterns(skill_dir)
    included = sorted(REQUIRED)
    for rel in included:
        if is_ignored(rel, patterns):
            raise ValidationError("Required runtime file filtered from package: " + rel)
        _source(skill_dir, rel)

    skill_md = skill_dir / "SKILL.md"
    meta = read_frontmatter(skill_md)
    for key in REQUIRED_META:
        value = meta.get(key, "").strip()
        if not value:
            raise ValidationError(f"SKILL.md frontmatter is missing required field: {key}")

    name = meta["name"].strip()
    # Worktree names vary. The distribution's top-level path is fixed.
    if name != "lazy-ledger":
        raise ValidationError("unexpected skill name")

    description = meta["description"].strip()
    if len(description) < 40:
        raise ValidationError("description is too short to trigger reliably")
    if not description.startswith(("This skill", "Maintain", "Use ")):
        # Not fatal: just a nudge that the first words carry the trigger signal.
        print(f"  note: description starts with '{description[:24]}...'; lead with the main verb")

    # Every reference linked from SKILL.md must exist.
    body = skill_md.read_text(encoding="utf-8")
    missing = [ref for ref in REF_LINK_RE.findall(body) if ref not in REQUIRED]
    if missing:
        raise ValidationError("SKILL.md links to missing references: " + ", ".join(missing))

    wrapper = skill_dir / "scripts" / "ledger"
    if not wrapper.stat().st_mode & 0o111:
        raise ValidationError("scripts/ledger is not executable; run: chmod +x scripts/ledger")

    _manifest(skill_dir)
    return name, included


def package(skill_dir: Path, output_dir: Path) -> tuple[Path, list[str]]:
    name, included = validate(skill_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / f"{name}.skill"
    if target.exists() or target.is_symlink():
        raise ValidationError("refusing to replace an existing package target")
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as archive:
        for rel in included:
            if rel == "assets/openui/build.json":
                archive.writestr(f"{name}/{rel}", json.dumps(_manifest(skill_dir), indent=2) + "\n")
            else:
                archive.write(_source(skill_dir, rel), f"{name}/{rel}")
    return target, included


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("-")]
    if len(args) > 1 or any(a.startswith("-") and a != "--validate-only" for a in argv[1:]):
        print("Usage: package_skill.py [--validate-only] [output_dir]")
        return 2
    validate_only = "--validate-only" in argv[1:]
    output_dir = Path(args[0]).resolve() if args else SKILL_DIR / "dist"

    print("Validating skill...")
    try:
        name, included = validate(SKILL_DIR)
    except ValidationError as exc:
        print(f"FAILED: {exc}")
        return 1
    print(f"OK: {name} ({len(included)} files)")

    if validate_only:
        return 0

    try:
        target, included = package(SKILL_DIR, output_dir)
    except ValidationError as exc:
        print(f"FAILED: {exc}")
        return 1
    print(f"Packaged -> {target}")
    for rel in included:
        print(f"  + {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
