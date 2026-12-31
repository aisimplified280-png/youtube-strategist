"""Persistent storage for Creator Growth Agent with owner-scoping and demo-isolation.

Authoritative local database for:
1. Daily briefings (with lock mechanisms for multi-tab/rerun idempotency and lease renewal)
2. Creator preferences, tone, and voice profile
3. Proposals history (accepted, declined, reasons)
4. Ideas & Production pipeline stages
5. AI research radar topics and links with full provenance
6. Channel experiments
"""

import datetime
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple
import logging

from core.supabase_creator_memory import get_creator_memory_store

from core.demo_data import (
    DEMO_CREATOR_PREFERENCES,
    DEMO_PIPELINE_ITEMS,
    DEMO_RADAR_ITEMS,
    DEMO_PROPOSAL_HISTORY,
)

DEFAULT_OWNER_ID = "default_owner"


def _migrate_legacy_db_file_if_needed(target_path: Path):
    """If target DB file does not exist, check for legacy DB files and copy."""
    try:
        if target_path.exists():
            return
        legacy_repo_path = Path(__file__).resolve().parent.parent / "data" / "creator_growth_memory.sqlite3"
        if legacy_repo_path.exists() and legacy_repo_path.stat().st_size > 0:
            import shutil
            target_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(legacy_repo_path, target_path)
    except Exception:
        pass


def get_db_path() -> Path:
    """Return managed database path honoring environment overrides and secrets.
    
    NOTE: On ephemeral platforms (e.g. Streamlit Community Cloud), local container
    storage resets across redeployments. Set CREATOR_GROWTH_DB_PATH to a mounted
    persistent storage volume path or external database for durability.
    """
    env_path = os.environ.get("CREATOR_GROWTH_DB_PATH")
    if not env_path:
        try:
            import streamlit as st
            env_path = getattr(st, "secrets", {}).get("CREATOR_GROWTH_DB_PATH")
        except Exception:
            env_path = None

    if env_path:
        p = Path(env_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        _migrate_legacy_db_file_if_needed(p)
        return p

    durable_dir = Path.home() / ".creator_growth_agent"
    try:
        durable_dir.mkdir(parents=True, exist_ok=True)
        p = durable_dir / "creator_growth_memory.sqlite3"
        _migrate_legacy_db_file_if_needed(p)
        return p
    except Exception:
        fallback = Path(__file__).resolve().parent.parent / "data" / "creator_growth_memory.sqlite3"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback


def get_db_connection(secrets: Optional[Dict[str, Any]] = None) -> sqlite3.Connection:
    """Get a thread-safe connection to the managed SQLite database."""
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    _init_db(conn)
    return conn


def _ensure_columns(conn: sqlite3.Connection, table_name: str, required_columns: Dict[str, str]):
    """Add any missing columns to existing tables for backwards-compatible migration."""
    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({table_name})")
    existing_cols = {row[1] for row in cur.fetchall()}
    for col_name, col_def in required_columns.items():
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")


def _init_db(conn: sqlite3.Connection):
    """Initialize database schemas and migrate columns if not present."""
    with conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_briefings (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL DEFAULT 'default_owner',
                channel_id TEXT NOT NULL,
                run_date TEXT NOT NULL,
                is_demo INTEGER NOT NULL DEFAULT 0,
                created_at_utc TEXT NOT NULL,
                briefing_json TEXT NOT NULL,
                status TEXT NOT NULL
            );
            """
        )
        _ensure_columns(
            conn,
            "daily_briefings",
            {
                "owner_id": "TEXT NOT NULL DEFAULT 'default_owner'",
                "is_demo": "INTEGER NOT NULL DEFAULT 0",
            },
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS briefing_locks (
                lock_key TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL DEFAULT 'default_owner',
                acquired_at_utc TEXT NOT NULL,
                expires_at_epoch REAL NOT NULL,
                owner_token TEXT NOT NULL
            );
            """
        )
        _ensure_columns(
            conn,
            "briefing_locks",
            {"owner_id": "TEXT NOT NULL DEFAULT 'default_owner'"},
        )

        # Check if creator_preferences exists without owner_id column (legacy migration)
        cur = conn.cursor()
        cur.execute("PRAGMA table_info(creator_preferences)")
        pref_cols = {row[1] for row in cur.fetchall()}
        if pref_cols and "owner_id" not in pref_cols:
            conn.execute("ALTER TABLE creator_preferences RENAME TO _legacy_creator_preferences")
            conn.execute(
                """
                CREATE TABLE creator_preferences (
                    owner_id TEXT NOT NULL DEFAULT 'default_owner',
                    pref_key TEXT NOT NULL,
                    pref_value TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (owner_id, pref_key)
                );
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO creator_preferences (owner_id, pref_key, pref_value, updated_at_utc)
                SELECT 'default_owner', pref_key, pref_value, updated_at_utc FROM _legacy_creator_preferences;
                """
            )
            conn.execute("DROP TABLE _legacy_creator_preferences;")
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS creator_preferences (
                    owner_id TEXT NOT NULL DEFAULT 'default_owner',
                    pref_key TEXT NOT NULL,
                    pref_value TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (owner_id, pref_key)
                );
                """
            )
        _ensure_columns(
            conn,
            "creator_preferences",
            {"owner_id": "TEXT NOT NULL DEFAULT 'default_owner'"},
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS proposal_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id TEXT NOT NULL DEFAULT 'default_owner',
                video_id TEXT NOT NULL,
                proposal_digest TEXT NOT NULL,
                status TEXT NOT NULL,
                proposal_json TEXT NOT NULL,
                feedback TEXT,
                updated_at_utc TEXT NOT NULL
            );
            """
        )
        _ensure_columns(
            conn,
            "proposal_history",
            {"owner_id": "TEXT NOT NULL DEFAULT 'default_owner'"},
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS production_pipeline (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL DEFAULT 'default_owner',
                title TEXT NOT NULL,
                stage TEXT NOT NULL,
                target_format TEXT NOT NULL,
                notes TEXT,
                concepts_json TEXT,
                hook_text TEXT,
                updated_at_utc TEXT NOT NULL
            );
            """
        )
        _ensure_columns(
            conn,
            "production_pipeline",
            {"owner_id": "TEXT NOT NULL DEFAULT 'default_owner'"},
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS research_radar (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL DEFAULT 'default_owner',
                title TEXT NOT NULL,
                source_url TEXT NOT NULL,
                category TEXT NOT NULL,
                source_date TEXT,
                retrieved_at_utc TEXT NOT NULL,
                channel_relevance TEXT NOT NULL,
                discovered_date TEXT NOT NULL,
                summary TEXT NOT NULL,
                video_angles_json TEXT NOT NULL,
                status TEXT DEFAULT 'active',
                source_type TEXT DEFAULT 'curated_reference',
                is_live_ingested INTEGER DEFAULT 0
            );
            """
        )
        _ensure_columns(
            conn,
            "research_radar",
            {
                "owner_id": "TEXT NOT NULL DEFAULT 'default_owner'",
                "source_date": "TEXT",
                "retrieved_at_utc": "TEXT DEFAULT ''",
                "channel_relevance": "TEXT DEFAULT ''",
                "discovered_date": "TEXT DEFAULT ''",
                "source_type": "TEXT DEFAULT 'curated_reference'",
                "is_live_ingested": "INTEGER DEFAULT 0",
            },
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS experiments (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL DEFAULT 'default_owner',
                video_id TEXT NOT NULL,
                video_title TEXT NOT NULL,
                proposal_digest TEXT NOT NULL,
                applied_at_utc TEXT NOT NULL,
                baseline_metrics_json TEXT NOT NULL,
                post_metrics_json TEXT,
                hypothesis TEXT,
                outcome_notes TEXT
            );
            """
        )
        _ensure_columns(
            conn,
            "experiments",
            {"owner_id": "TEXT NOT NULL DEFAULT 'default_owner'"},
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS system_metadata (
                meta_key TEXT PRIMARY KEY,
                meta_value TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            );
            """
        )

        # Backfill radar source dates and URLs for authoritative releases
        conn.execute(
            """
            UPDATE research_radar 
            SET source_date = '2024-10-11', 
                source_url = 'https://blog.crewai.com/announcing-crewai-flows/'
            WHERE id = 'radar-crewai-flows';
            """
        )
        conn.execute(
            """
            UPDATE research_radar 
            SET source_date = '2024-09-25'
            WHERE id = 'radar-llama-3.2-edge' AND source_date = '2026-09-25';
            """
        )
        conn.execute(
            """
            UPDATE research_radar 
            SET source_date = '2024-10-03'
            WHERE id = 'radar-gemini-1.5-flash-8b' AND source_date = '2026-10-03';
            """
        )


