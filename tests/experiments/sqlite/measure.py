"""End-to-end measurements and invariant checks. No timing of SQL-only queries."""
import json
import os
import platform
import resource
import shutil
import sqlite3
import subprocess
import sys
from collections import defaultdict
from contextlib import ExitStack, closing
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import lab
import projection
import store
from ledger_core.services import history
from ledger_core.storage import repository

ROUNDS = 5


def request(path, variant, case, context=None, fault=None):
    args = ["context", "--task", lab.TASKS[case]] if context is None else lab.command(case, context)
    record, git = history.record, history.git
    timing = {"git": 0, "snapshots": 0, "snapshot_ms": 0}

    def counted(*args, **kwargs):
        timing["git"] += 1
        return git(*args, **kwargs)

    def timed(*args, **kwargs):
        start = perf_counter()
        result = record(*args, **kwargs)
        timing["snapshot_ms"] += (perf_counter() - start) * 1000
        timing["snapshots"] += 1
        return result

    def interrupt(stage):
        if stage == fault:
            os._exit(73)

    def track(func, key):
        def wrapped(*args, **kwargs):
            start = perf_counter()
            result = func(*args, **kwargs)
            timing[key] = timing.get(key, 0) + (perf_counter() - start) * 1000
            if func.__name__ == "lookup" and result is None:
                raise AssertionError("Expected a valid incremental cache")
            return result
        return wrapped

    with lab.fixed_inputs(case), patch.object(history, "record", timed), patch.object(history, "git", counted), \
            patch.object(store, "checkpoint", interrupt), ExitStack() as stack:
        if path.suffix == ".db":
            for module, name, key in [(store, "store", "store_rows"), (store, "lookup", "stats_ms"),
                                      (store, "cache", "stats_ms"), (projection, "update", "stats_ms")]:
                stack.enter_context(patch.object(module, name, track(getattr(module, name), key)))
        start = perf_counter()
        result = lab.cli(path, args, variant)
        timing["call_ms"] = (perf_counter() - start) * 1000
    return result, timing


def child():
    # No arbitrary path or CLI arguments accepted.
    root = Path.cwd()
    variant, case, ctx, fault = json.load(sys.stdin)
    if (root.parent != lab.HERE or not root.name.startswith(".lab-") or variant not in lab.VARIANTS
            or case not in lab.TASKS or os.environ["LAZY_LEDGER_HOME"] != str(root)):
        raise ValueError("Not a lab process")
    path = Path(os.environ["LAZY_LEDGER_FILE"])
    lab.bind_file(path)
    result, timing = request(path, variant, case, ctx, fault)
    timing["rss_mib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (
        1024 ** 2 if sys.platform == "darwin" else 1024)
    print(json.dumps([result, timing], ensure_ascii=False))


def launch(path, variant, case, ctx=None, fault=None):
    lab.bind_file(path)
    return subprocess.run([sys.executable, "-I", "-B", str(lab.HERE / "lab.py"), "_child"],
                          cwd=os.environ["LAZY_LEDGER_HOME"], text=True, capture_output=True, timeout=90,
                          input=json.dumps([variant, case, ctx, fault]))


def cpu():
    total = 0
    for kind in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN):
        usage = resource.getrusage(kind)
        total += usage.ru_utime + usage.ru_stime
    return total * 1000


def measure(path, variant, case, cold):
    timings = []
    start_cpu = cpu()
    start = perf_counter()
    context = None
    for _ in range(2):
        if cold:
            proc = launch(path, variant, case, context)
            if proc.returncode:
                raise RuntimeError(proc.stderr)
            result, timing = json.loads(proc.stdout)
        else:
            result, timing = request(path, variant, case, context)
        timings.append(timing)
        if context is None:
            context = result
    wall = (perf_counter() - start) * 1000
    used = cpu() - start_cpu
    ctx, action = timings
    costs = dict(wall=wall, process=wall - ctx["call_ms"] - action["call_ms"],
                 context=ctx["call_ms"], business=action["call_ms"] - action["snapshot_ms"],
                 snapshot=action["snapshot_ms"], requests=len(timings), snapshots=action["snapshots"],
                 git=ctx["git"] + action["git"], cpu=used)
    if cold:
        costs["rss"] = max(t["rss_mib"] for t in timings)
    for key in ("store_rows", "stats_ms"):
        if key in action:
            costs[key] = action[key]
    return context, result, costs


