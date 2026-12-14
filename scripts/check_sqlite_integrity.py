"""Read-only integrity check for a SparkOffer SQLite database.

Examples:
    python scripts/check_sqlite_integrity.py --db data/interviews.db
    python scripts/check_sqlite_integrity.py --db data/interviews.db --json

The command never deletes or repairs rows.  It is intended for a pre-migration
gate and a post-deployment smoke check.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

# ``python scripts/check_sqlite_integrity.py`` puts ``scripts/`` (rather than
# the repository root) on sys.path. Add the root explicitly so the checker is
# usable both as a script and as ``python -m``-style tooling.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_checker():
    # Allow direct execution from the repository root without requiring a
    # package install.
    from backend.storage.integrity import find_orphans

    return find_orphans


def run(db_path: Path) -> dict:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        table_rows = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        counts = {
            str(row[0]): int(conn.execute(
                'SELECT COUNT(*) FROM "' + str(row[0]).replace('"', '""') + '"'
            ).fetchone()[0])
            for row in table_rows
        }
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        fk_violations = [dict(row) for row in conn.execute("PRAGMA foreign_key_check")]
        findings = _load_checker()(conn)
        return {
            "database": str(db_path),
            "integrity_check": integrity,
            "foreign_key_violations": fk_violations,
            "orphans": findings,
            "row_counts": counts,
            "ok": integrity == "ok" and not fk_violations and not findings,
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    if not args.db.exists():
        parser.error(f"database does not exist: {args.db}")
    result = run(args.db)
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"database: {result['database']}")
        print(f"integrity_check: {result['integrity_check']}")
        print(f"foreign_key_violations: {len(result['foreign_key_violations'])}")
        print(f"orphan_findings: {len(result['orphans'])}")
        for finding in result["orphans"]:
            print(
                f"  {finding['kind']} {finding['child']} -> "
                f"{finding['parent']}: {finding['count']}"
            )
        print(f"status: {'ok' if result['ok'] else 'failed'}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
