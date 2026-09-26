# PostgreSQL migration

The file `001_initial_schema.sql` is the target schema for the next storage
generation. It is intentionally not wired into the running backend yet: the
application still contains SQLite-specific SQL (`?` placeholders, JSON1
functions, `INSERT OR IGNORE`, and SQLite checkpointer code). Importing data
alone must not be treated as a runtime cutover.

## Preflight

Run the source check first:

```text
python scripts/migrate_sqlite_to_postgres.py --source data/interviews.db --dry-run
```

The migration is read-only on SQLite. Rows that cannot satisfy ownership
foreign keys are stored in PostgreSQL `migration_quarantine` and are not
silently discarded. A non-empty PostgreSQL target is rejected.

## Import

Install the driver with `pip install -r requirements.migrate.txt` (it is not in
`requirements.txt`, so the production image does not ship it), create a
dedicated PostgreSQL database, and run:

```text
python scripts/migrate_sqlite_to_postgres.py \
  --source data/interviews.db \
  --dsn postgresql://USER:PASSWORD@HOST:5432/DBNAME
```

The target must be isolated from unrelated applications. Do not reuse another
application's PostgreSQL container or database. Validate row counts, foreign
keys, and the quarantine table before adapting the application storage layer.

## Delete semantics

* `sessions` to `live_sessions` and `rag_metrics`: `ON DELETE RESTRICT`.
  Delete children explicitly in one transaction before deleting a session.
* `qa_sessions` to `qa_messages`: `ON DELETE RESTRICT`.
  The application must delete messages first, after checking ownership.
* `qa_sessions` to `qa_ingest_requests`: `RESTRICT`; the application checks
  active leases and deletes stale children explicitly.
* `favorites` and `memory_vectors` do not reference a source session. They are
  snapshots or long-term memory and survive session deletion.
* User-owned records use `ON DELETE RESTRICT` by default. This prevents an
  accidental user delete from destroying training history. Account removal
  must be an explicit, ordered transaction that deletes or archives each
  dependent table. Nullable ownership such as audit logs and legacy embeddings
  uses `SET NULL` so history remains available without an orphaned FK.
