"""Preview or explicitly quarantine broken SQLite ownership rows.

The default mode is read-only.  ``--apply`` copies each affected row to the
``integrity_quarantine`` table and removes it from the active table in one
transaction; the original payload remains available for manual recovery.

Examples:
    python scripts/quarantine_sqlite_orphans.py --db data/interviews.db
    python scripts/quarantine_sqlite_orphans.py --db data/interviews.db --apply
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.storage.integrity import quarantine_orphans


def run(db_path: Path, *, apply: bool = False) -> dict:
    if not db_path.exists():
        raise FileNotFoundError(f"database does not exist: {db_path}")
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return quarantine_orphans(conn, apply=apply)
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--apply", action="store_true", help="write quarantine rows and remove active orphans")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    result = run(args.db, apply=args.apply)
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        action = "applied" if args.apply else "preview"
        print(f"mode: {action}")
        print(f"candidates: {result['candidates']}")
        for table, count in sorted(result["by_table"].items()):
            print(f"  {table}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
