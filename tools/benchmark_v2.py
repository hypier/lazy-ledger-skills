"""Compare pinned v2 business.execute and SQLite on identical synthetic data. Never accepts an existing ledger."""
import argparse
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tempfile
from time import perf_counter_ns

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.v2_baseline import BASE, frozen_scripts

MONTH = "2032-11"


def rows(count):
    """Shared deterministic workload for integration. 5 months, one account."""
    for i in range(count):
        yield dict(id=f"synthetic_{i}", type="expense", currency="CNY", amount=(101 + i % 900) / 100,
                   occurred_at=f"2032-{7+i%5:02d}-{1+i%28:02d}T09:01:03+08:00",
                   account_id="acc_bank", account="银行卡", category="外食", source="manual",
                   merchant=f"sample-{i%61}", tags=[])


def request(action):
    if action == "summary":
        return {"month": MONTH}
    return dict(operation_id="synthetic_add", original="sample", background_history=False,
                items=[dict(type="expense", amount="3.17", account="acc_bank", category="外食",
                            date="2032-12-01", note="sample")])


def seed_database(path, size):
    from ledger_core import match, write
    zone = "Asia/Shanghai"
    tables = dict(meta=[dict(singleton=1, schema_version=1, book_id="synthetic", currency="CNY",
                             tz=zone, default_account_id="acc_bank", settings={})],
                  accounts=[dict(id="acc_bank", type="bank", name="银行卡", role="household", owner_id=None,
                                 recon_group=None, opening_cents=0, opening_confirmed=1, archived=0)],
                  transactions=[], allocations=[])
    for row in rows(size):
        tx = match.normalize(dict(kind=row["type"], amount=f"{row['amount']:.2f}",
                                  occurred_at=row["occurred_at"]), tz=zone)
        del tx["allocations"], tx["refs"]
        tables["transactions"].append(dict(tx, id=row["id"], account_id=row["account_id"], to_account_id=None,
            category=row["category"], merchant=row["merchant"], source=row["source"], day_order=None,
            original_id=None, channel=None, work_source=None, note=None, excluded_from_totals=0))
        tables["allocations"].append(dict(tx_id=row["id"], part="1", kind="expense", cents=tx["cents"],
            member_id=None, parent_tx=None, parent_part=None, recognized_on=None))
    write.load_initial(path, tables, receipt={})


def sqlite_driver(action, paths, size):
    from contextlib import closing
    from ledger_core import db, query, write
    if action == "seed":
        seed_database(paths[0], size)
        return
    timings = []
    for path in paths:
        record = action == "record"
        if record:
            params = dict(op_id="synthetic_add", action="record", expected_revision=1, mode="direct",
                          book_id="synthetic", items=[dict(kind="expense", amount="3.17", category="外食",
                          occurred_at="2032-12-01", date_only=True, account_id="acc_bank", note="sample")])
        else:
            params = dict(view="summary", start=MONTH + "-01", end="2032-12-01")
        start = perf_counter_ns()
        with closing(db.connect(path, readonly=not record)) as conn:
            data = (write.write(params, False, conn=conn, allow_direct=True) if record
                    else query.query(conn, params))
            json.dumps(data, ensure_ascii=False, allow_nan=False)
        timings.append((perf_counter_ns() - start) / 1e6)
        if record:
            if not data["saved"] or len(data["rows"]) != 1:
                raise RuntimeError("write failed")
        elif data["data"]["count"] != size // 5:
            raise RuntimeError("wrong period")
    print(json.dumps(timings))


