"""Measure v5's three concurrent daily summary reads on the loopback service."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from datetime import date, timedelta
from http.client import HTTPConnection
from io import StringIO
import json
from math import ceil
from pathlib import Path
import sys
import tempfile
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT)]
import ledger_server
from ledger_core import db, query
from tools.benchmark_v2 import seed_database


def measure(path, trials=20):
    start = date(2032, 11, 1)
    days = [dict(view="summary", start=str(start + timedelta(days=n)), end=str(start + timedelta(days=n + 1)))
            for n in range(30)]
    with redirect_stdout(StringIO()):
        server = ledger_server.run_server(path, port=0, block=False)

    def fetch(filters):
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as http:
            http.request("GET", "/api/query?view=summary&start={start}&end={end}".format(**filters))
            response = http.getresponse()
            data = json.loads(response.read())
            assert response.status == 200 and data["revision"] == 1
            return data["data"]

    def time_case(fn):
        values = []
        for _ in range(trials + 1):
            begin = perf_counter_ns()
            results = fn()
            values.append((perf_counter_ns() - begin) / 1e6)
            assert sum(r["count"] for r in results) == 1000
            assert sum(r["totals"]["expense"] for r in results) == expected
        values = sorted(values[1:])
        return {f"p{q}_ms": round(values[ceil(q * trials / 100) - 1], 3) for q in (50, 95)}

    try:
        with closing(db.connect(path, readonly=True)) as conn, ThreadPoolExecutor(3) as pool:
            month = dict(view="summary", start="2032-11-01", end="2032-12-01")
            expected = query.query(conn, month)["data"]["totals"]["expense"]
            return dict(samples=trials, rows=5000,
                        monthly_http=time_case(lambda: [fetch(month)]),
                        thirty_days_one_connection=time_case(lambda: [query.query(conn, d)["data"] for d in days]),
                        thirty_days_http=time_case(lambda: list(pool.map(fetch, days))))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("Supply an absolute temporary parent directory")
    with tempfile.TemporaryDirectory(dir=sys.argv[1]) as root:
        path = Path(root).resolve() / "days.sqlite"
        seed_database(path, 5000)
        print(json.dumps(measure(path)))
