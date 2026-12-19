"""Run python3 -B tests/benchmark_round3_reads.py in a checkout containing the PR #3 base.

Each sample starts one Python process and loads the same read-only book once.
The wall time includes startup, loading, calculation and JSON encoding. This
measures business services, not the CLI/HTTP transports or front-end rendering.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
MONTH = "2025-11"
QUERY = {"month": MONTH, "category": "交通", "query": "打车"}
ROUNDS = 7
BASE = "f4c4c6112a4460477e5bf9aef8ef3c50926e7314"


def prepare(path):
    from ledger_core.storage import repository
    book = repository.load(path, create=False)
    if book["git_preference"] != "off" or book["transactions"]:
        raise ValueError("Expected an empty synthetic ledger with history off")
    lines = []
    for i in range(5000):
        key = f"tx{i:04}"
        day = f"2025-{8 + i // 1000:02}-{1 + i % 28:02}"
        category = ("交通", "外食", "购物", "居住", "加油")[i % 5]
        note = "打车" if i % 5 == 0 else "信用卡还款" if i % 127 == 1 else category
        amount = (1000 + i) / 100
        book["transactions"].append({
            "id": key, "type": "expense", "currency": "CNY", "amount": amount,
            "category": category, "merchant": f"店{i % 61}", "note": note,
            "occurred_at": day, "account_id": "acc_bank", "bank_statement_ref": key,
            "source": "import", "created_at": day, "updated_at": day,
            "confidence": 0.4 if i % 71 == 2 else 1,
        })
        lines.append({"line": i + 1, "day": day, "source_id": key, "state": "new", "amount": amount,
                      "account_id": "acc_bank", "type": "expense"})
    book["imports"] = [{"id": "synthetic", "provider": "bank", "file_hash": "synthetic",
                        "coverage": {"start": "2025-08-01", "end": "2025-12-31"}, "count": len(lines),
                        "source_total": 174975, "reconciliation": lines}]
    repository.save(path, book)


def measure(path, version, action):
    if version == "old":
        sys.path[0] = str(path.parent.parent / "base" / "scripts")
    from ledger_core.storage import repository
    from ledger_core.services import analysis, checkup, workbench
    if version == "new":
        from ledger_core.services.round3_reads import execute_read
    start = perf_counter()
    book = repository.load(path, read_only=True, create=False)
    loaded = perf_counter()
    if version == "new":
        params = {"month": MONTH} if action == "checkup" else QUERY
        data = execute_read(action, params, ledger=book, profile=book.profile)
    elif action == "transactions":
        data = workbench.payload(book, {**QUERY, "rows_month": MONTH}, rows_only=True)["transactions"]
    elif action == "summary":
        data = analysis.build_summary(book, SimpleNamespace(**QUERY))
    else:
        data = checkup.checkup(book, month=MONTH)
    end = perf_counter()
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    if action == "transactions":
        signature = [data["total"], [row["id"] for row in data["rows"]]]
    elif action == "summary":
        signature = data["totals"]
    else:
        signature = [data["issue_count"], [(g["code"], g["count"]) for g in data["groups"]]]
    print(json.dumps({"load_ms": (loaded - start) * 1000, "business_ms": (end - loaded) * 1000,
                      "bytes": len(encoded), "signature": signature}))


def fingerprint(folder):
    return {p.relative_to(folder): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in folder.rglob("*") if p.is_file()}


def benchmark(root, versions):
    home, tmp, data = (root / folder for folder in ("home", "tmp", "data"))
    for folder in (home, tmp, data):
        folder.mkdir()
    path = data / "ledger.json"
    env = {"PATH": os.defpath, "HOME": str(home), "TMPDIR": str(tmp), "TZ": "Asia/Shanghai",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "",
           "GIT_TERMINAL_PROMPT": "0", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
           "LAZY_PYTHON": sys.executable, "LAZY_LEDGER_HOME": str(data), "LAZY_LEDGER_FILE": str(path)}

    def run(*args):
        return subprocess.check_output(args, cwd=ROOT, env=env, text=True)

    cli = SCRIPTS / "ledger"
    base = root / "base"
    base.mkdir()
    archive = subprocess.check_output(["git", "archive", BASE, "scripts"], cwd=ROOT, env=env)
    subprocess.run(["tar", "-xf", "-"], cwd=base, env=env, input=archive, check=True)
    if str(path) not in run(cli, "which"):
        raise ValueError("Ledger path was not isolated")
    run(cli, "init", "--git-mode", "off")
    worker = [sys.executable, "-B", Path(__file__).resolve()]
    run(*worker, "_prepare")
    for task in ("analyze", "audit"):
        context = json.loads(run(cli, "context", "--task", task))
        profile = data / "ledger-runtime" / "user-profile.md"
        assert Path(context["profile_path"]) == profile and context["git"]["mode"] == "off"
        assert context["coverage"]["transactions"] == 5000 and context["schema_version"] == 2
        assert hashlib.sha256(profile.read_bytes()).hexdigest() == context["profile_token"]
    before = fingerprint(data)
    print(BASE, platform.system(), platform.machine(), sys.version.split()[0], ROUNDS, "rounds, 1 warmup")
    for action in ("transactions", "summary", "checkup"):
        records = {version: [] for version in versions}
        expected = None
        for turn in range(ROUNDS + 1):
            for version in versions[::1 if turn % 2 else -1]:
                start = perf_counter()
                result = json.loads(run(*worker, "_measure", version, action))
                result["process_ms"] = (perf_counter() - start) * 1000
                signature = result.pop("signature")
                if expected is None:
                    expected = signature
                assert signature == expected, (action, signature, expected)
                if turn:
                    records[version].append(result)
        print(action, expected)
        for version, samples in records.items():
            print(version, {k: round(median(r[k] for r in samples), 3) for k in samples[0]},
                  "requests=1 snapshots=0")
    assert fingerprint(data) == before


if __name__ == "__main__":
    if sys.argv[1:2] in (["_prepare"], ["_measure"]):
        target = Path(os.environ["LAZY_LEDGER_FILE"]).resolve()
        if (target.parent.parent.parent != ROOT or not target.parent.parent.name.startswith(".bench-reads-")
                or target.name != "ledger.json" or target.parent.name != "data"):
            raise ValueError("Only isolated synthetic fixtures are allowed")
        if sys.argv[1] == "_prepare":
            prepare(target)
        else:
            measure(target, *sys.argv[2:])
    else:
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".bench-reads-") as folder:
            benchmark(Path(folder), ["old"] if "--legacy-only" in sys.argv else ["old", "new"])