def driver(action, paths, size, engine):
    def offline(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
            raise RuntimeError("offline only")

    sys.addaudithook(offline)
    if engine == "sqlite":
        return sqlite_driver(action, paths, size)
    from ledger_core.services import business, history
    from ledger_core.storage import repository
    if action == "seed":
        book = repository.load(paths[0])
        book["git_preference"] = "off"
        book["preferences"]["habits_seeded"] = True
        book["transactions"] = list(rows(size))
        repository.save(paths[0], book)
        return
    timings = []
    for path in paths:
        if history.settings(path)["mode"] != "off":
            raise RuntimeError("history")
        params = request(action)
        start = perf_counter_ns()
        data = business.execute(path, action, params)
        json.dumps(data, ensure_ascii=False, allow_nan=False)
        timings.append((perf_counter_ns() - start) / 1e6)
        if action == "record":
            if data["count"] != 1 or len(data["added"]) != 1:
                raise RuntimeError("write failed")
        elif data["count"] != size // 5:
            raise RuntimeError("wrong period")
    print(json.dumps(timings))


def measure(root, scripts, size, trials, engine):
    root.mkdir()
    import shutil
    env = dict(PATH=os.environ["PATH"], HOME=str(root), TMPDIR=str(root), TZ="Asia/Shanghai",
               XDG_CONFIG_HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ALLOW_PROTOCOL="", LAZY_LEDGER_HOME=str(root))
    code = ("import runpy,sys;sys.path.insert(0,sys.argv[1]);"
            "m=runpy.run_path(sys.argv[2]);m['driver'](sys.argv[3],sys.argv[6:],int(sys.argv[4]),sys.argv[5])")

    def invoke(action, files):
        return subprocess.check_output([sys.executable, "-I", "-B", "-c", code, str(scripts),
                                        str(Path(__file__).resolve()), action, str(size), engine, *files],
                                       cwd=root, env=env)

    seed = root / "seed"
    seed.mkdir()
    name = "sample.json" if engine == "v2" else "sample.db"
    invoke("seed", [seed / name])
    if engine == "sqlite":
        # Persistent-WAL builds can retain an empty log on clean close.
        wal = seed / (name + "-wal")
        files = set(seed.iterdir())
        if files != {seed / name} and not (files == {seed / name, wal} and wal.stat().st_size == 0):
            raise RuntimeError("seed must be closed and checkpointed")
    result = {}
    for action in ("summary", "record"):
        for mode in ("cold_process", "resident"):
            paths = []
            for i in range(trials + 1):
                paths.append(shutil.copytree(seed, root / f"{action}-{mode}-{i}") / name)
            if mode == "resident":
                values = json.loads(invoke(action, paths))[1:]  # discard warm-up
            else:
                values = []
                for p in paths[1:]:
                    start = perf_counter_ns()
                    invoke(action, [p])
                    values.append((perf_counter_ns() - start) / 1e6)
            for p in paths[1:]:
                if engine == "v2":
                    count = len(json.loads(p.read_bytes())["transactions"])
                else:
                    from contextlib import closing
                    with closing(sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)) as conn:
                        count = conn.execute("SELECT count(*) FROM transactions").fetchone()[0]
                if count != size + int(action == "record"):
                    raise RuntimeError("wrong persisted count")
            values.sort()
            result[f"{action}_{mode}"] = {
                f"p{p}_ms": round(values[math.ceil(p * trials / 100) - 1], 3) for p in (50, 95)}
    return dict(engine=engine, baseline=BASE, rows=size, month=MONTH, matches=size // 5, trials_per_case=trials,
                platform=[platform.system(), platform.release(), platform.machine(), platform.python_version()],
                history="off", timings=result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--size", type=int, default=5000)
    parser.add_argument("--trials", type=int, default=20)
    args = parser.parse_args()
    if not args.scratch.is_absolute() or args.scratch.resolve() != args.scratch or args.size < 5 or args.trials < 1:
        parser.error("provide a dedicated absolute scratch directory, size >=5 and trials >=1")
    with tempfile.TemporaryDirectory(dir=args.scratch) as tmp, frozen_scripts(tmp) as scripts:
        for engine, source in (("v2", scripts), ("sqlite", Path(__file__).resolve().parents[1] / "scripts")):
            print(json.dumps(measure(Path(tmp) / engine, source, args.size, args.trials, engine)), flush=True)


if __name__ == "__main__":
    main()