# --- Legacy Owner Migration ---

def claim_legacy_owner_records(authenticated_owner_id: str) -> Dict[str, Any]:
    """Safely migrate legacy 'default_owner' records to the verified authenticated owner.

    Ensures:
    - Never maps records to demo or unauthenticated visitors.
    - One-time safe operation: once claimed, does not re-map to other owners.
    - Migrates preferences, proposal history, pipeline, radar, briefings, experiments, and locks.
    """
    if not authenticated_owner_id or authenticated_owner_id in (DEFAULT_OWNER_ID, "demo", "demo_owner", "anonymous"):
        return {}

    conn = get_db_connection()
    migrated_counts: Dict[str, Any] = {}
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()

    try:
        with conn:
            cur = conn.cursor()
            cur.execute("SELECT meta_value FROM system_metadata WHERE meta_key = 'legacy_owner_claimed'")
            row = cur.fetchone()
            if row:
                return {"success": False, "already_claimed_by": row[0]}

            # 1. creator_preferences: migrate default_owner preferences if authenticated owner doesn't have them
            cur.execute("SELECT pref_key, pref_value, updated_at_utc FROM creator_preferences WHERE owner_id = ?", (DEFAULT_OWNER_ID,))
            default_prefs = cur.fetchall()
            pref_count = 0
            for p_key, p_val, p_upd in default_prefs:
                cur.execute("SELECT 1 FROM creator_preferences WHERE owner_id = ? AND pref_key = ?", (authenticated_owner_id, p_key))
                if not cur.fetchone():
                    cur.execute(
                        "INSERT OR REPLACE INTO creator_preferences (owner_id, pref_key, pref_value, updated_at_utc) VALUES (?, ?, ?, ?)",
                        (authenticated_owner_id, p_key, p_val, p_upd)
                    )
                    pref_count += 1
            cur.execute("DELETE FROM creator_preferences WHERE owner_id = ?", (DEFAULT_OWNER_ID,))
            migrated_counts["creator_preferences"] = pref_count

            # 2. proposal_history
            cur.execute("UPDATE proposal_history SET owner_id = ? WHERE owner_id = ?", (authenticated_owner_id, DEFAULT_OWNER_ID))
            migrated_counts["proposal_history"] = cur.rowcount

            # 3. production_pipeline
            cur.execute("UPDATE production_pipeline SET owner_id = ? WHERE owner_id = ?", (authenticated_owner_id, DEFAULT_OWNER_ID))
            migrated_counts["production_pipeline"] = cur.rowcount

            # 4. research_radar
            cur.execute("UPDATE research_radar SET owner_id = ? WHERE owner_id = ?", (authenticated_owner_id, DEFAULT_OWNER_ID))
            migrated_counts["research_radar"] = cur.rowcount

            # 5. daily_briefings
            cur.execute("UPDATE daily_briefings SET owner_id = ? WHERE owner_id = ?", (authenticated_owner_id, DEFAULT_OWNER_ID))
            migrated_counts["daily_briefings"] = cur.rowcount

            # 6. experiments
            cur.execute("UPDATE experiments SET owner_id = ? WHERE owner_id = ?", (authenticated_owner_id, DEFAULT_OWNER_ID))
            migrated_counts["experiments"] = cur.rowcount

            # 7. briefing_locks
            cur.execute("UPDATE briefing_locks SET owner_id = ? WHERE owner_id = ?", (authenticated_owner_id, DEFAULT_OWNER_ID))
            migrated_counts["briefing_locks"] = cur.rowcount

            # Record that migration was completed
            cur.execute(
                "INSERT OR REPLACE INTO system_metadata (meta_key, meta_value, updated_at_utc) VALUES ('legacy_owner_claimed', ?, ?)",
                (authenticated_owner_id, now_utc)
            )
            migrated_counts["success"] = True
            migrated_counts["claimed_by"] = authenticated_owner_id
        return migrated_counts
    finally:
        conn.close()


# --- Mutex Lock with Safe Lease Renewal ---

