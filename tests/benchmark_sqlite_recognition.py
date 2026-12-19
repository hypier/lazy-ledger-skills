"""Isolated cross-month recognition probe. Supply an explicit temporary parent directory."""

from contextlib import closing
from pathlib import Path
import json
import math
import platform
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ledger_core import db, query, write

FILTERS = dict(view="summary", start="2032-12-01", end="2033-01-01")


def seed(path, count):
    # One row recognized in December among November disbursements.
    tables = {
        "meta": [dict(singleton=1, schema_version=db.SCHEMA_VERSION, book_id="probe", currency="CNY",
                      tz="Asia/Shanghai", settings={}, default_account_id=None)],
        "accounts": [dict(id="H", name="H", type="cash", role="household", opening_cents=0,
                          opening_confirmed=1, owner_id=None, recon_group=None, archived=0)],
        "transactions": [], "allocations": [],
    }
    for n in range(count):
        tables["transactions"].append(dict(id=str(n), kind="expense", cents=100, account_id="H",
                                           to_account_id=None, day="2032-11-01", at_us=None, precision=-2,
                                           day_order=None, source="probe", channel=None, work_source=None,
                                           merchant=None, category=None, note=None, original_id=None,
                                           excluded_from_totals=0))
        tables["allocations"].append(dict(tx_id=str(n), part="loss", kind="expense", cents=100,
                                          recognized_on="2032-12-01" if not n else None,
                                          parent_tx=None, parent_part=None, member_id=None))
    write.load_initial(path, tables, receipt={"count": count})


def read(conn):
    result = query.query(conn, FILTERS)
    assert result["revision"] == 1 and result["data"]["totals"]["expense"] == 100


def profile(path, samples):
    def timing(fn):
        times = []
        for _ in range(samples):
            start = time.perf_counter_ns()
            fn()
            times.append((time.perf_counter_ns() - start) / 1e6)
        times.sort()
        return {f"p{p}": round(times[math.ceil(p * samples / 100) - 1], 3) for p in (50, 95)}

    def fresh():
        with closing(db.connect(path, readonly=True)) as conn:
            read(conn)

    with closing(db.connect(path, readonly=True)) as conn:
        statements = []
        conn.set_trace_callback(statements.append)
        read(conn)
        conn.set_trace_callback(None)
        sql, = (s for s in statements if "UNION ALL" in s)
        plan = [r["detail"] for r in conn.execute("EXPLAIN QUERY PLAN " + sql)]
        ticks = 0

        def progress():
            nonlocal ticks
            ticks += 1
            return 0

        conn.set_progress_handler(progress, 100)
        read(conn)
        conn.set_progress_handler(None, 0)
        return dict(plan=plan, approx_vm_steps=100 * ticks, samples=samples,
                    warm_ms=timing(lambda: read(conn)), reopen_ms=timing(fresh))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("Supply an absolute temporary parent directory")
    print(platform.machine(), platform.python_version(), sqlite3.sqlite_version)
    with tempfile.TemporaryDirectory(dir=sys.argv[1]) as root:
        for size in (1000, 10000):
            db_path = Path(root).resolve() / f"{size}.sqlite"
            seed(db_path, size)
            print(json.dumps(dict(rows=size, **profile(db_path, 40))))
