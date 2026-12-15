"""Authentication — users table, password hashing, JWT, FastAPI dependency."""
import re
import hmac
import uuid
import shutil
import sqlite3
import logging
import hashlib
import filecmp
from datetime import datetime, timezone, timedelta

import bcrypt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import jwt, JWTError

from backend.config import settings
from backend.storage.database import get_db, reset_stale_transaction, write_tx
from backend.utils import request_context
from backend.user_vector_migration import (
    cleanup_qdrant_legacy_user,
    prepare_qdrant_user_migration,
)

logger = logging.getLogger("uvicorn")

bearer_scheme = HTTPBearer()

JWT_ALGORITHM = "HS256"
JWT_EXPIRE_DAYS = 7

# Existing installations used 8-hex ids. New accounts use the full 128-bit
# uuid/hash so the globally-keyed database and per-user directories do not hit
# birthday collisions as the user count grows.
_USER_ID_PATTERN = re.compile(r"^(?:[a-f0-9]{8}|[a-f0-9]{32})$")

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 6
MIN_PRODUCTION_PASSWORD_LENGTH = 12
MAX_PASSWORD_BYTES = 72
_QDRANT_CLEANUP_TABLE = "user_id_qdrant_cleanup"
_KNOWN_PUBLIC_DEFAULT_PASSWORDS = ("legend",)
# Same bcrypt cost as hashes produced by ``_hash_password``. Unknown accounts
# still perform a password-hash check so that account existence does not create
# a cheap timing oracle. The plaintext corresponding to this hash is unused.
_DUMMY_PASSWORD_HASH = "$2b$12$f/DHMFOBQRu1ddBPdpEAiOK0RFejU/GYNakSDJRvigzWeUXLxiZLy"


def validate_new_password(password: str) -> None:
    """Validate the shared registration/password-change bcrypt contract."""
    min_length = (
        MIN_PASSWORD_LENGTH
        if settings.is_development()
        else MIN_PRODUCTION_PASSWORD_LENGTH
    )
    if len(password) < min_length:
        raise HTTPException(422, f"Password must be at least {min_length} characters")
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise HTTPException(422, f"Password must be at most {MAX_PASSWORD_BYTES} UTF-8 bytes")
    if password.strip().lower() in _KNOWN_PUBLIC_DEFAULT_PASSWORDS:
        raise HTTPException(422, "Password cannot use a public default password")


def _hash_password(password: str) -> str:
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise ValueError(f"Password exceeds bcrypt's {MAX_PASSWORD_BYTES}-byte limit")
    return bcrypt.hashpw(encoded, bcrypt.gensalt()).decode("utf-8")


def _verify_password(password: str, hashed: str) -> bool:
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_BYTES:
        return False
    try:
        return bcrypt.checkpw(encoded, hashed.encode("utf-8"))
    except ValueError:
        return False


def _reject_public_default_owner_password(password_hash: str) -> None:
    if settings.is_development():
        return
    if any(
        _verify_password(password, password_hash)
        for password in _KNOWN_PUBLIC_DEFAULT_PASSWORDS
    ):
        raise RuntimeError(
            "Refusing to start because the existing owner account still uses "
            "the public default password; reset it before production startup"
        )


def _init_user_knowledge(user_id: str):
    """Initialize topic metadata and share the immutable seed corpus for a new user."""
    global_knowledge = settings.base_dir / "data" / "knowledge"
    global_topics = settings.base_dir / "data" / "topics.json"

    user_knowledge = settings.user_knowledge_path(user_id)
    user_topics = settings.user_topics_path(user_id)

    # Only newly created accounts opt into the read-only shared seed corpus plus
    # copy-on-write overlay. Existing legacy accounts keep their private source
    # tree; never infer that missing or empty dirs are disposable seed copies.
    if global_knowledge.exists() and not user_knowledge.exists():
        from backend.seed_knowledge import (
            enable_shared_seed_for_user,
            is_shared_seed_user,
        )

        if is_shared_seed_user(user_id) or enable_shared_seed_for_user(user_id):
            user_knowledge.mkdir(parents=True, exist_ok=True)
            logger.info("Initialized shared knowledge view for user %s", user_id)
        else:
            shutil.copytree(global_knowledge, user_knowledge)
            logger.info("Initialized private knowledge copy for user %s", user_id)

    # Copy topics.json
    if global_topics.exists() and not user_topics.exists():
        user_topics.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(global_topics, user_topics)
        logger.info(f"Initialized topics.json for user {user_id}")


