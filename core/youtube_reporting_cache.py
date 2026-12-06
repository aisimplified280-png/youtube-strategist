"""Shared, bounded cache for YouTube Reporting API job discovery.

The channel activity and thumbnail-reach reports use the same Reporting API jobs
catalogue. Reuse its first page across both workflows to avoid bursty duplicate
jobs.list calls and respect the service's per-minute free-request quota.
"""
from __future__ import annotations

import copy
import json
import threading
import time
from typing import Any

_CACHE: dict[int, dict[str, Any]] = {}
_REPORT_LIST_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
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

            params = {"pageSize": 50}
            if entry.get("next_page_token"):
                params["pageToken"] = entry["next_page_token"]
            response = None
            for attempt in range(2):
                try:
                    response = reporting.jobs().list(**params).execute()
                    break
                except Exception as error:
                    status = _status_code(error)
                    reason = _api_error_reason(error)
                    retryable = status == 429 or (
                        status == 403 and reason in {"rateLimitExceeded", "userRateLimitExceeded"}
                    )
                    if retryable and attempt == 0:
                        time.sleep(_retry_after_seconds(error, 2.0))
                        continue
                    if status == 429 or (
                        status == 403 and reason in {
                            "rateLimitExceeded", "userRateLimitExceeded",
                            "quotaExceeded", "dailyLimitExceeded",
                        }
                    ):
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


def remember_reporting_job(
    reporting,
    job: dict[str, Any],
    *,
    ttl_seconds: int = _CACHE_TTL_SECONDS,
) -> None:
    """Add a newly created job to the cached catalogue to prevent duplicate creation."""
    if reporting is None or not isinstance(job, dict) or not job.get("id"):
        return
    key = id(reporting)
    now = time.monotonic()
    with _LOCK:
        entry = _CACHE.get(key)
        if not isinstance(entry, dict) or entry.get("client") is not reporting:
            entry = {
                "client": reporting,
                "jobs": [],
                "next_page_token": None,
                "loaded": True,
                "page_count": 1,
                "expires_at": now + max(30, int(ttl_seconds)),
                "rate_limit_error": None,
                "rate_limit_until": 0.0,
            }
            _CACHE[key] = entry
        jobs = entry.setdefault("jobs", [])
        job_id = str(job["id"])
        existing_index = next(
            (
                index for index, item in enumerate(jobs)
                if isinstance(item, dict) and str(item.get("id") or "") == job_id
            ),
            None,
        )
        if existing_index is None:
            jobs.append(copy.deepcopy(job))
        else:
            jobs[existing_index] = copy.deepcopy(job)
        entry["loaded"] = True
        entry["expires_at"] = now + max(30, int(ttl_seconds))
        if len(_CACHE) > _MAX_CACHE_CLIENTS:
            oldest_key = next(iter(_CACHE))
            if oldest_key != key:
                _CACHE.pop(oldest_key, None)


def _api_error_reason(error: Exception) -> str:
    content = getattr(error, "content", None)
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8", errors="replace")
        except Exception:
            content = ""
    if isinstance(content, str):
        try:
            import json
            payload = json.loads(content)
            errors = (payload.get("error") or {}).get("errors") or []
            if errors and isinstance(errors[0], dict):
                return str(errors[0].get("reason") or "")
            return str((payload.get("error") or {}).get("status") or "")
        except (TypeError, ValueError):
            return ""
    return ""


def _retry_after_seconds(error: Exception, default: float) -> float:
    response = getattr(error, "resp", None)
    value = None
    try:
        value = response.get("Retry-After") if response is not None else None
    except Exception:
        value = None
    try:
        return max(0.0, min(float(value), 5.0)) if value is not None else default
    except (TypeError, ValueError):
        return default


def list_reporting_items(
    resource,
    item_key: str,
    *,
    cache_owner=None,
    cache_namespace: str = "list",
    ttl_seconds: int = _CACHE_TTL_SECONDS,
    max_pages: int = 20,
    **parameters,
) -> list[dict[str, Any]]:
    """List and cache Reporting API pages for one client/query to avoid duplicate bursts.

    The cache is shared by callers in the same process (including multiple feature
    modules using the same reporting client). A 429 or quota response is held briefly
    so parallel callers do not immediately repeat a failing request.
    """
    owner = cache_owner if cache_owner is not None else resource
    try:
        serialized = json.dumps(parameters, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        serialized = repr(sorted(parameters.items()))
    key = (id(owner), str(cache_namespace), str(item_key), serialized)
    now = time.monotonic()

    with _LOCK:
        entry = _REPORT_LIST_CACHE.get(key)
        if not isinstance(entry, dict) or entry.get("owner") is not owner:
            entry = {
                "owner": owner,
                "items": None,
                "expires_at": 0.0,
                "rate_limit_error": None,
                "rate_limit_until": 0.0,
            }
            _REPORT_LIST_CACHE[key] = entry

        cached_error = entry.get("rate_limit_error")
        if cached_error is not None and now < float(entry.get("rate_limit_until") or 0):
            raise cached_error
        if cached_error is not None:
            entry["rate_limit_error"] = None
            entry["rate_limit_until"] = 0.0

        cached_items = entry.get("items")
        if isinstance(cached_items, list) and now < float(entry.get("expires_at") or 0):
            return copy.deepcopy(cached_items)

        items: list[dict[str, Any]] = []
        page_token = None
        page_count = 0
        while True:
            page_parameters = dict(parameters)
            if page_token:
                page_parameters["pageToken"] = page_token

            response = None
            for attempt in range(2):
                try:
                    response = resource.list(**page_parameters).execute()
                    break
                except Exception as error:
                    status = _status_code(error)
                    reason = _api_error_reason(error)
                    retryable = status == 429 or (
                        status == 403 and reason in {"rateLimitExceeded", "userRateLimitExceeded"}
                    )
                    if retryable and attempt == 0:
                        time.sleep(_retry_after_seconds(error, 2.0))
                        continue
                    if status == 429 or (
                        status == 403 and reason in {
                            "rateLimitExceeded", "userRateLimitExceeded",
                            "quotaExceeded", "dailyLimitExceeded",
                        }
                    ):
                        entry["rate_limit_error"] = error
                        entry["rate_limit_until"] = time.monotonic() + _RATE_LIMIT_COOLDOWN_SECONDS
                    raise

            if not isinstance(response, dict):
                raise RuntimeError("YouTube Reporting API returned an invalid list response.")
            values = response.get(item_key) or []
            items.extend(item for item in values if isinstance(item, dict))
            page_token = response.get("nextPageToken")
            page_count += 1
            if not page_token:
                break
            if page_count >= max(1, int(max_pages)):
                raise RuntimeError(
                    "The Reporting API list exceeded the safe pagination window; "
                    "the partial result was not cached."
                )

        entry["items"] = copy.deepcopy(items)
        entry["expires_at"] = time.monotonic() + max(30, int(ttl_seconds))
        if len(_REPORT_LIST_CACHE) > _MAX_CACHE_CLIENTS * 8:
            oldest_key = next(iter(_REPORT_LIST_CACHE))
            if oldest_key != key:
                _REPORT_LIST_CACHE.pop(oldest_key, None)
        return copy.deepcopy(items)


def clear_reporting_job_cache() -> None:
    """Clear the process-local cache; intended for isolated tests."""
    with _LOCK:
        _CACHE.clear()
        _REPORT_LIST_CACHE.clear()
