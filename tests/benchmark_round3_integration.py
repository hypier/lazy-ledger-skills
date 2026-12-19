"""Run from the integration checkout. Emit JSONL for one synthetic, split 5,000-row ledger."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

from benchmark_round3_api import ITEMS
from benchmark_round3_reads import BASE, MONTH, ROOT, SCRIPTS, fingerprint, prepare
from ledger_core.services import continuations, history, profile
from ledger_core.storage import change_history

ROUNDS = 5
# Cold interpreter and imports precede main. The same timer surrounds the
# portable snapshot writer in both synchronous paths. A queued worker runs
# outside the foreground process, so only its completion delay is observable.
DRIVER = """
import ledger_tool, json, resource, sys, time
from ledger_core.services import history
original = history._record
snapshot = 0
def timed(*args, **kwargs):
    global snapshot
    start = time.perf_counter()
    result = original(*args, **kwargs)
    snapshot += time.perf_counter() - start
    return result
history._record = timed
start = time.perf_counter()
ledger_tool.main()
elapsed = time.perf_counter() - start
rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(json.dumps([elapsed, snapshot, rss]), file=sys.stderr)
"""


def cli(env, *args):
    return subprocess.check_output([SCRIPTS / "ledger", *args], env=env, text=True)


def bind(env, path):
    assert path.resolve().is_relative_to(Path(env["HOME"]).parent)
    assert profile.runtime_dir(path).parent == path.parent
    return {**env, "LAZY_LEDGER_HOME": str(path.parent), "LAZY_LEDGER_FILE": str(path)}


def trial(env, path, scripts, case, mode):
    env = bind(env, path)
    calls = []

    def call(*args):
        cmd = [sys.executable, "-B", "-c", DRIVER, *args, "--ledger", str(path)]
        start = time.perf_counter()
        proc = subprocess.run(cmd, cwd=scripts, env=env, capture_output=True, timeout=60)
        wall = time.perf_counter() - start
        if proc.returncode:
            raise RuntimeError(proc.stderr.decode())
        elapsed, snapshot, rss = json.loads(proc.stderr.splitlines()[-1])
        calls.append((wall, elapsed, snapshot, rss, len(proc.stdout)))
        return json.loads(proc.stdout)

    count = {"one": 1, "seven": 7}.get(case)
    legacy = scripts != SCRIPTS or case == "full"
    if legacy:
        task = "record" if count else "audit" if case == "checkup" else "analyze"
        ctx = call("context", "--task", task)
        assert ctx["coverage"]["transactions"] == 5000
    if count:
        items = ITEMS[:count]
        original = "，".join(str(x["note"]) + str(x["amount"]) for x in items)
        if legacy:
            result = call("record", "--json", "--original", original, "--operation-id", "test",
                          "--items", json.dumps(items), "--expected-revision", str(ctx["revision"]),
                          "--context-token", ctx["write_token"], *(["--background-history"] if mode == "queue" else []))
        else:
            result = call("request", "--input", json.dumps(dict(action="record", items=items, original=original,
                          operation_id="test", background_history=mode == "queue")))
    elif legacy:
        filters = ["--category", "交通", "--query", "打车"]
        args = {"transactions": ["list", "--limit", "25", *filters], "full": ["summary", *filters],
                "summary": ["summary", *filters], "checkup": ["checkup"]}
        result = call(*args[case], "--month", MONTH, "--json")
    else:
        params = {} if case == "checkup" else dict(category="交通", keyword="打车")
        result = call("request", "--input", json.dumps(dict(action=case, month=MONTH, **params)))

    tail = 0
    if mode == "queue":
        start = time.perf_counter()
        while history.pending(path):
            if time.perf_counter() - start > 60:
                raise TimeoutError("Local snapshot did not finish")
            time.sleep(.005)
        tail = time.perf_counter() - start
    if count:
        assert result["count"] == count and result["operation_id"] == "test"
        assert result["history"]["state"] == {"off": "disabled", "sync": "recorded", "queue": "queued"}[mode]
        saved = change_history.read(path)
        assert len(saved["transactions"]) == 5000 + count
        assert saved["revision"] == result["revision"] and saved["changes"][-1]["id"] == "test"
        if mode != "off":
            assert not history.pending(path) and not history.git(path, "remote").stdout
            assert json.loads(history.git(path, "show", "HEAD:ledger.json").stdout) == saved
            for name in ("runtime.json", "user-profile.md"):
                assert history.git(path, "show", "HEAD:" + name).stdout == (profile.runtime_dir(path) / name).read_text()
        ids = {r["id"] for r in result["added"]}
        added = [r for r in saved["transactions"] if r["id"] in ids]
        totals = continuations.batch_totals(saved, added)
        if not legacy:
            assert result["batch_totals"] == totals
        signature = [totals, [(r["type"], r["amount"], r.get("account_id"),
                               r.get("to_account_id")) for r in result["added"]]]
    elif case == "transactions":
        rows = result["transactions" if legacy else "rows"]
        assert result["total"] == 200 and len(rows) == 25
        signature = [result["total"], [r["occurred_at"][:10] for r in rows]]
    elif case == "checkup":
        signature = [result["issue_count"], [(g["code"], g["count"]) for g in result["groups"]]]
    else:
        assert result["totals"]["expense"] == 8995 and ("insights" in result) == legacy
        signature = result["totals"]
    wall, elapsed, snapshot, _, size = map(sum, zip(*calls))
    context = calls[0][1] if legacy else 0
    return signature, dict(requests=len(calls), process_ms=1000 * (wall - elapsed), context_ms=context * 1000,
                           business_ms=1000 * (elapsed - snapshot - context), sync_snapshot_ms=snapshot * 1000,
                           receipt_ms=wall * 1000, tail_ms=tail * 1000, total_ms=(wall + tail) * 1000,
                           snapshots=int(mode != "off"), last_bytes=calls[-1][-1], all_bytes=size,
                           rss_mib=max(c[3] for c in calls) / (1048576 if sys.platform == "darwin" else 1024))


def run(root):
    for name in ("home", "tmp", "seed", "before"):
        (root / name).mkdir()
    env = dict(HOME=str(root / "home"), TMPDIR=str(root / "tmp"), PATH=os.environ["PATH"], TZ="Asia/Shanghai",
               LANG="en_US.UTF-8", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", LAZY_PYTHON=sys.executable,
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
               GIT_ALLOW_PROTOCOL="", GIT_CEILING_DIRECTORIES=str(root))
    os.environ.clear()
    os.environ.update(env)
    archive = subprocess.check_output(["git", "archive", BASE, "scripts", "assets", "references"], cwd=ROOT)
    subprocess.run(["tar", "-xf", "-"], input=archive, cwd=root / "before", check=True)
    versions = {"before": root / "before/scripts", "after": SCRIPTS}
    seed = root / "seed/ledger.json"
    local = root / "local/ledger.json"
    setup = bind(env, seed)
    assert str(seed) in cli(setup, "which")
    cli(setup, "init", "--git-mode", "off")
    profile_file = profile.profile_path(seed)
    assert Path(json.loads(cli(setup, "context", "--task", "record"))["profile_path"]) == profile_file
    assert "lazy-ledger-profile:start" in profile_file.read_text()
    prepare(seed)
    cli(setup, "history", "split-local")
    shutil.copytree(seed.parent, local.parent)
    cli(bind(env, local), "history", "configure", "--mode", "local")
    assert not history.git(local, "remote").stdout and not history.pending(local)
    for path in (seed, local):
        for task in ("record", "analyze", "audit"):
            ctx = json.loads(cli(bind(env, path), "context", "--task", task))
            assert ctx["git"]["mode"] == ("off" if path == seed else "local") and ctx["git"]["sync"] == "manual"
            assert ctx["coverage"]["transactions"] == 5000 and ctx["schema_version"] == 2
            assert ctx["profile_token"] == hashlib.sha256(profile.profile_path(path).read_bytes()).hexdigest()
    print(json.dumps(dict(base=BASE, platform=platform.platform(), python=sys.version, rounds=ROUNDS,
                          git=subprocess.check_output(["git", "--version"], text=True).strip(),
                          rows=5000, bytes=seed.stat().st_size, sha256=hashlib.sha256(seed.read_bytes()).hexdigest())))
    for case in ("one", "seven", "transactions", "summary", "full", "checkup"):
        expected = None
        for mode in (("off", "sync", "queue") if case in ("one", "seven") else ("off",)):
            source = seed if mode == "off" else local
            before = fingerprint(source.parent)
            samples = {version: [] for version in versions}
            for turn in range(ROUNDS):
                for version in list(versions)[::1 if turn % 2 == 0 else -1]:
                    with tempfile.TemporaryDirectory(dir=root) as tmp:
                        path = source
                        if case in ("one", "seven"):
                            path = Path(shutil.copytree(source.parent, Path(tmp) / "sample")) / source.name
                        signature, values = trial(env, path, versions[version], case, mode)
                        if expected is None:
                            expected = signature
                        assert signature == expected, (case, signature, expected)
                        samples[version].append({k: round(v, 3) for k, v in values.items()})
            assert before == fingerprint(source.parent)
            for version, rows in samples.items():
                center = {key: median(row[key] for row in rows) for key in rows[0]}
                print(json.dumps(dict(case=case, mode=mode, version=version, median=center, trials=rows,
                                      signature=expected), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve())