def _repair_existing_user_knowledge(user_id: str) -> None:
    """Repair partial shared-seed registration state without converting legacy users."""
    from backend.seed_knowledge import is_shared_seed_user

    global_topics = settings.base_dir / "data" / "topics.json"
    user_knowledge = settings.user_knowledge_path(user_id)
    user_topics = settings.user_topics_path(user_id)

    if is_shared_seed_user(user_id):
        user_knowledge.mkdir(parents=True, exist_ok=True)

    if global_topics.exists() and not user_topics.exists():
        user_topics.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(global_topics, user_topics)
        logger.info(f"Initialized topics.json for user {user_id}")


def _default_user_id(email: str) -> str:
    """Generate a stable user id for the configured default admin account."""
    normalized = email.lower().strip().encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()[:32]


def _quote_identifier(identifier: str) -> str:
    """Quote a SQLite identifier discovered from sqlite_master."""
    return '"' + identifier.replace('"', '""') + '"'


def _tables_with_user_id(conn: sqlite3.Connection) -> list[str]:
    tables = []
    for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall():
        table = row[0]
        columns = conn.execute(f"PRAGMA table_info({_quote_identifier(table)})").fetchall()
        if any(column[1] == "user_id" for column in columns):
            tables.append(table)
    return tables


def _ensure_qdrant_cleanup_table(conn: sqlite3.Connection) -> None:
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {_QDRANT_CLEANUP_TABLE} (
            old_user_id       TEXT PRIMARY KEY,
            new_user_id       TEXT NOT NULL,
            memory_collection TEXT NOT NULL,
            created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)


def _record_qdrant_cleanup(
    conn: sqlite3.Connection,
    old_user_id: str,
    new_user_id: str,
    memory_collection: str,
) -> None:
    _ensure_qdrant_cleanup_table(conn)
    conn.execute(
        f"""
        INSERT INTO {_QDRANT_CLEANUP_TABLE} (
            old_user_id, new_user_id, memory_collection
        ) VALUES (?, ?, ?)
        ON CONFLICT(old_user_id) DO UPDATE SET
            new_user_id = excluded.new_user_id,
            memory_collection = excluded.memory_collection,
            updated_at = CURRENT_TIMESTAMP
        """,
        (old_user_id, new_user_id, memory_collection),
    )


def _clear_qdrant_cleanup(
    conn: sqlite3.Connection,
    old_user_id: str,
    new_user_id: str,
    memory_collection: str,
) -> None:
    with write_tx(conn):
        conn.execute(
            f"""
            DELETE FROM {_QDRANT_CLEANUP_TABLE}
            WHERE old_user_id = ? AND new_user_id = ? AND memory_collection = ?
            """,
            (old_user_id, new_user_id, memory_collection),
        )


def _retry_pending_qdrant_cleanups(conn: sqlite3.Connection) -> int:
    table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (_QDRANT_CLEANUP_TABLE,),
    ).fetchone()
    if not table_exists:
        return 0

    rows = conn.execute(
        f"""
        SELECT old_user_id, new_user_id, memory_collection
        FROM {_QDRANT_CLEANUP_TABLE}
        ORDER BY created_at, old_user_id
        """
    ).fetchall()
    cleaned = 0
    for row in rows:
        old_user_id, new_user_id, memory_collection = row[0], row[1], row[2]
        old_exists = conn.execute(
            "SELECT 1 FROM users WHERE id = ?", (old_user_id,)
        ).fetchone()
        new_exists = conn.execute(
            "SELECT 1 FROM users WHERE id = ?", (new_user_id,)
        ).fetchone()
        if old_exists or not new_exists:
            logger.warning(
                "Deferring stale Qdrant cleanup marker %s -> %s: "
                "database identity state is not committed",
                old_user_id,
                new_user_id,
            )
            continue
        try:
            did_cleanup = cleanup_qdrant_legacy_user(
                old_user_id, memory_collection=memory_collection,
            )
        except Exception as exc:
            logger.warning(
                "Could not retry legacy Qdrant cleanup for %s: %s",
                old_user_id,
                exc,
            )
            continue
        if not did_cleanup:
            logger.info(
                "Legacy Qdrant cleanup for %s remains pending until "
                "QDRANT_URL is configured",
                old_user_id,
            )
            continue
        try:
            _clear_qdrant_cleanup(
                conn, old_user_id, new_user_id, memory_collection,
            )
        except Exception as exc:
            conn.rollback()
            logger.warning(
                "Legacy Qdrant data for %s was removed, but its cleanup "
                "marker could not be cleared: %s",
                old_user_id,
                exc,
            )
            continue
        cleaned += 1
    return cleaned


