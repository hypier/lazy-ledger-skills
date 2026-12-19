"""Synthetic pinned v2 business.execute benchmark. Never accepts an existing ledger."""
import argparse
import json
import math
import os
from pathlib import Path
import platform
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


def driver(action, paths, size):
    def offline(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
            raise RuntimeError("offline only")

    sys.addaudithook(offline)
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


def measure(root, scripts, size, trials):
    import shutil
    env = dict(PATH=os.environ["PATH"], HOME=str(root), TMPDIR=str(root), TZ="Asia/Shanghai",
               XDG_CONFIG_HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ALLOW_PROTOCOL="", LAZY_LEDGER_HOME=str(root))
    code = ("import runpy,sys;sys.path.insert(0,sys.argv[1]);"
            "m=runpy.run_path(sys.argv[2]);m['driver'](sys.argv[3],sys.argv[5:],int(sys.argv[4]))")

    def invoke(action, files):
        return subprocess.check_output([sys.executable, "-I", "-B", "-c", code, str(scripts),
                                        str(Path(__file__).resolve()), action, str(size), *files],
                                       cwd=root, env=env)

    seed = root / "seed"
    seed.mkdir()
    invoke("seed", [seed / "sample.json"])
    result = {}
    for action in ("summary", "record"):
        for mode in ("cold_process", "resident"):
            paths = []
            for i in range(trials + 1):
                paths.append(shutil.copytree(seed, root / f"{action}-{mode}-{i}") / "sample.json")
            if mode == "resident":
                values = json.loads(invoke(action, paths))[1:]  # discard warm-up
            else:
                values = []
                for p in paths[1:]:
                    start = perf_counter_ns()
                    invoke(action, [p])
                    values.append((perf_counter_ns() - start) / 1e6)
            for p in paths[1:]:
                if len(json.loads(p.read_bytes())["transactions"]) != size + int(action == "record"):
                    raise RuntimeError("wrong persisted count")
            values.sort()
            result[f"{action}_{mode}"] = {
                f"p{p}_ms": round(values[math.ceil(p * trials / 100) - 1], 3) for p in (50, 95)}
    return dict(baseline=BASE, rows=size, month=MONTH, matches=size // 5, trials_per_case=trials,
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
        print(json.dumps(measure(Path(tmp), scripts, args.size, args.trials)))


if __name__ == "__main__":
    main()
