#!/usr/bin/env python3
"""Read-only cost report from Hermes' state.db against config/models.yaml budgets.

    python3 scripts/cost_report.py [--db /data/.hermes/state.db] [--month YYYY-MM] [--json]

Exit code: 0 within budget, 1 above warn_ratio, 2 at or above hard_stop_ratio, 3 cannot read.
Cron sessions are named cron_<job id>_<YYYYmmdd_HHMMSS>, so per-job cost is a grouping by that
prefix. Cost = actual_cost_usd when present, else estimated_cost_usd; sessions with neither
count as "unpriced" and are listed, never silently treated as free. No LLM call is made.
"""
import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import models_config  # noqa: E402

CRON_ID = re.compile(r"^cron_(?P<job>.+)_\d{8}_\d{6}$")
WANTED = ("id", "source", "model", "started_at", "input_tokens", "output_tokens",
          "cache_read_tokens", "reasoning_tokens", "api_call_count",
          "estimated_cost_usd", "actual_cost_usd", "cost_status", "billing_provider")


def to_dt(value):
    if value is None:
        return None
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
        cols = [c for c in WANTED if c in have]
        if "id" not in cols or "started_at" not in cols:
            raise sqlite3.DatabaseError("sessions table lacks id/started_at")
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM sessions").fetchall()
        return [dict(zip(cols, r)) for r in rows]
    finally:
        conn.close()


def build_report(rows, cfg, month):
    start = dt.datetime.strptime(month + "-01", "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    by_model, by_job, unpriced = defaultdict(float), defaultdict(float), []
    total, tokens, calls = 0.0, 0, 0
    for r in rows:
        when = to_dt(r.get("started_at"))
        if when is None or not (start <= when < end):
            continue
        tokens += int(r.get("input_tokens") or 0) + int(r.get("output_tokens") or 0)
        calls += int(r.get("api_call_count") or 0)
        cost = r.get("actual_cost_usd") or r.get("estimated_cost_usd")
        if not cost:
            if (r.get("input_tokens") or 0) + (r.get("output_tokens") or 0) > 0:
                unpriced.append(r["id"])
            continue
        total += cost
        by_model[r.get("model") or "unknown"] += cost
        m = CRON_ID.match(r["id"] or "")
        by_job[m.group("job") if m else "chat/other"] += cost
    b = cfg["budget"]
    ratio = total / b["monthly_usd"]
    status = "OVER" if ratio >= b["hard_stop_ratio"] else "WARN" if ratio >= b["warn_ratio"] else "OK"
    job_limits = b.get("per_job_monthly_usd") or {}
    job_over = {j: round(c, 4) for j, c in by_job.items()
                if j != "chat/other" and c > job_limits.get(j, job_limits.get("default", b["monthly_usd"]))}
    return {
        "month": month, "total_usd": round(total, 4), "budget_usd": b["monthly_usd"],
        "ratio": round(ratio, 3), "status": status, "tokens": tokens, "api_calls": calls,
        "by_model": {k: round(v, 4) for k, v in sorted(by_model.items(), key=lambda kv: -kv[1])},
        "by_job": {k: round(v, 4) for k, v in sorted(by_job.items(), key=lambda kv: -kv[1])},
        "jobs_over_limit": job_over, "unpriced_sessions": len(unpriced),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.path.join(os.environ.get("HERMES_HOME", "/data/.hermes"), "state.db"))
    ap.add_argument("--month", default=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m"))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        rows = read_sessions(args.db)
    except (sqlite3.Error, OSError) as exc:
        print(f"cannot read {args.db}: {exc}", file=sys.stderr)
        return 3
    rep = build_report(rows, models_config.load(), args.month)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"{rep['month']}: USD {rep['total_usd']:.4f} of {rep['budget_usd']:.2f} ({rep['ratio']:.0%}) {rep['status']}; "
              f"{rep['api_calls']} calls, {rep['tokens']} tokens, {rep['unpriced_sessions']} unpriced sessions")
        for title, key in (("by model", "by_model"), ("by job", "by_job")):
            print(f"  {title}:")
            for k, v in rep[key].items():
                print(f"    {k}: {v:.4f}")
        if rep["jobs_over_limit"]:
            print("  jobs over their limit:", rep["jobs_over_limit"])
    return {"OK": 0, "WARN": 1, "OVER": 2}[rep["status"]]


if __name__ == "__main__":
    sys.exit(main())
