#!/usr/bin/env python3
"""Consistent backup of Hermes data on the Railway volume, with rotation and a restore check.

    sqlite_backup.py backup  --dest /data/backups [--data /data] [--keep-daily 7 --keep-weekly 4]
    sqlite_backup.py restore-check --dest /data/backups
    sqlite_backup.py restore --dest /data/backups --target /data/restore-test   (never into live paths)

What is saved (relative to --data): SQLite databases via the online backup API (safe while the
agent runs, WAL included): tasks/tasks.db and .hermes/state.db when they exist; plus a tar.gz of
.hermes/config.yaml, .hermes/cron/jobs.json, .hermes/memories, .hermes/pending, .hermes/profile.
`.env` (secrets) is NOT included unless --include-env. The script never creates a database, never
modifies the sources, writes into --dest only, and builds each backup in a temp dir that is
renamed into place only after integrity checks pass.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

DBS = ("tasks/tasks.db", ".hermes/state.db")
FILES = (".hermes/config.yaml", ".hermes/cron/jobs.json")
DIRS = (".hermes/memories", ".hermes/pending", ".hermes/profile")
STAMP = "%Y%m%d-%H%M%S"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_db(src, dst):
    """Online backup of one SQLite file. Source is opened read-only; dst is a new file."""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def integrity(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return c.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        c.close()


def table_counts(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {n: c.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}
    finally:
        c.close()


def make_backup(data, dest, include_env=False, now=None):
    data, dest = Path(data), Path(dest)
    now = now or dt.datetime.now(dt.timezone.utc)
    dest.mkdir(parents=True, exist_ok=True)
    name = "backup-" + now.strftime(STAMP)
    work = Path(tempfile.mkdtemp(prefix=".tmp-" + name, dir=dest))
    try:
        manifest = {"created": now.isoformat(), "databases": {}, "archive": None}
        for rel in DBS:
            src = data / rel
            if not src.exists():
                continue  # never create a database that is not there
            out = work / (rel.replace("/", "__"))
            backup_db(src, out)
            ok = integrity(out)
            if ok != "ok":
                raise RuntimeError(f"integrity_check failed for {rel}: {ok}")
            manifest["databases"][rel] = {"file": out.name, "sha256": sha256(out), "tables": table_counts(out)}
        arc = work / "files.tar.gz"
        with tarfile.open(arc, "w:gz") as tar:
            for rel in FILES + DIRS + ((".hermes/.env",) if include_env else ()):
                p = data / rel
                if p.exists():
                    tar.add(p, arcname=rel)
        manifest["archive"] = {"file": arc.name, "sha256": sha256(arc)}
        (work / "manifest.json").write_text(json.dumps(manifest, indent=2))
        final = dest / name
        if final.exists():
            raise FileExistsError(final)
        os.replace(work, final)  # atomic publish
        return final
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def list_backups(dest):
    return sorted(p for p in Path(dest).glob("backup-*") if p.is_dir() and (p / "manifest.json").exists())


def rotate(dest, keep_daily=7, keep_weekly=4):
    """Keep the newest backup of each of the last keep_daily days and keep_weekly ISO weeks."""
    backups = list_backups(dest)
    keep, days, weeks = set(), {}, {}
    for p in reversed(backups):  # newest first
        t = dt.datetime.strptime(p.name[len("backup-"):], STAMP)
        days.setdefault(t.date(), p)
        weeks.setdefault(t.isocalendar()[:2], p)
    for p in list(days.values())[:keep_daily] + list(weeks.values())[:keep_weekly]:
        keep.add(p)
    if backups:
        keep.add(backups[-1])  # the newest is never removed
    removed = [p for p in backups if p not in keep]
    for p in removed:
        shutil.rmtree(p)
    return removed


def verify(backup):
    """Checksums and integrity of one backup directory. Returns a list of problems."""
    problems = []
    m = json.loads((backup / "manifest.json").read_text())
    for rel, info in m["databases"].items():
        f = backup / info["file"]
        if not f.exists():
            problems.append(f"{rel}: file missing")
        elif sha256(f) != info["sha256"]:
            problems.append(f"{rel}: checksum mismatch")
        elif integrity(f) != "ok":
            problems.append(f"{rel}: integrity_check failed")
        elif table_counts(f) != info["tables"]:
            problems.append(f"{rel}: table row counts differ from manifest")
    a = backup / m["archive"]["file"]
    if not a.exists() or sha256(a) != m["archive"]["sha256"]:
        problems.append("files archive missing or checksum mismatch")
    return problems


def restore(backup, target):
    """Unpack a backup into an empty target directory (never over live data)."""
    target = Path(target)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"{target} is not empty; refusing to restore into it")
    target.mkdir(parents=True, exist_ok=True)
    m = json.loads((backup / "manifest.json").read_text())
    for rel, info in m["databases"].items():
        out = target / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup / info["file"], out)
    with tarfile.open(backup / m["archive"]["file"]) as tar:
        tar.extractall(target, filter="data")
    return m


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("backup", "restore-check", "restore"))
    ap.add_argument("--data", default="/data")
    ap.add_argument("--dest", default="/data/backups")
    ap.add_argument("--target")
    ap.add_argument("--keep-daily", type=int, default=7)
    ap.add_argument("--keep-weekly", type=int, default=4)
    ap.add_argument("--include-env", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "backup":
            p = make_backup(a.data, a.dest, a.include_env)
            problems = verify(p)
            removed = rotate(a.dest, a.keep_daily, a.keep_weekly) if not problems else []
            print(f"backup {p.name}: {'OK' if not problems else 'PROBLEMS ' + '; '.join(problems)}; rotated out {len(removed)}")
            return 1 if problems else 0
        backups = list_backups(a.dest)
        if not backups:
            print("no backup found", file=sys.stderr)
            return 1
        latest = backups[-1]
        if a.cmd == "restore-check":
            with tempfile.TemporaryDirectory() as tmp:
                problems = verify(latest)
                if not problems:
                    restore(latest, Path(tmp) / "r")
                    for rel in json.loads((latest / "manifest.json").read_text())["databases"]:
                        if integrity(Path(tmp) / "r" / rel) != "ok":
                            problems.append(f"restored {rel} failed integrity_check")
            print(f"restore-check {latest.name}: {'OK' if not problems else '; '.join(problems)}")
            return 1 if problems else 0
        if not a.target:
            print("--target is required for restore", file=sys.stderr)
            return 2
        restore(latest, a.target)
        print(f"restored {latest.name} into {a.target}")
        return 0
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        print(f"backup tooling error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