def migrate_user_references(conn: sqlite3.Connection, old_user_id: str, new_user_id: str) -> int:
    """Rewrite every discovered ``user_id`` column in one connection."""
    if old_user_id == new_user_id:
        return 0
    changed = 0
    for table in _tables_with_user_id(conn):
        cursor = conn.execute(
            f"UPDATE {_quote_identifier(table)} SET user_id = ? WHERE user_id = ?",
            (new_user_id, old_user_id),
        )
        changed += max(cursor.rowcount, 0)
    return changed


def _user_data_roots(user_id: str) -> tuple:
    return (
        settings.user_data_dir(user_id),
        settings.base_dir / "data" / "qa_notes" / user_id,
    )


def _preflight_tree_merge(source, target) -> None:
    if source.is_symlink():
        raise RuntimeError(f"Refusing to migrate symlinked user data: {source}")
    if source.is_dir():
        if target.exists() and (target.is_symlink() or not target.is_dir()):
            raise RuntimeError(f"User data type conflict at {target}")
        for child in source.iterdir():
            _preflight_tree_merge(child, target / child.name)
        return
    if not source.is_file():
        raise RuntimeError(f"Refusing to migrate unsupported user data: {source}")
    if not target.exists():
        return
    if target.is_symlink() or not target.is_file():
        raise RuntimeError(f"User data type conflict at {target}")
    if not filecmp.cmp(source, target, shallow=False):
        raise RuntimeError(f"User data content conflict at {target}")


def _copy_missing_tree(source, target, created: list) -> None:
    if target.exists():
        if source.is_dir():
            for child in source.iterdir():
                _copy_missing_tree(child, target / child.name, created)
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    created.append(target)
    if source.is_dir():
        shutil.copytree(source, target)
    else:
        shutil.copy2(source, target)


def _rollback_merged_paths(created: list) -> None:
    for path in reversed(created):
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
        except OSError as exc:
            logger.error("Could not roll back migrated user data %s: %s", path, exc)


def _merge_user_data(old_user_id: str, new_user_id: str) -> list:
    """Merge non-conflicting files and return paths created by this call."""
    pairs = [
        (source, target)
        for source, target in zip(
            _user_data_roots(old_user_id), _user_data_roots(new_user_id)
        )
        if source.exists()
    ]
    for source, target in pairs:
        if not source.is_dir() or source.is_symlink():
            raise RuntimeError(f"Refusing to migrate non-directory user data: {source}")
        _preflight_tree_merge(source, target)

    created = []
    try:
        for source, target in pairs:
            _copy_missing_tree(source, target, created)
    except Exception:
        _rollback_merged_paths(created)
        raise
    return created


def _remove_user_data(user_id: str) -> None:
    for path in _user_data_roots(user_id):
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
        except OSError as exc:
            logger.warning("Could not remove migrated legacy data %s: %s", path, exc)


