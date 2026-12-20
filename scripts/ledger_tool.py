#!/usr/bin/env python3
"""Local SQLite CLI. Body data never chooses a file or capability."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
import stat
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from ledger_core.adapters import commands


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        commands.reject()


def build_parser():
    parser = Parser(description="Lazy Ledger · local SQLite")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "query", "sql", "parse", "write", "serve", "backup", "restore"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--db", required=name in ("init", "restore"),
                         help="explicit private scratch path, otherwise use the book beside this skill")
        if name in ("write", "parse", "sql", "restore"):
            cmd.add_argument("--stdin", required=True, action="store_true")
        if name == "init":
            cmd.add_argument("--book-id", required=True)
        elif name == "query":
            cmd.add_argument("--view", choices=commands.VIEWS, required=True)
            cmd.add_argument("--report", help="save a .json file under the fixed reports directory")
            for key in commands.FILTERS:
                cmd.add_argument("--" + key.replace("_", "-"))
        elif name == "sql":
            cmd.add_argument("--with-revision", action="store_true", help="include the snapshot revision with rows")
        elif name == "write":
            cmd.add_argument("--direct", action="store_true", help="local single step, mode=direct only")
        elif name == "parse":
            cmd.add_argument("--provider", required=True)
            cmd.add_argument("--issuer", help="explicit issuing institution key")
            cmd.add_argument("--account-id")
            cmd.add_argument("--accounts", help="JSON object mapping statement accounts to IDs")
            cmd.add_argument("--source-tz")
            cmd.add_argument("--format", choices=("csv", "tsv"), required=True)
        elif name == "serve":
            cmd.add_argument("--port", type=int, default=8765)
    sub.add_parser("which").set_defaults(db=None)
    return parser


def output_dir(path, name):
    directory = path.parent / name
    try:
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                commands.reject("unsafe_path")
    except OSError:
        commands.reject("unsafe_path")
    return directory


def execute(args, stdin):
    name = args.command
    path = commands.isolated_db(args.db, new=name in ("init", "restore"))
    if name == "which":
        meta, = commands.read_sql(path, """
            SELECT book_id, currency, tz, COALESCE((SELECT MAX(revision) FROM operations), 0) AS revision
            FROM meta
        """)
        return dict(meta, db=str(path), skill_dir=str(commands.SKILL_DIR), python=sys.executable)
    if name == "query":
        filters = {k: v for k, v in vars(args).items() if k in ("view", *commands.FILTERS) and v is not None}
        result = commands.query_request(path, filters)
        if args.report is not None:
            from ledger_core import backup
            # JSON may contain verbatim transaction markup. Never publish it as a page.
            if (Path(args.report).suffix.lower() != ".json" or args.report.startswith(".")
                    or any(c in args.report for c in "/\\:\0")):
                commands.reject("unsafe_path")
            content = json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n"
            backup.write_report(output_dir(path, "reports"), args.report, content)
        return result
    if name == "serve":
        from ledger_server import run_server
        run_server(path, port=args.port)
        return
    if name == "init":
        from ledger_core import db
        return {"book_id": args.book_id, "revision": db.initialize(path, book_id=args.book_id)}
    if name == "backup":
        from ledger_core import backup, db
        with closing(db.connect(path, readonly=True)) as conn:
            result = backup.backup(conn, output_dir(path, "backups"))
        return {"backup": Path(result).name}
    if name == "restore":
        from ledger_core import backup
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory(dir=path.parent) as folder:
            source = Path(folder) / "backup.json"
            with source.open("xb") as output:
                shutil.copyfileobj(stdin, output)
            backup.restore(source, path)
        return {"restored": True}
    raw = stdin.read(commands.MAX_BODY_BYTES + 1)
    if len(raw) > commands.MAX_BODY_BYTES:
        commands.reject()
    if name == "write":
        return commands.write_request(path, commands.decode(raw), direct=args.direct)
    if name == "parse":
        options = {k: v for k, v in vars(args).items() if k in ("issuer", "source_tz", "account_id") and v is not None}
        if args.accounts is not None:
            options["accounts"] = commands.decode(args.accounts.encode())
        return commands.parse_request(path, raw, provider=args.provider, format=args.format, options=options or None)
    if name == "sql":
        return commands.read_sql(path, raw.decode("utf-8"), with_revision=args.with_revision)
    commands.reject()


def main(argv=None):
    try:
        result = execute(build_parser().parse_args(argv), sys.stdin.buffer)
        if result is None:
            return 0
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except Exception as error:
        print(json.dumps(commands.failure(error), ensure_ascii=False), file=sys.stderr)
        return 2
    return 2 if isinstance(result, dict) and result.get("conflicts") else 0


if __name__ == "__main__":
    sys.exit(main())
