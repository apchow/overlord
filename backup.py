"""Consistent SQLite backup for Project Overlord.

    python backup.py [--dest backups] [--keep 14]

Uses SQLite's online backup API (safe while the app is running), writes a timestamped copy
and prunes older copies beyond --keep. Schedule it daily (cron / Task Scheduler).
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import storage


def backup(db_path: str | Path, dest: str | Path, keep: int = 14) -> Path:
    src = Path(db_path)
    if not src.exists():
        raise FileNotFoundError(f"database not found: {src}")
    out_dir = Path(dest)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{src.stem}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}.sqlite"
    source = sqlite3.connect(src)
    copy = sqlite3.connect(target)
    try:
        with copy:
            source.backup(copy)
    finally:
        # sqlite3's context manager commits but does not close. Windows keeps the file locked
        # until the handle is closed, which made the pruning below fail with WinError 32.
        copy.close()
        source.close()
    copies = sorted(out_dir.glob(f"{src.stem}-*.sqlite"))
    for old in copies[: max(0, len(copies) - keep)]:
        old.unlink(missing_ok=True)
    return target


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(storage._resolve_db_path()))
    ap.add_argument("--dest", default="backups")
    ap.add_argument("--keep", type=int, default=14)
    args = ap.parse_args(argv)
    if not args.db:
        print("Pass --db <path to sqlite file>", file=sys.stderr)
        return 2
    print(backup(args.db, args.dest, args.keep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
