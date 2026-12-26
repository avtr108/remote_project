#!/usr/bin/env python3
"""Cron entry point: last month's model costs, Haiku and Sonnet apart. Read-only, no LLM call.

    python3 cost_monthly.py [--month YYYY-MM] [--db PATH]

Runs on the 1st of a month and reports the month before, so the numbers are complete. Reads
Hermes' state.db (sessions table) and maps cron job ids to names from cron/jobs.json. Cost =
actual_cost_usd, else estimated_cost_usd; sessions with tokens but neither are counted as
"unpriced", never as free. BUDGET_USD must match config/models.yaml (a unit test checks it);
it is a soft limit, only reported.
"""
import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

BUDGET_USD = 3.00
WARN_RATIO = 0.70
TZ = ZoneInfo("Europe/Berlin")
CRON_ID = re.compile(r"^cron_(?P<job>.+)_\d{8}_\d{6}$")
FAMILIES = ("haiku", "sonnet", "opus")


def family(model):
    name = (model or "").lower()
    return next((f for f in FAMILIES if f in name), "andere")


def to_dt(value):
    try:
        return dt.datetime.fromtimestamp(float(value), dt.timezone.utc)
    except (TypeError, ValueError):
        pass
    try:
        d = dt.datetime.fromisoformat(str(value))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def read_sessions(db_path):
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        have = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        wanted = ("id", "model", "started_at", "input_tokens", "output_tokens",
                  "estimated_cost_usd", "actual_cost_usd")
        cols = [c for c in wanted if c in have]
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM sessions").fetchall()
        return [dict(zip(cols, r)) for r in rows]
    finally:
        conn.close()


def job_names(jobs_path):
    try:
        data = json.loads(Path(jobs_path).read_text())
    except (OSError, ValueError):
        return {}
    jobs = data.get("jobs", data) if isinstance(data, dict) else data
    if isinstance(jobs, dict):
        jobs = [{"id": k, **v} for k, v in jobs.items() if isinstance(v, dict)]
    return {j.get("id"): j.get("name") or j.get("id") for j in jobs if isinstance(j, dict)}


def previous_month(now):
    first = now.astimezone(TZ).date().replace(day=1)
    return (first - dt.timedelta(days=1)).strftime("%Y-%m")


def build(rows, month, names=None):
    names = names or {}
    start = dt.datetime.strptime(month + "-01", "%Y-%m-%d").replace(tzinfo=TZ)
    end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    by_family, by_model, by_job = defaultdict(float), defaultdict(float), defaultdict(float)
    tokens, unpriced = defaultdict(int), 0
    for r in rows:
        when = to_dt(r.get("started_at"))
        if when is None or not (start <= when < end):
            continue
        used = int(r.get("input_tokens") or 0) + int(r.get("output_tokens") or 0)
        fam = family(r.get("model"))
        tokens[fam] += used
        cost = r.get("actual_cost_usd") or r.get("estimated_cost_usd")
        if not cost:
            unpriced += 1 if used else 0
            continue
        by_family[fam] += cost
        by_model[r.get("model") or "unbekannt"] += cost
        m = CRON_ID.match(r.get("id") or "")
        by_job[names.get(m.group("job"), m.group("job")) if m else "Chat"] += cost
    total = sum(by_family.values())
    ratio = total / BUDGET_USD
    rnd = lambda d: {k: round(v, 4) for k, v in sorted(d.items(), key=lambda kv: -kv[1])}
    return {
        "month": month, "total_usd": round(total, 4), "budget_usd": BUDGET_USD, "ratio": round(ratio, 3),
        "status": "ÜBER BUDGET" if ratio >= 1 else "WARNUNG" if ratio >= WARN_RATIO else "OK",
        "by_family": {f: round(by_family.get(f, 0.0), 4) for f in ("haiku", "sonnet")} | rnd(
            {k: v for k, v in by_family.items() if k not in ("haiku", "sonnet")}),
        "tokens_by_family": dict(tokens), "by_model": rnd(by_model), "by_job": rnd(by_job),
        "unpriced_sessions": unpriced,
    }


def main(argv=None):
    home = Path(os.environ.get("HERMES_HOME", "/data/.hermes"))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--month", help="YYYY-MM (default: the month before today, Berlin time)")
    ap.add_argument("--db", default=str(home / "state.db"))
    ap.add_argument("--jobs", default=str(home / "cron" / "jobs.json"))
    args = ap.parse_args(argv)
    month = args.month or previous_month(dt.datetime.now(dt.timezone.utc))
    try:
        rows = read_sessions(args.db)
    except (sqlite3.Error, OSError) as exc:
        print(json.dumps({"month": month, "status": "UNAVAILABLE", "note": f"state.db nicht lesbar: {exc}"}))
        return 0
    print(json.dumps(build(rows, month, job_names(args.jobs)), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