def build_briefing_lock_key(
    channel_id: str,
    run_date: str,
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> str:
    """Create isolated cache and lock key scoped by identity, mode, and date."""
    mode = "demo" if is_demo else "prod"
    owner = "demo" if is_demo else (owner_id or DEFAULT_OWNER_ID)
    return f"briefing_{owner}_{channel_id}_{mode}_{run_date}"


def acquire_briefing_lock(
    lock_key: str = "daily_briefing_lock",
    ttl_seconds: int = 45,
    owner_token: str = "",
    owner_id: Optional[str] = None,
) -> bool:
    """Acquire a temporary mutex lock in SQLite to prevent duplicate runs across reruns/tabs."""
    conn = get_db_connection()
    now_epoch = time.time()
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    oid = owner_id or DEFAULT_OWNER_ID
    try:
        with conn:
            cur = conn.cursor()
            cur.execute("SELECT expires_at_epoch, owner_token FROM briefing_locks WHERE lock_key = ?", (lock_key,))
            row = cur.fetchone()
            if row:
                expires_at, current_owner = row
                if now_epoch < expires_at:
                    if owner_token and current_owner == owner_token:
                        # Refresh existing lock for same owner
                        cur.execute(
                            "UPDATE briefing_locks SET expires_at_epoch = ?, acquired_at_utc = ?, owner_id = ? WHERE lock_key = ?",
                            (now_epoch + ttl_seconds, now_utc, oid, lock_key)
                        )
                        return True
                    return False
                # Expired lock, replace it
                cur.execute(
                    "UPDATE briefing_locks SET acquired_at_utc = ?, expires_at_epoch = ?, owner_token = ?, owner_id = ? WHERE lock_key = ?",
                    (now_utc, now_epoch + ttl_seconds, owner_token, oid, lock_key)
                )
                return True
            else:
                cur.execute(
                    "INSERT INTO briefing_locks (lock_key, owner_id, acquired_at_utc, expires_at_epoch, owner_token) VALUES (?, ?, ?, ?, ?)",
                    (lock_key, oid, now_utc, now_epoch + ttl_seconds, owner_token)
                )
                return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def extend_briefing_lock(
    lock_key: str = "daily_briefing_lock",
    owner_token: str = "",
    extend_seconds: int = 60,
) -> bool:
    """Renew or safely extend the active lock during long operations."""
    if not owner_token:
        return False
    conn = get_db_connection()
    now_epoch = time.time()
    try:
        with conn:
            cur = conn.cursor()
            cur.execute("SELECT expires_at_epoch, owner_token FROM briefing_locks WHERE lock_key = ?", (lock_key,))
            row = cur.fetchone()
            if row:
                expires_at, current_owner = row
                if current_owner == owner_token and now_epoch < expires_at:
                    new_expires = now_epoch + extend_seconds
                    cur.execute(
                        "UPDATE briefing_locks SET expires_at_epoch = ? WHERE lock_key = ?",
                        (new_expires, lock_key)
                    )
                    return True
        return False
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def release_briefing_lock(lock_key: str = "daily_briefing_lock", owner_token: str = "") -> None:
    """Release briefing lock."""
    conn = get_db_connection()
    try:
        with conn:
            if owner_token:
                conn.execute("DELETE FROM briefing_locks WHERE lock_key = ? AND owner_token = ?", (lock_key, owner_token))
            else:
                conn.execute("DELETE FROM briefing_locks WHERE lock_key = ?", (lock_key,))
    except sqlite3.Error:
        pass
    finally:
        conn.close()





def _decode_json(value: Any, default: Any):
    if value in (None, ""):
        return default
    try:
        return json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return default


def _get_creator_memory_instance_id(conn: sqlite3.Connection) -> str:
    """Stable ID for this local SQLite file; protects cloud keys after container resets."""
    row = conn.execute(
        "SELECT meta_value FROM system_metadata WHERE meta_key = 'creator_memory_instance_id'"
    ).fetchone()
    if row and row[0]:
        return str(row[0])
    instance_id = uuid.uuid4().hex
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with conn:
        conn.execute(
            """
            INSERT INTO system_metadata (meta_key, meta_value, updated_at_utc)
            VALUES ('creator_memory_instance_id', ?, ?)
            ON CONFLICT(meta_key) DO NOTHING
            """,
            (instance_id, now),
        )
    row = conn.execute(
        "SELECT meta_value FROM system_metadata WHERE meta_key = 'creator_memory_instance_id'"
    ).fetchone()
    return str(row[0]) if row and row[0] else instance_id


def _creator_memory_records_from_sqlite(conn: sqlite3.Connection, owner_id: str) -> list[dict]:
    """Export durable owner records. Ephemeral briefing locks are intentionally excluded."""
    conn.row_factory = sqlite3.Row
    local_instance_id = _get_creator_memory_instance_id(conn)
    specs = (
        ("preference", "creator_preferences", "pref_key"),
        ("proposal_history", "proposal_history", "id"),
        ("production_pipeline", "production_pipeline", "id"),
        ("research_radar", "research_radar", "id"),
        ("daily_briefing", "daily_briefings", "id"),
        ("experiment", "experiments", "id"),
    )
    result: list[dict] = []
    for record_type, table, key_column in specs:
        rows = conn.execute(
            f"SELECT * FROM {table} WHERE owner_id = ?",
            (owner_id,),
        ).fetchall()
        for row in rows:
            source = dict(row)
            record_key = str(source.get(key_column) or "").strip()
            if not record_key:
                continue
            if record_type == "proposal_history":
                # SQLite integer IDs can restart after an ephemeral container reset.
                record_key = f"{local_instance_id}:{record_key}"
            if record_type == "preference":
                payload = {
                    "pref_key": source.get("pref_key"),
                    "pref_value": source.get("pref_value"),
                    "updated_at_utc": source.get("updated_at_utc"),
                }
            elif record_type == "proposal_history":
                payload = {
                    "id": source.get("id"),
                    "video_id": source.get("video_id"),
                    "proposal_digest": source.get("proposal_digest"),
                    "status": source.get("status"),
                    "proposal": _decode_json(source.get("proposal_json"), {}),
                    "feedback": source.get("feedback") or "",
                    "updated_at": source.get("updated_at_utc"),
                }
            elif record_type == "production_pipeline":
                payload = {
                    "id": source.get("id"),
                    "title": source.get("title"),
                    "stage": source.get("stage"),
                    "target_format": source.get("target_format"),
                    "notes": source.get("notes") or "",
                    "concepts": _decode_json(source.get("concepts_json"), []),
                    "hook_text": source.get("hook_text") or "",
                    "updated_at": source.get("updated_at_utc"),
                }
            elif record_type == "research_radar":
                payload = {
                    "id": source.get("id"),
                    "title": source.get("title"),
                    "source_url": source.get("source_url"),
                    "category": source.get("category"),
                    "source_date": source.get("source_date"),
                    "retrieved_at_utc": source.get("retrieved_at_utc"),
                    "channel_relevance": source.get("channel_relevance") or "",
                    "discovered_date": source.get("discovered_date"),
                    "summary": source.get("summary"),
                    "video_angles": _decode_json(source.get("video_angles_json"), []),
                    "status": source.get("status") or "active",
                    "source_type": source.get("source_type") or "curated_reference",
                    "is_live_ingested": bool(source.get("is_live_ingested")),
                }
            elif record_type == "daily_briefing":
                if bool(source.get("is_demo")):
                    continue
                payload = {
                    "id": source.get("id"),
                    "channel_id": source.get("channel_id"),
                    "run_date": source.get("run_date"),
                    "status": source.get("status"),
                    "created_at_utc": source.get("created_at_utc"),
                    "briefing": _decode_json(source.get("briefing_json"), {}),
                }
            else:  # experiments
                payload = {
                    "id": source.get("id"),
                    "video_id": source.get("video_id"),
                    "video_title": source.get("video_title"),
                    "proposal_digest": source.get("proposal_digest"),
                    "applied_at_utc": source.get("applied_at_utc"),
                    "baseline_metrics": _decode_json(source.get("baseline_metrics_json"), {}),
                    "post_metrics": _decode_json(source.get("post_metrics_json"), {}),
                    "hypothesis": source.get("hypothesis"),
                    "outcome_notes": source.get("outcome_notes"),
                }
            created_at = (
                source.get("created_at_utc")
                or source.get("updated_at_utc")
                or source.get("applied_at_utc")
                or source.get("retrieved_at_utc")
            )
            result.append({
                "record_type": record_type,
                "record_key": record_key,
                "payload": payload,
                "created_at": created_at,
                "updated_at": (
                    source.get("updated_at_utc")
                    or source.get("created_at_utc")
                    or source.get("applied_at_utc")
                    or source.get("retrieved_at_utc")
                ),
            })
    return result


def sync_creator_memory_to_supabase(
    owner_id: str,
    secrets: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Idempotently backfill the verified owner's SQLite memory to Supabase.

    Existing Supabase records win on conflict. The migration marker is written only
    after every batch succeeds, so interrupted imports can be retried safely.
    """
    store = get_creator_memory_store(owner_id, secrets)
    if store is None:
        return {"available": False, "success": False, "reason": "Supabase is not configured for this owner."}
    if not owner_id or owner_id in (DEFAULT_OWNER_ID, "demo", "demo_owner", "anonymous"):
        return {"available": True, "success": False, "reason": "A verified owner is required."}

    conn = get_db_connection()
    try:
        marker = conn.execute(
            "SELECT meta_value FROM system_metadata WHERE meta_key = 'legacy_owner_claimed'"
        ).fetchone()
        claimed_owner = marker[0] if marker else None
        if claimed_owner != owner_id:
            return {
                "available": True,
                "success": False,
                "reason": "SQLite legacy records have not been claimed by this verified owner.",
            }

        existing_sync = conn.execute(
            "SELECT meta_value FROM system_metadata WHERE meta_key = 'creator_memory_sync_complete'"
        ).fetchone()
        pending_sync = conn.execute(
            "SELECT meta_value FROM system_metadata WHERE meta_key = 'creator_memory_sync_pending'"
        ).fetchone()
        is_ready = store.is_backfilled(refresh=True)
        if existing_sync and existing_sync[0] == owner_id and is_ready and not (pending_sync and pending_sync[0] == "1"):
            return {"available": True, "success": True, "skipped": True, "counts": {}}

        records = _creator_memory_records_from_sqlite(conn, owner_id)
        counts: Dict[str, int] = {}
        for item in records:
            record_type = item["record_type"]
            counts[record_type] = counts.get(record_type, 0) + 1

        if is_ready:
            # Reconcile offline/local recovery writes across every durable record type.
            # Cloud metadata timestamps are updated on successful upsert; a newer local
            # timestamp therefore identifies a write that missed Supabase.
            remote_by_type: Dict[str, Dict[str, dict]] = {}
            for record_type in {item["record_type"] for item in records}:
                remote_by_type[record_type] = {
                    row.get("record_key"): row
                    for row in store.list_records(record_type, limit=1000)
                }

            missing_records = []
            repaired_records = 0
            for item in records:
                record_type = item["record_type"]
                record_key = item["record_key"]
                remote = remote_by_type.get(record_type, {}).get(record_key)
                if remote is None:
                    missing_records.append(item)
                    continue

                local_updated = str(
                    item.get("updated_at")
                    or item.get("created_at")
                    or (item.get("payload") or {}).get("updated_at_utc")
                    or (item.get("payload") or {}).get("updated_at")
                    or ""
                )
                remote_updated = str(remote.get("updated_at") or "")
                if local_updated and remote_updated and local_updated > remote_updated:
                    store.upsert_record(record_type, record_key, item.get("payload") or {})
                    repaired_records += 1

            inserted_attempts = store.insert_records_ignoring_existing(missing_records)
            attempted = inserted_attempts + repaired_records
        else:
            attempted = store.insert_records_ignoring_existing(records)

        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        if not is_ready:
            store.upsert_record(
                "migration",
                store.BACKFILL_KEY,
                {
                    "state": "completed",
                    "owner_key": store.owner_key,
                    "completed_at": now,
                    "record_count": len(records),
                    "attempted_count": attempted,
                    "counts_by_type": counts,
                    "source": "sqlite_creator_growth_memory",
                },
            )
        with conn:
            conn.execute(
                """
                INSERT INTO system_metadata (meta_key, meta_value, updated_at_utc)
                VALUES ('creator_memory_sync_complete', ?, ?)
                ON CONFLICT(meta_key) DO UPDATE SET
                    meta_value=excluded.meta_value,
                    updated_at_utc=excluded.updated_at_utc
                """,
                (owner_id, now),
            )
            conn.execute(
                """
                INSERT INTO system_metadata (meta_key, meta_value, updated_at_utc)
                VALUES ('creator_memory_sync_pending', '0', ?)
                ON CONFLICT(meta_key) DO UPDATE SET
                    meta_value='0',
                    updated_at_utc=excluded.updated_at_utc
                """,
                (now,),
            )
        return {
            "available": True,
            "success": True,
            "skipped": False,
            "attempted": attempted,
            "counts": counts,
        }
    except Exception as error:
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO system_metadata (meta_key, meta_value, updated_at_utc)
                    VALUES ('creator_memory_sync_pending', '1', ?)
                    ON CONFLICT(meta_key) DO UPDATE SET
                        meta_value='1',
                        updated_at_utc=excluded.updated_at_utc
                    """,
                    (datetime.datetime.now(datetime.timezone.utc).isoformat(),),
                )
        except Exception:
            pass
        logging.getLogger(__name__).exception("Creator memory backfill failed for verified owner.")
        return {
            "available": True,
            "success": False,
            "reason": f"{type(error).__name__}: {str(error)[:240]}",
        }
    finally:
        conn.close()


def _mark_creator_memory_sync_pending() -> None:
    """Flag a successful local recovery write for retry on the next app visit."""
    try:
        conn = get_db_connection()
        with conn:
            conn.execute(
                """
                INSERT INTO system_metadata (meta_key, meta_value, updated_at_utc)
                VALUES ('creator_memory_sync_pending', '1', ?)
                ON CONFLICT(meta_key) DO UPDATE SET
                    meta_value='1',
                    updated_at_utc=excluded.updated_at_utc
                """,
                (datetime.datetime.now(datetime.timezone.utc).isoformat(),),
            )
        conn.close()
    except Exception:
        logging.getLogger(__name__).warning("Could not mark creator-memory cloud sync for retry.", exc_info=True)


def _ready_creator_memory_store(owner_id: Optional[str]):
    """Return the durable store only after the owner-scoped SQLite import is complete."""
    try:
        store = get_creator_memory_store(owner_id)
        if store is None:
            return None
        if store.is_backfilled():
            return store
        # The app will retry a not-yet-complete import on a later session.
        _mark_creator_memory_sync_pending()
    except Exception:
        # Keep the local write as recovery, but remember that it may not have
        # reached Supabase so the next app session retries reconciliation.
        _mark_creator_memory_sync_pending()
        logging.getLogger(__name__).warning(
            "Creator memory cloud store is unavailable; using local recovery data.",
            exc_info=True,
        )
    return None

def _creator_memory_timestamp_key(value: Any) -> tuple:
    """Comparable UTC timestamp key for choosing the newest recovery/cloud copy."""
    if not value:
        return (0, "")
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
        return (1, parsed.timestamp())
    except (TypeError, ValueError, OverflowError):
        return (0, str(value))


def _read_remote_creator_records(
    owner_id: Optional[str],
    record_type: str,
    *,
    limit: int = 1000,
) -> Optional[list[dict]]:
    """Merge cloud records with local recovery writes, preferring the newest copy.

    This keeps local-only writes visible during a temporary Supabase outage, even
    when the cloud already contains other records of the same type.
    """
    remote = _ready_creator_memory_store(owner_id)
    if remote is None:
        return None
    try:
        remote_rows = remote.list_records(record_type, limit=max(1, min(int(limit), 1000)))
    except Exception:
        logging.getLogger(__name__).warning(
            "Creator memory read failed for %s; using local recovery data.",
            record_type,
            exc_info=True,
        )
        return None

    merged: Dict[str, dict] = {}
    for row in remote_rows or []:
        key = str(row.get("record_key") or "").strip()
        if key:
            merged[key] = row

    oid = str(owner_id or "").strip()
    if oid and oid not in (DEFAULT_OWNER_ID, "demo", "demo_owner", "anonymous"):
        conn = None
        try:
            conn = get_db_connection()
            local_rows = _creator_memory_records_from_sqlite(conn, oid)
            for local_row in local_rows:
                if local_row.get("record_type") != record_type:
                    continue
                key = str(local_row.get("record_key") or "").strip()
                if not key:
                    continue
                cloud_row = merged.get(key)
                local_time = _creator_memory_timestamp_key(
                    local_row.get("updated_at") or local_row.get("created_at")
                )
                cloud_time = _creator_memory_timestamp_key(
                    (cloud_row or {}).get("updated_at")
                    or ((cloud_row or {}).get("payload") or {}).get("updated_at")
                    or ((cloud_row or {}).get("payload") or {}).get("updated_at_utc")
                )
                if cloud_row is None or local_time > cloud_time:
                    merged[key] = {
                        "record_key": key,
                        "payload": local_row.get("payload") or {},
                        "created_at": local_row.get("created_at"),
                        "updated_at": local_row.get("updated_at") or local_row.get("created_at"),
                    }
        except Exception:
            logging.getLogger(__name__).warning(
                "Could not merge local recovery records for %s.",
                record_type,
                exc_info=True,
            )
        finally:
            if conn is not None:
                conn.close()

    rows = list(merged.values())
    rows.sort(
        key=lambda row: _creator_memory_timestamp_key(
            row.get("updated_at")
            or ((row.get("payload") or {}).get("updated_at"))
            or ((row.get("payload") or {}).get("updated_at_utc"))
        ),
        reverse=True,
    )
    return rows[:max(1, min(int(limit), 1000))]


def _write_remote_creator_record(
    owner_id: Optional[str],
    record_type: str,
    record_key: str,
    payload: Dict[str, Any],
) -> None:
    """Mirror a successful local write to Supabase without breaking the local recovery path."""
    remote = _ready_creator_memory_store(owner_id)
    if remote is None:
        return
    try:
        remote.upsert_record(record_type, str(record_key), payload or {})
    except Exception:
        logging.getLogger(__name__).exception(
            "Creator %s record was saved locally but its Supabase mirror failed.",
            record_type,
        )
        _mark_creator_memory_sync_pending()



# --- Daily Briefings Persistence ---

def get_latest_daily_briefing(
    channel_id: str,
    run_date: Optional[str] = None,
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> Optional[Dict[str, Any]]:
    """Retrieve the latest successfully generated daily briefing.
    
    Ensures demo briefings cannot be returned to production sessions.
    Demo mode never reads owner's creator database.
    """
    if is_demo:
        return None

    oid = owner_id or DEFAULT_OWNER_ID
    remote_rows = _read_remote_creator_records(owner_id, "daily_briefing", limit=1000)
    if remote_rows is not None:
        matches = []
        for remote_row in remote_rows:
            payload = remote_row.get("payload") or {}
            if payload.get("channel_id") != channel_id or payload.get("status") != "ready":
                continue
            if run_date and payload.get("run_date") != run_date:
                continue
            briefing = payload.get("briefing")
            if isinstance(briefing, dict) and briefing:
                matches.append((
                    str(payload.get("created_at_utc") or remote_row.get("updated_at") or ""),
                    briefing,
                ))
        if matches:
            matches.sort(key=lambda item: item[0], reverse=True)
            return matches[0][1]

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        if run_date:
            cur.execute(
                """
                SELECT briefing_json FROM daily_briefings 
                WHERE channel_id = ? AND owner_id = ? AND run_date = ? AND is_demo = 0 AND status = 'ready' 
                ORDER BY created_at_utc DESC LIMIT 1
                """,
                (channel_id, oid, run_date)
            )
        else:
            cur.execute(
                """
                SELECT briefing_json FROM daily_briefings 
                WHERE channel_id = ? AND owner_id = ? AND is_demo = 0 AND status = 'ready' 
                ORDER BY created_at_utc DESC LIMIT 1
                """,
                (channel_id, oid)
            )
        row = cur.fetchone()
        if row and row[0]:
            return json.loads(row[0])
        return None
    except Exception:
        return None
    finally:
        conn.close()


def save_daily_briefing(
    briefing_id: str,
    channel_id: str,
    run_date: str,
    briefing_dict: Dict[str, Any],
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> None:
    """Save completed daily briefing to SQLite.
    
    Demo mode must never write to the owner's database.
    """
    if is_demo:
        # Isolated: Demo briefings are not stored in owner's database
        return

    oid = owner_id or DEFAULT_OWNER_ID
    conn = get_db_connection()
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO daily_briefings (id, owner_id, channel_id, run_date, is_demo, created_at_utc, briefing_json, status)
                VALUES (?, ?, ?, ?, 0, ?, ?, 'ready')
                """,
                (briefing_id, oid, channel_id, run_date, now_utc, json.dumps(briefing_dict))
            )
    finally:
        conn.close()

    _write_remote_creator_record(
        owner_id,
        "daily_briefing",
        briefing_id,
        {
            "id": briefing_id,
            "channel_id": channel_id,
            "run_date": run_date,
            "status": "ready",
            "created_at_utc": now_utc,
            "briefing": briefing_dict or {},
        },
    )


# --- Creator Preferences & Voice Profile ---

def get_creator_preferences(
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> Dict[str, Any]:
    """Load creator preferences and voice guidelines.
    
    In Demo Mode, returns isolated demo preferences without reading owner data.
    """
    if is_demo:
        return DEMO_CREATOR_PREFERENCES.copy()

    oid = owner_id or DEFAULT_OWNER_ID
    prefs: Dict[str, Any] = DEMO_CREATOR_PREFERENCES.copy()
    remote_rows = _read_remote_creator_records(owner_id, "preference", limit=1000)
    if remote_rows is not None:
        for row in remote_rows:
            payload = row.get("payload") or {}
            key = payload.get("pref_key") or row.get("record_key")
            if key:
                prefs[str(key)] = payload.get("pref_value", "")
        return prefs

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT pref_key, pref_value FROM creator_preferences WHERE owner_id = ?", (oid,))
        for k, v in cur.fetchall():
            prefs[k] = v
        return prefs
    finally:
        conn.close()


def set_creator_preference(
    key: str,
    value: str,
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> None:
    """Store or update an owner's creator preference.
    
    Demo Mode must never modify owner preferences.
    """
    if is_demo:
        raise PermissionError("Demo Mode cannot modify owner creator preferences.")

    oid = owner_id or DEFAULT_OWNER_ID
    conn = get_db_connection()
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO creator_preferences (owner_id, pref_key, pref_value, updated_at_utc)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (owner_id, pref_key) DO UPDATE SET
                    pref_value = excluded.pref_value,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (oid, key, value, now_utc)
            )
    finally:
        conn.close()

    remote = _ready_creator_memory_store(owner_id)
    if remote is not None:
        try:
            remote.upsert_record(
                "preference",
                key,
                {"pref_key": key, "pref_value": value, "updated_at_utc": now_utc},
            )
        except Exception:
            logging.getLogger(__name__).exception(
                "Creator preference saved locally but cloud sync failed."
            )
            _mark_creator_memory_sync_pending()


# --- Proposal History (Accepted/Declined Tracking) ---

def record_proposal_decision(
    video_id: str,
    proposal_digest: str,
    status: str,
    proposal_dict: Dict[str, Any],
    feedback: str = "",
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> None:
    """Record an owner acceptance, decline, or modification with reason.
    
    Demo Mode must never write to owner proposal history.
    """
    if is_demo:
        raise PermissionError("Demo Mode cannot record proposal decisions to creator database.")

    oid = owner_id or DEFAULT_OWNER_ID
    conn = get_db_connection()
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO proposal_history (owner_id, video_id, proposal_digest, status, proposal_json, feedback, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (oid, video_id, proposal_digest, status, json.dumps(proposal_dict), feedback, now_utc)
            )
            record_id = str(cursor.lastrowid)
            local_instance_id = _get_creator_memory_instance_id(conn)
    finally:
        conn.close()

    remote = _ready_creator_memory_store(owner_id)
    if remote is not None:
        try:
            remote.upsert_record(
                "proposal_history",
                f"{local_instance_id}:{record_id}",
                {
                    "id": int(record_id),
                    "local_database_instance_id": local_instance_id,
                    "video_id": video_id,
                    "proposal_digest": proposal_digest,
                    "status": status,
                    "proposal": proposal_dict or {},
                    "feedback": feedback or "",
                    "updated_at": now_utc,
                },
            )
        except Exception:
            logging.getLogger(__name__).exception(
                "Proposal decision saved locally but cloud sync failed."
            )
            _mark_creator_memory_sync_pending()


def get_recent_proposal_history(
    limit: int = 20,
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> List[Dict[str, Any]]:
    """Retrieve history of proposals and creator responses.
    
    Demo Mode returns static in-memory fixtures.
    """
    if is_demo:
        return [item.copy() for item in DEMO_PROPOSAL_HISTORY[:limit]]

    oid = owner_id or DEFAULT_OWNER_ID
    remote_rows = _read_remote_creator_records(
        owner_id,
        "proposal_history",
        limit=max(1, min(int(limit), 1000)),
    )
    if remote_rows is not None:
        items = []
        for row in remote_rows:
            payload = row.get("payload") or {}
            items.append({
                "id": payload.get("id", row.get("record_key")),
                "video_id": payload.get("video_id"),
                "proposal_digest": payload.get("proposal_digest"),
                "status": payload.get("status"),
                "proposal": payload.get("proposal") or {},
                "feedback": payload.get("feedback") or "",
                "updated_at": payload.get("updated_at") or row.get("updated_at"),
            })
        return items[:max(1, int(limit))]

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, video_id, proposal_digest, status, proposal_json, feedback, updated_at_utc
            FROM proposal_history WHERE owner_id = ? ORDER BY id DESC LIMIT ?
            """,
            (oid, limit)
        )
        rows = cur.fetchall()
        items = []
        for r in rows:
            items.append({
                "id": r[0],
                "video_id": r[1],
                "proposal_digest": r[2],
                "status": r[3],
                "proposal": json.loads(r[4]) if r[4] else {},
                "feedback": r[5] or "",
                "updated_at": r[6],
            })
        return items
    finally:
        conn.close()


# --- Production Pipeline ---

def get_pipeline_items(
    stage: Optional[str] = None,
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> List[Dict[str, Any]]:
    """Get content items in production pipeline.
    
    Demo Mode returns static in-memory fixtures without reading owner data.
    """
    if is_demo:
        items = [item.copy() for item in DEMO_PIPELINE_ITEMS]
        if stage:
            items = [it for it in items if it.get("stage") == stage]
        return items

    oid = owner_id or DEFAULT_OWNER_ID
    remote_rows = _read_remote_creator_records(owner_id, "production_pipeline", limit=1000)
    if remote_rows is not None:
        remote_items = []
        for remote_row in remote_rows:
            payload = remote_row.get("payload") or {}
            if stage and payload.get("stage") != stage:
                continue
            if payload.get("id") or remote_row.get("record_key"):
                remote_items.append({
                    **payload,
                    "id": payload.get("id") or remote_row.get("record_key"),
                    "title": payload.get("title") or "",
                    "stage": payload.get("stage") or "idea",
                    "target_format": payload.get("target_format") or "long",
                    "notes": payload.get("notes") or "",
                    "concepts": payload.get("concepts") or [],
                    "hook_text": payload.get("hook_text") or "",
                    "updated_at": payload.get("updated_at") or remote_row.get("updated_at") or "",
                })
        if remote_items:
            remote_items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
            return remote_items

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        if stage:
            cur.execute(
                """
                SELECT id, title, stage, target_format, notes, concepts_json, hook_text, updated_at_utc 
                FROM production_pipeline WHERE owner_id = ? AND stage = ? ORDER BY updated_at_utc DESC
                """,
                (oid, stage)
            )
        else:
            cur.execute(
                """
                SELECT id, title, stage, target_format, notes, concepts_json, hook_text, updated_at_utc 
                FROM production_pipeline WHERE owner_id = ? ORDER BY updated_at_utc DESC
                """,
                (oid,)
            )
        rows = cur.fetchall()
        items = []
        for r in rows:
            items.append({
                "id": r[0],
                "title": r[1],
                "stage": r[2],
                "target_format": r[3],
                "notes": r[4] or "",
                "concepts": json.loads(r[5]) if r[5] else [],
                "hook_text": r[6] or "",
                "updated_at": r[7],
            })
        return items
    finally:
        conn.close()


def save_pipeline_item(
    item_id: str,
    title: str,
    stage: str,
    target_format: str = "long",
    notes: str = "",
    concepts: Optional[List[Dict[str, Any]]] = None,
    hook_text: str = "",
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> None:
    """Insert or update a pipeline item.
    
    Demo Mode must never write to owner pipeline storage.
    """
    if is_demo:
        raise PermissionError("Demo Mode cannot modify production pipeline storage.")

    oid = owner_id or DEFAULT_OWNER_ID
    conn = get_db_connection()
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO production_pipeline 
                (id, owner_id, title, stage, target_format, notes, concepts_json, hook_text, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (item_id, oid, title, stage, target_format, notes, json.dumps(concepts or []), hook_text, now_utc)
            )
    finally:
        conn.close()

    _write_remote_creator_record(
        owner_id,
        "production_pipeline",
        item_id,
        {
            "id": item_id,
            "title": title,
            "stage": stage,
            "target_format": target_format,
            "notes": notes or "",
            "concepts": concepts or [],
            "hook_text": hook_text or "",
            "updated_at": now_utc,
        },
    )


def update_pipeline_stage(
    item_id: str,
    new_stage: str,
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> None:
    """Move pipeline item to new stage.
    
    Demo Mode must never modify owner pipeline storage.
    """
    if is_demo:
        raise PermissionError("Demo Mode cannot modify production pipeline storage.")

    oid = owner_id or DEFAULT_OWNER_ID
    conn = get_db_connection()
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    updated_row = None
    try:
        with conn:
            conn.execute(
                "UPDATE production_pipeline SET stage = ?, updated_at_utc = ? WHERE id = ? AND owner_id = ?",
                (new_stage, now_utc, item_id, oid)
            )
            updated_row = conn.execute(
                """
                SELECT id, title, stage, target_format, notes, concepts_json, hook_text, updated_at_utc
                FROM production_pipeline WHERE id = ? AND owner_id = ?
                """,
                (item_id, oid),
            ).fetchone()
    finally:
        conn.close()

    if updated_row:
        # Preserve Gemini's extended script/storyboard/asset fields when the
        # owner moves a card through the visual production board.
        remote_payload = {}
        remote = _ready_creator_memory_store(owner_id)
        if remote is not None:
            try:
                current_record = remote.get_record("production_pipeline", item_id)
                if current_record and isinstance(current_record.get("payload"), dict):
                    remote_payload = current_record["payload"]
            except Exception:
                logging.getLogger(__name__).warning(
                    "Could not read extended content-plan fields before stage update.",
                    exc_info=True,
                )
        owner_review_status = (
            "approved_to_upload" if new_stage == "approved_to_upload"
            else "uploaded" if new_stage == "uploaded"
            else "published" if new_stage == "published"
            else "not_reviewed"
        )
        _write_remote_creator_record(
            owner_id,
            "production_pipeline",
            item_id,
            {
                **remote_payload,
                "id": updated_row[0],
                "title": updated_row[1],
                "stage": updated_row[2],
                "owner_review_status": owner_review_status,
                "target_format": updated_row[3],
                "notes": updated_row[4] or "",
                "concepts": _decode_json(updated_row[5], []),
                "hook_text": updated_row[6] or "",
                "updated_at": updated_row[7],
            },
        )
    else:
        # Gemini MCP plans are created directly in Supabase and may not yet
        # have a corresponding legacy SQLite row. Owner actions must still
        # advance those plans without replacing their extended payload.
        remote = _ready_creator_memory_store(owner_id)
        if remote is not None:
            current_record = remote.get_record("production_pipeline", item_id)
            if current_record and isinstance(current_record.get("payload"), dict):
                payload = dict(current_record["payload"])
                owner_review_status = (
                    "approved_to_upload" if new_stage == "approved_to_upload"
                    else "uploaded" if new_stage == "uploaded"
                    else "published" if new_stage == "published"
                    else "not_reviewed"
                )
                payload.update({
                    "stage": new_stage,
                    "owner_review_status": owner_review_status,
                    "updated_at": now_utc,
                })
                remote.upsert_record("production_pipeline", item_id, payload)
            else:
                raise LookupError("The requested content plan was not found in persistent memory.")
        else:
            raise RuntimeError(
                "The content plan has no local recovery row and persistent cloud memory is unavailable."
            )


# --- AI Research Radar ---

def get_radar_items(
    status: str = "active",
    limit: int = 15,
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> List[Dict[str, Any]]:
    """Retrieve trending radar items.
    
    In Demo Mode, returns isolated in-memory radar items.
    Items retrieved from database are explicitly marked with is_cached=True.
    """
    if is_demo:
        return [item.copy() for item in DEMO_RADAR_ITEMS[:limit]]

    oid = owner_id or DEFAULT_OWNER_ID
    remote_rows = _read_remote_creator_records(owner_id, "research_radar", limit=1000)
    if remote_rows is not None:
        remote_items = []
        for remote_row in remote_rows:
            payload = remote_row.get("payload") or {}
            if payload.get("status", "active") != status:
                continue
            if payload.get("id") or remote_row.get("record_key"):
                remote_items.append({
                    "id": payload.get("id") or remote_row.get("record_key"),
                    "title": payload.get("title") or "",
                    "source_url": payload.get("source_url") or "",
                    "category": payload.get("category") or "",
                    "source_date": payload.get("source_date"),
                    "retrieved_at_utc": payload.get("retrieved_at_utc"),
                    "channel_relevance": payload.get("channel_relevance") or "",
                    "summary": payload.get("summary") or "",
                    "video_angles": payload.get("video_angles") or [],
                    "status": payload.get("status") or "active",
                    "discovered_date": payload.get("discovered_date") or "",
                    "source_type": payload.get("source_type") or "curated_reference",
                    "is_live_ingested": bool(payload.get("is_live_ingested")),
                    "is_cached": True,
                })
        if remote_items:
            remote_items.sort(key=lambda item: str(item.get("discovered_date") or ""), reverse=True)
            return remote_items[:max(1, int(limit))]

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, title, source_url, category, source_date, retrieved_at_utc, channel_relevance, summary, video_angles_json, status, discovered_date, source_type, is_live_ingested 
            FROM research_radar WHERE owner_id = ? AND status = ? ORDER BY discovered_date DESC LIMIT ?
            """,
            (oid, status, limit)
        )
        rows = cur.fetchall()
        items = []
        for r in rows:
            items.append({
                "id": r[0],
                "title": r[1],
                "source_url": r[2],
                "category": r[3],
                "source_date": r[4],
                "retrieved_at_utc": r[5],
                "channel_relevance": r[6],
                "summary": r[7],
                "video_angles": json.loads(r[8]) if r[8] else [],
                "status": r[9],
                "discovered_date": r[10] if len(r) > 10 else "",
                "source_type": r[11] if len(r) > 11 and r[11] else "curated_reference",
                "is_live_ingested": bool(r[12]) if len(r) > 12 and r[12] is not None else False,
                "is_cached": True,
            })
        return items
    finally:
        conn.close()


def save_radar_item(
    item_id: str,
    title: str,
    source_url: str,
    category: str,
    summary: str,
    video_angles: List[Dict[str, Any]],
    discovered_date: Optional[str] = None,
    source_date: Optional[str] = None,
    retrieved_at_utc: Optional[str] = None,
    channel_relevance: str = "",
    source_type: str = "curated_reference",
    is_live_ingested: bool = False,
    owner_id: Optional[str] = None,
    is_demo: bool = False,
) -> None:
    """Add item to research radar with full provenance.
    
    Demo Mode must never modify owner research records.
    """
    if is_demo:
        raise PermissionError("Demo Mode cannot modify research radar storage.")

    oid = owner_id or DEFAULT_OWNER_ID
    conn = get_db_connection()
    date_str = discovered_date or datetime.date.today().isoformat()
    now_utc = retrieved_at_utc or datetime.datetime.now(datetime.timezone.utc).isoformat()
    src_date = source_date or date_str
    try:
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO research_radar 
                (id, owner_id, title, source_url, category, source_date, retrieved_at_utc, channel_relevance, discovered_date, summary, video_angles_json, status, source_type, is_live_ingested)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (item_id, oid, title, source_url, category, src_date, now_utc, channel_relevance, date_str, summary, json.dumps(video_angles), source_type, 1 if is_live_ingested else 0)
            )
    finally:
        conn.close()

    _write_remote_creator_record(
        owner_id,
        "research_radar",
        item_id,
        {
            "id": item_id,
            "title": title,
            "source_url": source_url,
            "category": category,
            "source_date": src_date,
            "retrieved_at_utc": now_utc,
            "channel_relevance": channel_relevance or "",
            "discovered_date": date_str,
            "summary": summary,
            "video_angles": video_angles or [],
            "status": "active",
            "source_type": source_type or "curated_reference",
            "is_live_ingested": bool(is_live_ingested),
        },
    )