def migrate_user_id(conn: sqlite3.Connection, old_user_id: str, new_user_id: str) -> int:
    """Migrate DB, files, and configured vector storage without data loss."""
    if old_user_id == new_user_id:
        return 0
    source = conn.execute("SELECT id FROM users WHERE id = ?", (old_user_id,)).fetchone()
    if not source:
        raise RuntimeError(f"Cannot migrate missing user {old_user_id!r}")
    target = conn.execute("SELECT id FROM users WHERE id = ?", (new_user_id,)).fetchone()
    if target:
        raise RuntimeError(
            f"Cannot migrate {old_user_id!r}: target user id {new_user_id!r} is already in use"
        )

    # Apply the DB updates while the transaction is open. This evaluates
    # uniqueness/foreign-key constraints before any new file is created.
    created_paths = []
    vector_migration = None
    cleanup_memory_collection = None
    try:
        reset_stale_transaction(conn)
        conn.execute("BEGIN IMMEDIATE")
        changed = migrate_user_references(conn, old_user_id, new_user_id)
        cursor = conn.execute(
            "UPDATE users SET id = ? WHERE id = ?", (new_user_id, old_user_id)
        )
        if cursor.rowcount != 1:
            raise RuntimeError(f"User {old_user_id!r} disappeared during migration")
        created_paths = _merge_user_data(old_user_id, new_user_id)
        # External vector storage has no distributed transaction with SQLite.
        # Stage a verified new-id copy while retaining all old-id data; only
        # delete the old copy after the SQLite commit succeeds.
        vector_migration = prepare_qdrant_user_migration(
            old_user_id, new_user_id,
        )
        if vector_migration is not None:
            cleanup_memory_collection = vector_migration.memory_collection
            _record_qdrant_cleanup(
                conn,
                old_user_id,
                new_user_id,
                cleanup_memory_collection,
            )
        conn.commit()
    except Exception:
        try:
            reset_stale_transaction(conn)
        finally:
            _rollback_merged_paths(created_paths)
            if vector_migration is not None:
                try:
                    vector_migration.rollback()
                except Exception as exc:
                    # The old-id Qdrant data was never deleted, so even a failed
                    # cleanup cannot lose the authoritative pre-migration copy.
                    logger.error(
                        "Could not roll back staged vector data for %s -> %s: %s",
                        old_user_id,
                        new_user_id,
                        exc,
                    )
        raise

    if vector_migration is not None:
        try:
            vector_migration.finalize()
        except Exception as exc:
            # The committed marker makes this transient failure retryable on
            # every startup without ever touching the new-id namespace.
            logger.warning(
                "Could not remove legacy vector data for %s after migration: %s",
                old_user_id,
                exc,
            )
        else:
            try:
                _clear_qdrant_cleanup(
                    conn,
                    old_user_id,
                    new_user_id,
                    cleanup_memory_collection,
                )
            except Exception as exc:
                conn.rollback()
                logger.warning(
                    "Legacy vector data for %s was removed, but its cleanup "
                    "marker could not be cleared: %s",
                    old_user_id,
                    exc,
                )
    _remove_user_data(old_user_id)
    return changed



def ensure_default_user():
    """Create default user from .env config if not exists."""
    email = settings.default_email.lower().strip()
    uid = _default_user_id(email)
    conn = get_db()
    _retry_pending_qdrant_cleanups(conn)
    existing = conn.execute(
        "SELECT id, password FROM users WHERE email = ?", (email,)
    ).fetchone()
    if existing:
        _reject_public_default_owner_password(existing["password"])
        if existing["id"] != uid:
            migrated = migrate_user_id(conn, existing["id"], uid)
            logger.warning(
                "Default user id migrated from %s to stable id %s for %s (%d rows)",
                existing["id"],
                uid,
                email,
                migrated,
            )
        _repair_existing_user_knowledge(uid)
        return
    collision = conn.execute("SELECT email FROM users WHERE id = ?", (uid,)).fetchone()
    if collision:
        raise RuntimeError(
            f"Stable default user id {uid!r} is already assigned to another account"
        )
    hashed = _hash_password(settings.default_password)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
            (uid, email, hashed, settings.default_name),
        )
    logger.info(f"Default user created: {email} ({uid})")
    _init_user_knowledge(uid)


def create_user(email: str, password: str, name: str = "", invite_code: str = "") -> dict:
    if not settings.allow_registration:
        raise HTTPException(403, "Registration is disabled")
    if settings.invite_code and not hmac.compare_digest(
        invite_code.strip().encode("utf-8"),
        settings.invite_code.encode("utf-8"),
    ):
        raise HTTPException(403, "Invalid invite code")
    email = email.lower().strip()
    if not _EMAIL_PATTERN.match(email):
        raise HTTPException(422, "Invalid email format")
    validate_new_password(password)
    uid = uuid.uuid4().hex
    hashed = _hash_password(password)
    try:
        with write_tx(get_db()) as conn:
            conn.execute(
                "INSERT INTO users (id, email, password, name) VALUES (?, ?, ?, ?)",
                (uid, email, hashed, name.strip()[:50]),
            )
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Email already registered")
    _init_user_knowledge(uid)
    return {"id": uid, "email": email, "name": name.strip()[:50], "is_owner": is_owner(uid)}


