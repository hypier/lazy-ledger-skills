"""Compare two CLI workflows on fresh copies of one synthetic local-Git book."""
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
ITEMS = [
    dict(date="2026-12-18", type="expense", amount=36, note="打车", category="交通", method="cash"),
    dict(date="2026-12-18", type="income", amount=650, note="稿费", account="acc_bank"),
    dict(date="2026-12-17", type="expense", amount=12, note="早餐", category="餐饮", method="wechat"),
    dict(date="2026-12-18", type="transfer", amount=100, note="还信用卡", account="acc_bank", to_account="acc_credit"),
    dict(date="2026-12-18", type="expense", amount=18, note="咖啡", category="咖啡茶饮", method="alipay"),
    dict(date="2026-12-17", type="expense", amount=97, note="垫付", advance="open", account="acc_cash"),
    dict(date="2026-12-18", type="refund", amount=8, note="退货", account="acc_bank"),
]
# Measure Python launch/import + IPC/exit separately from main (including
# argument parsing and JSON output). Neither path includes a shell wrapper.
DRIVER = """
import ledger_tool, sys, time
start = time.perf_counter()
ledger_tool.main()
print(time.perf_counter() - start, file=sys.stderr)
"""


def sample(scripts, book, items, old):
    from ledger_core.services import history
    from ledger_core.storage import change_history

    timings = []
    def call(*args):
        start = time.perf_counter()
        result = subprocess.run([sys.executable, "-B", "-c", DRIVER, *args, "--ledger", str(book)],
                                cwd=scripts, capture_output=True, text=True, timeout=60)
        elapsed = time.perf_counter() - start
        if result.returncode:
            raise RuntimeError(result.stderr)
        business = float(result.stderr.splitlines()[-1])
        timings.append((elapsed - business, business, elapsed))
        return json.loads(result.stdout), len(result.stdout.encode())

    os.environ["LAZY_LEDGER_FILE"] = str(book)
    original = "，".join(f"{row['note']}{row['amount']}" for row in items)
    if old:
        ctx, _ = call("context", "--task", "record")
        receipt, size = call("record", "--json", "--background-history", "--original", original,
                             "--operation-id", "test", "--items", json.dumps(items),
                             "--expected-revision", str(ctx["revision"]), "--context-token", ctx["write_token"])
    else:
        receipt, size = call("request", "--input", json.dumps(dict(action="record", items=items,
                             original=original, operation_id="test", background_history=True)))
    assert receipt["count"] == len(items) and receipt["history"]["state"] == "queued"
    start = time.perf_counter()
    while history.pending(book):
        if time.perf_counter() - start > 60:
            raise TimeoutError("snapshot still pending")
        time.sleep(.005)
    tail = time.perf_counter() - start
    saved = json.loads(history.git(book, "show", "HEAD:ledger.json").stdout)
    assert saved == change_history.read(book) and len(saved["transactions"]) == 5000 + len(items)
    assert saved["revision"] == receipt["revision"] and saved["changes"][-1]["id"] == "test"
    launch, business, wall = map(sum, zip(*timings))
    return dict(requests=len(timings), process_ms=launch * 1000, business_ms=business * 1000,
                receipt_ms=wall * 1000, snapshot_tail_ms=tail * 1000, total_ms=(wall + tail) * 1000, bytes=size)


def main(baseline):
    before = Path(baseline).resolve() / "scripts"
    sys.path.insert(0, str(before))
    from ledger_core.services import history, profile
    from ledger_core.storage import repository, change_history
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        seed = root / "seed" / "book.json"
        os.environ.update(HOME=tmp, LAZY_LEDGER_FILE=str(seed), LAZY_LEDGER_HOME=tmp,
                          GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
                          GIT_CEILING_DIRECTORIES=str(root), GIT_ALLOW_PROTOCOL="file", PYTHONDONTWRITEBYTECODE="1")
        assert profile.runtime_dir(seed).parent == seed.parent and history.settings(seed)["mode"] == "off"
        history.configure(seed, "local")
        ledger = repository.load(seed)
        ledger["git_preference"] = "local"
        ledger["preferences"]["habits_seeded"] = True
        ledger["transactions"] = [
            dict(id=f"tx_sample_{i}", type="expense", amount=(i + 1) / 100, currency="CNY",
                 occurred_at=f"2026-{1 + i % 11:02d}-{1 + i % 28:02d}T12:00:00+08:00", note=f"sample{i}",
                 category="餐饮", account_id="acc_cash", account="现金", source="manual", tags=[])
            for i in range(5000)]
        ledger["transactions"].sort(key=lambda row: row["occurred_at"], reverse=True)
        repository.save(seed, ledger)
        change_history.split(seed)
        assert not history.git(seed, "remote").stdout and not history.pending(seed)
        for count in (1, 7):
            results = {True: [], False: []}
            for trial in range(5):
                for old in ((True, False) if trial % 2 == 0 else (False, True)):
                    with tempfile.TemporaryDirectory(dir=root) as case:
                        path = Path(shutil.copytree(seed.parent, Path(case) / "book")) / seed.name
                        r = sample(before if old else ROOT / "scripts", path, ITEMS[:count], old)
                        results[old].append(r)
                        print(count, "before" if old else "after", trial, json.dumps(r), flush=True)
            for old, rows in results.items():
                print("median", count, "before" if old else "after",
                      {key: round(median(row[key] for row in rows), 1) for key in rows[0]}, flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
