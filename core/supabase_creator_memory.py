"""Owner-scoped server-only Supabase storage for creator memory.

The Supabase service-role key must remain in trusted Python code and is never
sent to the browser. The SQLite database remains a local recovery mirror.
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from typing import Any, Optional

import requests

from core.http import create_pooled_session


class CreatorMemoryStoreError(RuntimeError):
    """Raised when durable creator-memory persistence fails."""


class SupabaseCreatorMemoryStore:
    TABLE = "creator_memory_records"
    BACKFILL_KEY = "sqlite_backfill_v1"

    def __init__(
        self,
        url: str,
        service_role_key: str,
        owner_id: str,
        *,
        timeout: int = 15,
    ):
        if not url or not service_role_key or not owner_id:
            raise ValueError("Supabase URL, service key and verified owner are required.")
        self.url = url.rstrip("/")
        self.key = service_role_key
        # Match the owner key used by SupabasePersistentStore; never persist raw Google IDs.
        self.owner_key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        self.timeout = max(3, min(int(timeout), 30))
        self.session = create_pooled_session()
        self._ready_cache: Optional[bool] = None

    def _request(
        self,
        method: str,
        *,
        params: Optional[dict] = None,
        payload: Any = None,
        prefer: Optional[str] = None,
    ):
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        if prefer:
            headers["Prefer"] = prefer
        try:
            response = self.session.request(
                method,
                f"{self.url}/rest/v1/{self.TABLE}",
                headers=headers,
                params=params,
                json=payload,
                timeout=self.timeout,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            detail = ""
            if getattr(exc, "response", None) is not None:
                detail = (exc.response.text or "")[:300]
            raise CreatorMemoryStoreError(
                f"Creator memory sync failed: {detail or type(exc).__name__}"
            ) from exc
        if not response.content:
            return []
        try:
            return response.json()
        except ValueError:
            return []

    def list_records(self, record_type: str, *, limit: int = 500) -> list[dict]:
        safe_limit = max(1, min(int(limit), 1000))
        return self._request(
            "GET",
            params={
                "owner_key": f"eq.{self.owner_key}",
                "record_type": f"eq.{record_type}",
                "select": "record_key,payload,created_at,updated_at",
                "order": "updated_at.desc",
                "limit": str(safe_limit),
            },
        )

    def get_record(self, record_type: str, record_key: str) -> Optional[dict]:
        rows = self._request(
            "GET",
            params={
                "owner_key": f"eq.{self.owner_key}",
                "record_type": f"eq.{record_type}",
                "record_key": f"eq.{record_key}",
                "select": "record_key,payload,created_at,updated_at",
                "limit": "1",
            },
        )
        return rows[0] if rows else None

    def upsert_record(self, record_type: str, record_key: str, payload: dict) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._request(
            "POST",
            params={"on_conflict": "owner_key,record_type,record_key"},
            payload={
                "owner_key": self.owner_key,
                "record_type": record_type,
                "record_key": str(record_key),
                "payload": payload or {},
                "updated_at": now,
            },
            prefer="resolution=merge-duplicates,return=minimal",
        )
        if record_type == "migration" and record_key == self.BACKFILL_KEY:
            marker = (payload or {}).get("state") == "completed"
            self._ready_cache = marker

    def insert_records_ignoring_existing(self, records: list[dict], *, chunk_size: int = 100) -> int:
        """Idempotent import: existing cloud rows always win over backup rows."""
        inserted = 0
        safe_chunk = max(1, min(int(chunk_size), 100))
        now = datetime.now(timezone.utc).isoformat()
        for offset in range(0, len(records), safe_chunk):
            chunk = records[offset:offset + safe_chunk]
            if not chunk:
                continue
            payload = [
                {
                    "owner_key": self.owner_key,
                    "record_type": item["record_type"],
                    "record_key": str(item["record_key"]),
                    "payload": item.get("payload") or {},
                    "created_at": item.get("created_at") or now,
                    "updated_at": item.get("updated_at") or now,
                }
                for item in chunk
            ]
            self._request(
                "POST",
                params={"on_conflict": "owner_key,record_type,record_key"},
                payload=payload,
                prefer="resolution=ignore-duplicates,return=minimal",
            )
            inserted += len(payload)
        return inserted

    def is_backfilled(self, *, refresh: bool = False) -> bool:
        if self._ready_cache is not None and not refresh:
            return self._ready_cache
        row = self.get_record("migration", self.BACKFILL_KEY)
        self._ready_cache = bool(
            row
            and isinstance(row.get("payload"), dict)
            and row["payload"].get("state") == "completed"
        )
        return self._ready_cache


def _read_runtime_secrets() -> dict:
    try:
        import streamlit as st
        return st.secrets
    except Exception:
        return {}


def get_creator_memory_store(
    owner_id: Optional[str],
    secrets: Optional[dict] = None,
) -> Optional[SupabaseCreatorMemoryStore]:
    """Build a store only for a verified owner and server-side service key."""
    owner = str(owner_id or "").strip()
    if not owner or owner in {"default_owner", "anonymous", "demo", "demo_owner"}:
        return None

    values = secrets if secrets is not None else _read_runtime_secrets()
    try:
        cfg = values.get("supabase", {}) if hasattr(values, "get") else {}
        url = str(
            os.environ.get("SUPABASE_URL")
            or (cfg.get("url") if hasattr(cfg, "get") else "")
            or (values.get("SUPABASE_URL", "") if hasattr(values, "get") else "")
        ).strip()
        key = str(
            os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
            or (cfg.get("service_role_key") if hasattr(cfg, "get") else "")
            or (values.get("SUPABASE_SERVICE_ROLE_KEY", "") if hasattr(values, "get") else "")
            or (values.get("service_role_key", "") if hasattr(values, "get") else "")
        ).strip()
    except Exception:
        return None
    if not url or not key:
        return None
    return SupabaseCreatorMemoryStore(url, key, owner)
