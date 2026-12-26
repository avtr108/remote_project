import datetime as dt
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("cost_monthly", ROOT / "hermes-scripts" / "cost_monthly.py")
cm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cm)


def ts(month, day):
    return dt.datetime(2026, month, day, 12, 0, tzinfo=dt.timezone.utc).timestamp()


ROWS = [
    {"id": "cron_c7b282fad68b_20261205_073000", "model": "anthropic/claude-haiku-5.5", "started_at": ts(12, 5),
     "input_tokens": 9000, "output_tokens": 500, "estimated_cost_usd": 0.0012, "actual_cost_usd": None},
    {"id": "20261210_101010_x1", "model": "anthropic/claude-sonnet-5.6", "started_at": ts(12, 10),
     "input_tokens": 20000, "output_tokens": 1000, "estimated_cost_usd": None, "actual_cost_usd": 0.05},
    {"id": "20261211_101010_x2", "model": "anthropic/claude-sonnet-5.6", "started_at": ts(12, 11),
     "input_tokens": 100, "output_tokens": 10, "estimated_cost_usd": None, "actual_cost_usd": None},
    {"id": "20261115_000000_old", "model": "anthropic/claude-haiku-5.5", "started_at": ts(11, 15),
     "input_tokens": 9000, "output_tokens": 500, "estimated_cost_usd": 9.0, "actual_cost_usd": None},
]


class CostMonthly(unittest.TestCase):
    def test_haiku_and_sonnet_apart_with_job_names(self):
        rep = cm.build(ROWS, "2026-12", {"c7b282fad68b": "daily-briefing"})
        self.assertEqual(rep["by_family"], {"haiku": 0.0012, "sonnet": 0.05})
        self.assertEqual(rep["by_job"], {"Chat": 0.05, "daily-briefing": 0.0012})
        self.assertEqual(rep["total_usd"], 0.0512)
        self.assertEqual(rep["unpriced_sessions"], 1)
        self.assertEqual(rep["status"], "OK")

    def test_over_budget(self):
        self.assertEqual(cm.build(ROWS, "2026-11")["status"], "ÜBER BUDGET")

    def test_reports_the_month_before(self):
        self.assertEqual(cm.previous_month(dt.datetime(2027, 1, 1, 8, 0, tzinfo=dt.timezone.utc)), "2026-12")
        self.assertEqual(cm.previous_month(dt.datetime(2026, 12, 31, 23, 30, tzinfo=dt.timezone.utc)), "2026-12")

    def test_reads_db_and_jobs_file(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "state.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE sessions (id TEXT, model TEXT, started_at REAL, input_tokens INT,"
                         " output_tokens INT, estimated_cost_usd REAL, actual_cost_usd REAL)")
            conn.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)", [tuple(r.values()) for r in ROWS])
            conn.commit()
            conn.close()
            jobs = Path(d) / "jobs.json"
            jobs.write_text(json.dumps({"jobs": [{"id": "c7b282fad68b", "name": "daily-briefing"}]}))
            rows = cm.read_sessions(db)
            self.assertEqual(len(rows), 4)
            self.assertEqual(cm.job_names(jobs), {"c7b282fad68b": "daily-briefing"})

    def test_missing_db_is_reported_not_raised(self):
        self.assertEqual(cm.main(["--db", "/nonexistent/state.db", "--month", "2026-12"]), 0)

    def test_budget_matches_models_yaml(self):
        cfg = yaml.safe_load((ROOT / "config" / "models.yaml").read_text())
        self.assertEqual(cm.BUDGET_USD, cfg["budget"]["monthly_usd"])
        self.assertEqual(cm.WARN_RATIO, cfg["budget"]["warn_ratio"])


if __name__ == "__main__":
    unittest.main()