def authenticate_user(email: str, password: str) -> dict | None:
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM users WHERE email = ?", (email.lower().strip(),)
    ).fetchone()
    if not row:
        _verify_password(password, _DUMMY_PASSWORD_HASH)
        return None
    if not _verify_password(password, row["password"]):
        return None
    _repair_existing_user_knowledge(row["id"])
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "is_owner": is_owner(row["id"]),
        "_token_version": int(row["token_version"] or 0),
    }


def create_token(user_id: str, token_version: int = 0) -> str:
    expire = datetime.now(timezone.utc) + timedelta(days=JWT_EXPIRE_DAYS)
    return jwt.encode(
        {"sub": user_id, "ver": token_version, "exp": expire},
        settings.jwt_secret,
        algorithm=JWT_ALGORITHM,
    )


def get_current_user(
    cred: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> str:
    """FastAPI dependency — returns user_id string.

    Validates that user_id matches expected format to prevent path traversal.
    """
    try:
        payload = jwt.decode(
            cred.credentials, settings.jwt_secret, algorithms=[JWT_ALGORITHM]
        )
        user_id = payload.get("sub")
        if not isinstance(user_id, str) or not user_id:
            raise HTTPException(401, "Invalid token")
        # Validate user_id format to prevent path traversal attacks
        if not _USER_ID_PATTERN.match(user_id):
            logger.warning(f"Rejected token with invalid user_id format: {user_id!r}")
            raise HTTPException(401, "Invalid token")
        token_version = payload.get("ver", 0)
        if not isinstance(token_version, int) or token_version < 0:
            raise HTTPException(401, "Invalid token")
        try:
            user_record = get_user_by_id(user_id)
        except sqlite3.Error as exc:
            # Authentication must fail closed when the identity store cannot be
            # read. Treating the JWT's own version as authoritative would let a
            # caller choose any `ver` value during a database outage.
            logger.error(
                "Token validation database lookup failed (%s)", type(exc).__name__,
            )
            raise HTTPException(503, "Authentication service unavailable") from exc
        if user_record is None:
            raise HTTPException(401, "Invalid or expired token")
        record_version = user_record.get("_token_version")
        if not isinstance(record_version, int) or record_version < 0:
            logger.error("Token validation record has no valid token_version for user %s", user_id)
            raise HTTPException(503, "Authentication service unavailable")
        if record_version != token_version:
            raise HTTPException(401, "Invalid or expired token")
        # Attach the identity to the request-correlation context so every log line
        # and captured error from here on names the user without each call site
        # having to thread it through.
        request_context.set_user_id(user_id)
        return user_id
    except JWTError:
        raise HTTPException(401, "Invalid or expired token")


def is_owner(user_id: str) -> bool:
    """Whether this user_id is the configured owner/admin account."""
    return user_id == _default_user_id(settings.default_email)


def require_owner(user_id: str = Depends(get_current_user)) -> str:
    """Restrict an endpoint to the configured default/owner account.

    The AI channel pool is global (not per-user); without this, any registered
    user could rewrite everyone's LLM/embedding/ASR config or point traffic at an
    attacker-controlled endpoint. Reduces to a no-op in single-user deployments.
    """
    if not is_owner(user_id):
        raise HTTPException(403, "Owner only")
    return user_id


def get_user_by_id(user_id: str) -> dict | None:
    conn = get_db()
    row = conn.execute(
        "SELECT id, email, name, created_at, token_version FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"], "email": row["email"], "name": row["name"],
        "created_at": row["created_at"], "is_owner": is_owner(row["id"]),
        "_token_version": int(row["token_version"] or 0),
    }


