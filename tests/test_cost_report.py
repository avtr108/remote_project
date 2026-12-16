import datetime as dt
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import cost_report as cr  # noqa: E402
import models_config  # noqa: E402


def ts(day):
    return dt.datetime(2026, 12, day, 7, 30, tzinfo=dt.timezone.utc).timestamp()


def make_db(rows, extra_cols=True):
    f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    f.close()
    conn = sqlite3.connect(f.name)
    conn.execute("""CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, model TEXT, started_at REAL,
        input_tokens INTEGER, output_tokens INTEGER, api_call_count INTEGER,
        estimated_cost_usd REAL, actual_cost_usd REAL)""")
    conn.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return f.name


ROWS = [
    ("cron_ab12cd_20261201_073000", "cron", "anthropic/claude-haiku-5.5", ts(1), 9000, 500, 3, None, 0.0012),
    ("cron_ab12cd_20261202_073000", "cron", "anthropic/claude-haiku-5.5", ts(2), 9000, 500, 3, 0.0011, None),
    ("20261203_101010_x1", "telegram", "anthropic/claude-sonnet-5.5", ts(3), 20000, 1000, 2, None, 0.05),
    ("cron_ab12cd_20261110_073000", "cron", "anthropic/claude-haiku-5.5", dt.datetime(2026, 11, 10).timestamp(), 9000, 500, 3, None, 9.0),
    ("20261204_000000_nocost", "telegram", "anthropic/claude-haiku-5.5", ts(4), 5000, 100, 1, None, None),
]


class CostReport(unittest.TestCase):
    def report(self, rows, month="2026-12", cfg=None):
        db = make_db(rows)
        self.addCleanup(lambda: Path(db).unlink())
        return cr.build_report(cr.read_sessions(db), cfg or models_config.load(), month)

    def test_groups_by_model_and_job_and_filters_month(self):
        rep = self.report(ROWS)
        self.assertAlmostEqual(rep["total_usd"], 0.0012 + 0.0011 + 0.05, places=6)  # November row excluded
        self.assertAlmostEqual(rep["by_job"]["ab12cd"], 0.0023, places=6)
        self.assertAlmostEqual(rep["by_job"]["chat/other"], 0.05, places=6)
        self.assertEqual(list(rep["by_model"])[0], "anthropic/claude-sonnet-5.5")

    def test_unpriced_sessions_are_counted_not_free(self):
        self.assertEqual(self.report(ROWS)["unpriced_sessions"], 1)

    def test_budget_status_thresholds(self):
        cfg = models_config.load()
        cfg["budget"]["monthly_usd"] = 0.06
        self.assertEqual(self.report(ROWS, cfg=cfg)["status"], "WARN")   # 0.0523 / 0.06 = 87%
        cfg["budget"]["monthly_usd"] = 0.05
        self.assertEqual(self.report(ROWS, cfg=cfg)["status"], "OVER")
        cfg["budget"]["monthly_usd"] = 2.5
        self.assertEqual(self.report(ROWS, cfg=cfg)["status"], "OK")

    def test_job_limit_flagged(self):
        cfg = models_config.load()
        cfg["budget"]["per_job_monthly_usd"] = {"default": 0.001}
        self.assertIn("ab12cd", self.report(ROWS, cfg=cfg)["jobs_over_limit"])

    def test_missing_db_and_read_only_open(self):
        import contextlib, io
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cr.main(["--db", "/nonexistent/state.db"]), 3)
        db = make_db(ROWS)
        self.addCleanup(lambda: Path(db).unlink())
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute("DELETE FROM sessions")
        conn.close()
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cr.main(["--db", db, "--month", "2026-12", "--json"]), 0)

    def test_tolerates_schema_without_optional_columns(self):
        f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        f.close()
        self.addCleanup(lambda: Path(f.name).unlink())
        c = sqlite3.connect(f.name)
        c.execute("CREATE TABLE sessions (id TEXT, started_at REAL)")
        c.execute("INSERT INTO sessions VALUES ('x', ?)", (ts(1),))
        c.commit(); c.close()
        rep = cr.build_report(cr.read_sessions(f.name), models_config.load(), "2026-12")
        self.assertEqual(rep["total_usd"], 0)


if __name__ == "__main__":
    unittest.main()