def verify(path, case, context, result, costs, original):
    # Path-bound tokens and commit hashes legitimately differ between copies.
    if context["coverage"]["transactions"] != 5000 or context["revision"] != 2:
        raise AssertionError("Not the original fixture")
    context.pop("profile_path")
    write_token = context.pop("write_token", None)
    expected = int(case in ("single", "seven"))
    if costs["snapshots"] != expected:
        raise AssertionError("Unexpected number of snapshots")
    if expected:
        status = result["history"]
        if status["state"] != "recorded" or status["remote_synced"]:
            raise AssertionError("Local snapshot not recorded")
        if history.git(path, "rev-parse", "HEAD").stdout.strip() != status.pop("commit"):
            raise AssertionError("Wrong receipt commit")
        doc = lab.raw(path)
        if json.loads((history.location(path) / "ledger.json").read_text()) != doc:
            raise AssertionError("Git snapshot does not agree with working data")
        evidence = doc["changes"][-1]["evidence"]["input"]
        if evidence.pop("context_token") != write_token:
            raise AssertionError("Lost input evidence")
        if len(doc["transactions"]) != 5000 + (1 if case == "single" else 7) or doc["revision"] != 3:
            raise AssertionError("Wrong batch or revision")
        original = repository.fingerprint(doc)
    return repository.fingerprint([context, result, original])


def disk(path):
    sizes = defaultdict(int)
    for file in path.parent.rglob("*"):
        if file.is_file():
            key = "history" if file.is_relative_to(history.location(path)) else "working"
            sizes[key] += file.stat().st_size
    return dict(sizes)


def maintenance(paths):
    info = {}
    for variant, path in paths.items():
        info[variant] = disk(path)
        if path.suffix != ".db":
            continue
        with closing(store.connect(path)) as db:
            sql = "EXPLAIN QUERY PLAN " + store.FILTER
            info[variant]["plan"] = db.execute(sql, ("2026-10-01", "2026-10-31")).fetchone()[3]
            info[variant]["synchronous"] = db.execute("PRAGMA synchronous").fetchone()[0]
            info[variant]["journal"] = db.execute("PRAGMA journal_mode").fetchone()[0]
            info[variant]["pages"] = db.execute("PRAGMA page_count").fetchone()[0]
        if variant == "stats":
            times = []
            for _ in range(ROUNDS):
                start = perf_counter()
                store.rebuild(path)
                times.append(round(1000 * (perf_counter() - start), 3))
            info[variant]["rebuild_ms"] = times
    return info


def run(source):
    root = source.parent.parent
    original = repository.fingerprint(lab.raw(source))
    paths = {v: lab.make_copy(source, root / v, v) for v in lab.VARIANTS}
    data = {"platform": platform.platform(), "machine": platform.machine(), "python": sys.version,
            "sqlite": sqlite3.sqlite_version, "git": subprocess.check_output(["git", "--version"], text=True).strip(),
            "rounds": ROUNDS, "transactions": 5000, "fixture": original, "storage": maintenance(paths)}
    print(json.dumps(data, ensure_ascii=False), flush=True)
    reference = {}
    samples = defaultdict(list)
    for iteration in range(ROUNDS):
        for cold in (False, True):
            variants = ("json", "split", "stats") if cold else lab.VARIANTS
            for case in lab.TASKS:
                shift = iteration % len(variants)
                for variant in variants[shift:] + variants[:shift]:
                    path = paths[variant]
                    with TemporaryDirectory(dir=root) as scratch:
                        if case in ("single", "seven"):
                            # Already converted pristine copies. No fixture or reset in measured time.
                            shutil.copytree(path.parent, Path(scratch) / "sample")
                            path = Path(scratch) / "sample" / path.name
                        ctx, result, costs = measure(path, variant, case, cold)
                        digest = verify(path, case, ctx, result, costs, original)
                        if reference.setdefault(case, digest) != digest:
                            raise AssertionError(f"Semantic drift in {case}/{variant}/cold={cold}")
                    key = ("cold" if cold else "warm") + "/" + case + "/" + variant
                    samples[key].append({k: round(v, 3) for k, v in costs.items()})
            print(f"round {iteration + 1} {'cold' if cold else 'warm'} complete", file=sys.stderr, flush=True)
    for path in paths.values():
        if repository.fingerprint(lab.raw(path)) != original or history.git(path, "remote").stdout:
            raise AssertionError("Read-only operation changed a baseline or enabled a remote")
    for key, rows in sorted(samples.items()):
        center = {k: median(r[k] for r in rows) for k in rows[0]}
        print(json.dumps(dict(case=key, median=center, trials=rows)))