def update_user_profile(
    user_id: str, name: str | None = None, email: str | None = None,
    current_password: str | None = None,
) -> dict:
    conn = get_db()
    normalized_name = name.strip()[:50] if name is not None else None
    normalized_email = email.lower().strip() if email is not None else None

    # Complete validation before starting a write transaction. This prevents a
    # rejected email from leaving a preceding name update pending on the
    # thread-local connection.
    # Email changes are security-sensitive: require proof of the current
    # credential BEFORE checking DEFAULT_EMAIL or email uniqueness so a caller
    # without the current password cannot distinguish taken vs available
    # emails (409 vs 400 enumeration), and compare-and-swap the exact
    # credential/token generation that was verified.
    email_changed = False
    verified_password_hash = None
    verified_token_version = None
    raw_current_email = None
    if normalized_email is not None:
        if not _EMAIL_PATTERN.match(normalized_email):
            raise HTTPException(422, "Invalid email format")
        current = conn.execute(
            "SELECT email, password, token_version FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not current:
            raise HTTPException(404, "User not found")
        raw_current_email = current["email"]
        current_email = (raw_current_email or "").lower().strip()
        email_changed = normalized_email != current_email
        if email_changed:
            if not current_password:
                raise HTTPException(400, "Current password is required to change email")
            if not _verify_password(current_password, current["password"]):
                raise HTTPException(400, "Current password is incorrect")
            verified_password_hash = current["password"]
            verified_token_version = int(current["token_version"] or 0)

        # The owner identity is anchored to DEFAULT_EMAIL (stable-id hash +
        # startup migration in ensure_default_user). Letting the owner move off
        # it, or anyone else onto it, would re-map owner privileges on the next
        # restart — so both directions are blocked here.
        default_email = settings.default_email.lower().strip()
        if is_owner(user_id) and normalized_email != default_email:
            raise HTTPException(400, "Owner email is fixed by DEFAULT_EMAIL in .env; change it there")
        if not is_owner(user_id) and normalized_email == default_email:
            raise HTTPException(409, "Email already in use")
        existing = conn.execute(
            "SELECT id FROM users WHERE email = ? AND id != ?",
            (normalized_email, user_id),
        ).fetchone()
        if existing:
            raise HTTPException(409, "Email already in use")

    assignments = []
    values = []
    if normalized_name is not None:
        assignments.append("name = ?")
        values.append(normalized_name)
    if normalized_email is not None:
        assignments.append("email = ?")
        values.append(normalized_email)
    if email_changed:
        assignments.append("token_version = token_version + 1")

    if assignments:
        where = "id = ?"
        where_values: tuple = (user_id,)
        if email_changed:
            if raw_current_email is None:
                where += " AND email IS NULL AND password = ? AND token_version = ?"
                where_values = (
                    user_id,
                    verified_password_hash,
                    verified_token_version,
                )
            else:
                where += " AND email = ? AND password = ? AND token_version = ?"
                where_values = (
                    user_id,
                    raw_current_email,
                    verified_password_hash,
                    verified_token_version,
                )
        try:
            with write_tx(conn):
                update_result = conn.execute(
                    f"UPDATE users SET {', '.join(assignments)} WHERE {where}",
                    (*values, *where_values),
                )
                if email_changed and update_result.rowcount != 1:
                    raise HTTPException(
                        409,
                        "Account credentials changed during email update; retry with the current password",
                    )
        except sqlite3.IntegrityError as exc:
            error_text = str(exc).lower()
            if (
                normalized_email is not None
                and (
                    getattr(exc, "sqlite_errorcode", None)
                    == sqlite3.SQLITE_CONSTRAINT_UNIQUE
                    or "unique constraint failed" in error_text
                )
            ):
                raise HTTPException(409, "Email already in use") from exc
            raise
    updated = get_user_by_id(user_id)
    if updated is not None:
        updated["_email_changed"] = email_changed
        if email_changed:
            # Token issuance must use the generation written by this exact
            # compare-and-swap, never a later version read after another update.
            updated["_token_version"] = int(verified_token_version or 0) + 1
    return updated


def change_user_password(
    user_id: str, current_password: str, new_password: str,
) -> int | None:
    validate_new_password(new_password)
    conn = get_db()
    row = conn.execute(
        "SELECT password, token_version FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if not row or not _verify_password(current_password, row["password"]):
        return None
    hashed = _hash_password(new_password)
    with write_tx(conn):
        cur = conn.execute(
            "UPDATE users SET password = ?, token_version = token_version + 1 "
            "WHERE id = ? AND password = ?",
            (hashed, user_id, row["password"]),
        )
        if cur.rowcount == 0:
            return None
    return int(row["token_version"] or 0) + 1
