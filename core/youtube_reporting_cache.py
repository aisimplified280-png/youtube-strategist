"""Shared, bounded cache for YouTube Reporting API job discovery.

The channel activity and thumbnail-reach reports use the same Reporting API jobs
catalogue. Reuse its first page across both workflows to avoid bursty duplicate
jobs.list calls and respect the service's per-minute free-request quota.
"""
from __future__ import annotations

import copy
import threading
import time
from typing import Any

_CACHE: dict[int, dict[str, Any]] = {}
_LOCK = threading.RLock()
_CACHE_TTL_SECONDS = 300
_RATE_LIMIT_COOLDOWN_SECONDS = 60
_MAX_JOB_PAGES = 4
_MAX_CACHE_CLIENTS = 8


def _status_code(error: Exception) -> int | None:
    response = getattr(error, "resp", None)
    status = getattr(response, "status", None)
    if status is None:
        status = getattr(error, "status_code", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _is_active(job: dict[str, Any], report_type_id: str, now: float) -> bool:
    if job.get("reportTypeId") != report_type_id:
        return False
    expires = str(job.get("expireTime") or "").strip()
    if not expires:
        return True
    try:
        from datetime import datetime, timezone
        parsed = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp() > now
    except ValueError:
        return False


def find_active_reporting_job(
    reporting,
    report_type_id: str,
    *,
    ttl_seconds: int = _CACHE_TTL_SECONDS,
    max_pages: int = _MAX_JOB_PAGES,
) -> dict[str, Any] | None:
    """Find a non-expired report job, sharing cached job-list pages across callers.

    A 429 response is held briefly in the local cache so other workflows in the
    same process do not immediately repeat the request. If a bounded page scan
    cannot prove that a job is absent, fail closed rather than create a duplicate.
    """
    if reporting is None:
        raise ValueError("YouTube Reporting API client is required.")
    key = id(reporting)
    now = time.monotonic()

    with _LOCK:
        entry = _CACHE.get(key)
        if not isinstance(entry, dict) or entry.get("client") is not reporting:
            entry = {
                "client": reporting,
                "jobs": [],
                "next_page_token": None,
                "loaded": False,
                "expires_at": 0.0,
                "rate_limit_error": None,
                "rate_limit_until": 0.0,
            }
            _CACHE[key] = entry

        cached_error = entry.get("rate_limit_error")
        if cached_error is not None and now < float(entry.get("rate_limit_until") or 0):
            raise cached_error
        if cached_error is not None:
            entry["rate_limit_error"] = None
            entry["rate_limit_until"] = 0.0

        if entry.get("loaded") and now >= float(entry.get("expires_at") or 0):
            entry.update({
                "jobs": [],
                "next_page_token": None,
                "loaded": False,
                "page_count": 0,
            })

        current_time = time.time()
        while True:
            for job in entry.get("jobs") or []:
                if _is_active(job, report_type_id, current_time):
                    return copy.deepcopy(job)

            if entry.get("loaded") and not entry.get("next_page_token"):
                return None

            page_count = int(entry.get("page_count") or 0)
            if entry.get("loaded") and page_count >= max(1, int(max_pages)):
                raise RuntimeError(
                    "The Reporting API job catalogue is larger than the safe lookup window. "
                    "No new report job was created to avoid duplicating an existing job."
                )

            params = {"maxResults": 50}
            if entry.get("next_page_token"):
                params["pageToken"] = entry["next_page_token"]
            try:
                response = reporting.jobs().list(**params).execute()
            except Exception as error:
                if _status_code(error) == 429:
                    entry["rate_limit_error"] = error
                    entry["rate_limit_until"] = time.monotonic() + _RATE_LIMIT_COOLDOWN_SECONDS
                raise

            if not isinstance(response, dict):
                raise RuntimeError("YouTube Reporting API returned an invalid jobs response.")
            entry.setdefault("jobs", []).extend(
                item for item in (response.get("jobs") or []) if isinstance(item, dict)
            )
            entry["next_page_token"] = response.get("nextPageToken")
            entry["loaded"] = True
            entry["page_count"] = page_count + 1
            entry["expires_at"] = time.monotonic() + max(30, int(ttl_seconds))
            if len(_CACHE) > _MAX_CACHE_CLIENTS:
                oldest_key = next(iter(_CACHE))
                if oldest_key != key:
                    _CACHE.pop(oldest_key, None)


def clear_reporting_job_cache() -> None:
    """Clear the process-local cache; intended for isolated tests."""
    with _LOCK:
        _CACHE.clear()
