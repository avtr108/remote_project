import datetime as dt
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "backup"))
import sqlite_backup as sb  # noqa: E402


def utc(d, h=3):
    return dt.datetime(2026, 12, d, h, 30, tzinfo=dt.timezone.utc)


class Backup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.dest = Path(self.tmp.name) / "backups"
        (self.data / "tasks").mkdir(parents=True)
        (self.data / ".hermes" / "memories").mkdir(parents=True)
        (self.data / ".hermes" / "cron").mkdir()
        (self.data / ".hermes" / "memories" / "MEMORY.md").write_text("durable fact")
        (self.data / ".hermes" / "config.yaml").write_text("model: {}")
        (self.data / ".hermes" / ".env").write_text("TELEGRAM=secret")
        c = sqlite3.connect(self.data / "tasks" / "tasks.db")
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, status TEXT)")
        c.executemany("INSERT INTO tasks (title, status) VALUES (?, 'pending')", [(f"t{i}",) for i in range(50)])
        c.commit()
        c.close()

    def test_backup_verify_and_restore_roundtrip(self):
        b = sb.make_backup(self.data, self.dest, now=utc(1))
        self.assertEqual(sb.verify(b), [])
        target = Path(self.tmp.name) / "restored"
        sb.restore(b, target)
        self.assertEqual(sb.table_counts(target / "tasks" / "tasks.db"), {"tasks": 50})
        self.assertEqual((target / ".hermes" / "memories" / "MEMORY.md").read_text(), "durable fact")

    def test_secrets_excluded_by_default_and_included_on_request(self):
        b = sb.make_backup(self.data, self.dest, now=utc(1))
        t1 = Path(self.tmp.name) / "r1"
        sb.restore(b, t1)
        self.assertFalse((t1 / ".hermes" / ".env").exists())
        b2 = sb.make_backup(self.data, self.dest, include_env=True, now=utc(2))
        t2 = Path(self.tmp.name) / "r2"
        sb.restore(b2, t2)
        self.assertTrue((t2 / ".hermes" / ".env").exists())

    def test_never_creates_a_database_and_leaves_sources_untouched(self):
        before = (self.data / "tasks" / "tasks.db").read_bytes()
        sb.make_backup(self.data, self.dest, now=utc(1))
        self.assertFalse((self.data / ".hermes" / "state.db").exists())
        self.assertEqual(before, (self.data / "tasks" / "tasks.db").read_bytes())

    def test_consistent_while_a_writer_is_active(self):
        stop = threading.Event()

        def writer():
            c = sqlite3.connect(self.data / "tasks" / "tasks.db", timeout=30)
            while not stop.is_set():
                c.execute("INSERT INTO tasks (title, status) VALUES ('w', 'pending')")
                c.commit()
            c.close()

        t = threading.Thread(target=writer)
        t.start()
        try:
            backups = [sb.make_backup(self.data, self.dest, now=utc(1, h)) for h in range(3, 8)]
        finally:
            stop.set()
            t.join()
        for b in backups:
            self.assertEqual(sb.verify(b), [])

    def test_corrupt_backup_is_detected(self):
        b = sb.make_backup(self.data, self.dest, now=utc(1))
        f = b / "tasks__tasks.db"
        raw = bytearray(f.read_bytes())
        raw[2000:2100] = b"\xff" * 100  # flip bytes; the checksum must catch it
        f.write_bytes(bytes(raw))
        self.assertTrue(sb.verify(b))

    def test_failed_integrity_leaves_no_partial_backup(self):
        (self.data / "tasks" / "tasks.db").write_bytes(b"not a database" * 100)
        with self.assertRaises(Exception):
            sb.make_backup(self.data, self.dest, now=utc(1))
        self.assertEqual(list(self.dest.glob("*")), [])

    def test_rotation_keeps_daily_and_weekly_and_never_the_last(self):
        for d in range(1, 29):
            sb.make_backup(self.data, self.dest, now=utc(d))
        removed = sb.rotate(self.dest, keep_daily=7, keep_weekly=4)
        kept = sb.list_backups(self.dest)
        self.assertTrue(removed)
        self.assertLessEqual(len(kept), 11)
        self.assertEqual(kept[-1].name, "backup-20261228-033000")
        for d in range(22, 29):  # last 7 days all kept
            self.assertTrue(any(p.name.startswith(f"backup-202612{d:02d}") for p in kept))

    def test_restore_refuses_non_empty_target(self):
        b = sb.make_backup(self.data, self.dest, now=utc(1))
        with self.assertRaises(FileExistsError):
            sb.restore(b, self.data)

    def test_cli_backup_then_restore_check(self):
        self.assertEqual(sb.main(["backup", "--data", str(self.data), "--dest", str(self.dest)]), 0)
        self.assertEqual(sb.main(["restore-check", "--dest", str(self.dest)]), 0)
        self.assertEqual(sb.main(["restore-check", "--dest", str(self.dest / "none")]), 1)


if __name__ == "__main__":
    unittest.main()
