"""Exercise the real SQLite runtimes in different processes on one disposable file.

Set LEDGER_TEST_WRITER to an explicit second Python executable for a cross-build run.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
import select
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from ledger_core import db, query, write
from ledger_core.adapters import commands


def inspect_files(path):
    # Never open/close a separate fd on a SQLite file in a process holding
    # SQLite byte-range locks. Use an independent observer for checksums.
    result = {}
    for name in path.parent.iterdir():
        info = name.stat()
        data = name.read_bytes()
        result[name.name] = [info.st_ino, info.st_size, info.st_mtime_ns, sha256(data).hexdigest()]
        if name.name.endswith("-shm"):
            # WalCkptInfo.aReadMark[1..4] may be claimed by SQLite readers.
            result[name.name].append(sha256(data[:104] + data[120:]).hexdigest())
    return result


def writer(path):
    conn = None
    for line in sys.stdin:
        action = line.strip()
        if action == "init":
            db.initialize(path, book_id="demo")
        elif action == "open":
            conn = db.connect(path)
            assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2
        elif action == "record":
            revision = db.revision(conn)
            item = dict(kind="expense", amount=f"3.{17 + revision}", occurred_at="2032-03-07", date_only=True)
            req = dict(mode="direct", action="record", items=[item], op_id=str(revision),
                       expected_revision=revision, book_id="demo")
            receipt = write.write(req, False, conn=conn, allow_direct=True)
            assert receipt["saved"] and receipt["revision"] == revision + 1, receipt
        elif action == "pending":
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE transactions SET cents=999")
            assert conn.execute("SELECT min(cents) FROM transactions").fetchone()[0] == 999
        elif action == "rollback":
            conn.rollback()
        elif action == "checkpoint":
            assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        elif action == "close":
            conn.close()
            conn = None
        else:
            raise AssertionError(action)
        print(action, flush=True)
    if conn is not None:
        conn.close()


class DirectRead(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "sample ?#.db"
        peer = os.environ.get("LEDGER_TEST_WRITER", sys.executable)
        self.assertTrue(Path(peer).is_absolute())
        self.peer = subprocess.Popen([peer, "-IB", __file__, "writer", self.path],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.stop)
        self.send("init")

    def stop(self):
        self.peer.stdin.close()
        self.peer.stdout.close()
        self.assertEqual(self.peer.wait(timeout=10), 0)

    def send(self, *actions):
        for action in actions:
            print(action, file=self.peer.stdin, flush=True)
            self.assertTrue(select.select([self.peer.stdout], [], [], 10)[0], action)
            self.assertEqual(self.peer.stdout.readline().strip(), action)

    def files(self):
        return json.loads(subprocess.check_output([sys.executable, "-IB", __file__, "inspect", self.path],
                                                  timeout=10))

    def amounts(self, reader):
        return [row[0] for row in reader.execute("SELECT cents FROM transactions ORDER BY cents")]

    def verify_entries(self, cents):
        result = commands.query_request(self.path, dict(view="transactions"))
        self.assertEqual(result["revision"], len(cents))
        self.assertEqual(sorted(r["cents"] for r in result["data"]["rows"]), cents)
        self.assertEqual(commands.read_sql(self.path, "SELECT count(*) AS n FROM transactions"), [{"n": len(cents)}])
        with self.assertRaisesRegex(ValueError, "read_only"):
            commands.read_sql(self.path, "WITH t AS (SELECT 1) DELETE FROM transactions")
        with closing(db.connect(self.path, readonly=True)) as conn:
            self.assertEqual(Path(conn.execute("PRAGMA database_list").fetchone()[2]), self.path)
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            conn.execute("PRAGMA query_only=OFF")
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 0)
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                conn.execute("UPDATE meta SET book_id='other'")
            db.check_integrity(conn)

    def assert_same_files(self, before, *, active=False):
        after = self.files()
        self.assertEqual(after.keys(), before.keys())
        for name, details in before.items():
            if name.endswith("-shm"):
                # SQLite owns read marks and rebuilds the volatile WAL index
                # when a persistent WAL is reopened. Keep its inode and size.
                self.assertEqual(after[name][:2], details[:2])
                if active:
                    self.assertEqual(after[name][4], details[4])
            else:
                self.assertEqual(after[name], details)

    def test_clean_close_direct_first_read(self):
        self.send("open", "record", "close")
        before = self.files()
        # Apple's writer persists an empty WAL. Homebrew removes both files.
        if self.path.name + "-wal" in before:
            self.assertEqual(before[self.path.name + "-wal"][1], 0)
        else:
            self.assertEqual(set(before), {self.path.name})
        with closing(db.connect(self.path, readonly=True)) as reader:
            self.assertEqual(self.amounts(reader), [317])
            self.assert_same_files(before)
        self.verify_entries([317])
        self.assert_same_files(before)

    def test_snapshot_across_first_wal_and_writer_close(self):
        before = self.files()
        self.assertEqual(set(before), {self.path.name})
        with closing(db.connect(self.path, readonly=True)) as reader:
            self.verify_entries([])
            self.assert_same_files(before)
            with db.transaction(reader, readonly=True):
                self.assertEqual(db.revision(reader), 0)
                self.send("open", "record", "close")
                self.assertEqual(self.files()[self.path.name], before[self.path.name])
                self.assertEqual(self.amounts(reader), [])
                self.verify_entries([317])
                self.send("open", "record", "close")
                self.assertEqual(db.revision(reader), 0)
            self.assertEqual(self.amounts(reader), [317, 318])
            self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(reader.execute("PRAGMA query_only").fetchone()[0], 1)
        self.verify_entries([317, 318])

    def test_interleaved_wal_commit_rollback_and_restart(self):
        initial = self.files()[self.path.name]
        self.send("open", "record")
        active = self.files()
        with closing(db.connect(self.path, readonly=True)) as first:
            self.assertEqual(self.amounts(first), [317])
            self.assert_same_files(active, active=True)
        self.assert_same_files(active, active=True)
        self.send("pending")
        before = self.files()
        self.assertEqual(initial, before[self.path.name])
        self.assertGreater(before[self.path.name + "-wal"][1], 0)
        with closing(db.connect(self.path, readonly=True)) as reader:
            self.assertEqual(self.amounts(reader), [317])
            self.verify_entries([317])
            self.assert_same_files(before, active=True)
            self.send("rollback")
            with db.transaction(reader, readonly=True):
                self.assertEqual(db.revision(reader), 1)
                self.send("record")
                self.assertEqual(self.amounts(reader), [317])
                self.verify_entries([317, 318])
            self.assertEqual(self.amounts(reader), [317, 318])
            self.send("checkpoint")
            self.assertEqual(self.files()[self.path.name + "-wal"][1], 0)
            self.send("record")
            self.assertEqual(self.amounts(reader), [317, 318, 319])
            db.check_integrity(reader)
        self.send("close")
        self.verify_entries([317, 318, 319])

    def test_same_process_writer_after_first_reader(self):
        self.send("open", "record", "close")
        with closing(db.connect(self.path, readonly=True)) as reader:
            with db.transaction(reader, readonly=True):
                self.assertEqual(self.amounts(reader), [317])
                with closing(db.connect(self.path)) as local:
                    self.assertEqual(local.execute("PRAGMA synchronous").fetchone()[0], 2)
                    with db.transaction(local):
                        local.execute("UPDATE meta SET book_id='updated'")
                self.assertEqual(reader.execute("SELECT book_id FROM meta").fetchone()[0], "demo")
            self.assertEqual(reader.execute("SELECT book_id FROM meta").fetchone()[0], "updated")

    def test_cursor_tracks_first_commit_and_rejects_external_checkpoint(self):
        with closing(db.connect(self.path, readonly=True)) as reader:
            cursor = reader.cursor()
            sql = "SELECT count(*) FROM transactions"
            self.assertEqual(cursor.execute(sql).fetchone()[0], 0)
            self.send("open", "record", "close")
            self.assertEqual(cursor.execute(sql).fetchone()[0], 1)
        # A separate raw SQLite client does not participate in the ledger
        # lease. A checkpoint underneath a cold snapshot must fail closed.
        path = self.path.with_name("external.db")
        db.initialize(path, book_id="demo")
        with closing(db.connect(path, readonly=True)) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT book_id FROM meta").fetchone()[0], "demo")
            with closing(sqlite3.connect(path, isolation_level=None)) as client:
                client.execute("UPDATE meta SET book_id='outside'")
                self.assertEqual(client.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
            with self.assertRaisesRegex(ValueError, "busy"):
                reader.execute("SELECT book_id FROM meta")
        with closing(db.connect(path, readonly=True)) as fresh:
            self.assertEqual(fresh.execute("SELECT book_id FROM meta").fetchone()[0], "outside")

    def test_external_checkpoint_during_multi_page_fetch_is_retryable(self):
        path = self.path.with_name("pages.db")
        with db.new_database(path) as seed:
            seed.execute("INSERT INTO meta VALUES(1,'pages',1,'CNY','UTC',NULL,'{}')")
            seed.executemany(
                "INSERT INTO transactions(id,kind,cents,day,precision,source,excluded_from_totals,note) "
                "VALUES (?,'expense',1,'2032-03-07',-2,'manual',0,?)",
                ((str(i), "A" * 1900) for i in range(3000)))
        with closing(db.connect(path, readonly=True)) as reader:
            reader.execute("PRAGMA cache_size=8")
            reader.execute("BEGIN")
            cursor = reader.execute("SELECT cents FROM transactions")
            self.assertEqual([r[0] for r in cursor.fetchmany(13)], [1] * 13)
            # Force a real checkpoint outside the cooperative writer. Some
            # SQLite versions now raise SQLITE_CORRUPT while stepping the
            # invalidated cursor, before it can return the next batch.
            checkpoints = []

            def checkpoint():
                if not checkpoints:
                    with closing(sqlite3.connect(path, isolation_level=None)) as client:
                        client.execute("UPDATE transactions SET cents=2, note=replace(note,'A','B')")
                        checkpoints.append(client.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0])
                return 0

            reader.set_progress_handler(checkpoint, 10)
            with self.assertRaisesRegex(ValueError, "busy"):
                cursor.fetchall()
            self.assertEqual(checkpoints, [0])
            with self.assertRaisesRegex(ValueError, "busy"):
                cursor.fetchone()
        with closing(db.connect(path, readonly=True)) as fresh:
            db.check_integrity(fresh)
            self.assertEqual(self.amounts(fresh), [2] * 3000)

    def test_wal_appears_during_sqlite_open(self):
        self.race("open", "record", "close")

    def test_last_writer_closes_during_sqlite_open(self):
        self.send("open", "record")
        self.race("close")

    def race(self, *actions):
        # Install a one-shot SQLite audit hook only in the disposable reader.
        # Its event is after file inspection and before sqlite3_open_v2.
        child = subprocess.Popen([sys.executable, "-IB", __file__, "race", self.path],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        with child:
            try:
                self.assertTrue(select.select([child.stdout], [], [], 10)[0])
                self.assertEqual(child.stdout.readline().strip(), "opening")
                self.send(*actions)
                out, _ = child.communicate("continue\n", timeout=10)
                self.assertEqual(child.returncode, 0)
                self.assertEqual(out.strip(), "317 wal")
            finally:
                if child.poll() is None:
                    child.kill()

    def test_authorized_reader_tracks_wal_after_idle(self):
        with closing(db.connect(self.path, readonly=True)) as reader:
            sql = "SELECT count(*) n FROM transactions"
            self.assertEqual(query.read_sql(reader, sql), [{"n": 0}])
            self.send("open", "record")
            self.assertEqual(query.read_sql(reader, sql), [{"n": 1}])
            with self.assertRaisesRegex(ValueError, "read_only"):
                query.read_sql(reader, "SELECT * FROM sqlite_schema")


if __name__ == "__main__":
    if sys.argv[1:2] == ["writer"]:
        writer(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["race"]:
        waiting = True

        def pause(event, args):
            global waiting
            if event == "sqlite3.connect" and waiting:
                waiting = False
                print("opening", flush=True)
                assert input() == "continue"

        sys.addaudithook(pause)
        with closing(db.connect(Path(sys.argv[2]), readonly=True)) as ro:
            print(ro.execute("SELECT cents FROM transactions").fetchone()[0],
                  ro.execute("PRAGMA journal_mode").fetchone()[0])
    elif sys.argv[1:2] == ["inspect"]:
        print(json.dumps(inspect_files(Path(sys.argv[2]))))
    else:
        unittest.main()
