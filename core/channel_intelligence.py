"""Deterministic YouTube channel intelligence: upload timing, daily cohorts and schedule evidence.

This module deliberately computes facts with Python. LLMs may explain the evidence,
but they never manufacture metrics or move scheduled uploads.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import logging
import random
import re
import time
from email.utils import parsedate_to_datetime
from datetime import date, datetime, timedelta, timezone

from core.youtube_reporting_cache import (
    find_active_reporting_job,
    list_reporting_items,
    remember_reporting_job,
)
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from google.auth.transport.requests import AuthorizedSession

log = logging.getLogger("youtube-channel-intelligence")

DAILY_METRICS = (
    "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
    "likes,comments,shares,subscribersGained,subscribersLost"
)
ANALYTICS_TIMEZONE = "America/Los_Angeles"
DEFAULT_LOCAL_TIMEZONE = "Asia/Kolkata"
MIN_PATTERN_SAMPLE = 5
STRONG_PATTERN_SAMPLE = 10


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _as_number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _chunks(values: list[str], size: int = 100):
    for offset in range(0, len(values), size):
        yield values[offset:offset + size]


def _deduplicate_conflict_rows(
    rows: list[dict[str, Any]],
    conflict_fields: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Keep the latest occurrence of each PostgREST upsert conflict key.

    PostgreSQL rejects a single INSERT ... ON CONFLICT statement when the
    same constrained row appears more than once. Keep malformed rows distinct
    so normal database validation still reports them instead of hiding them.
    """
    if not rows or not conflict_fields:
        return list(rows or [])
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for index, row in enumerate(rows):
        key = tuple(row.get(field) for field in conflict_fields)
        if any(value is None for value in key):
            key = (*key, "__unkeyed_row__", index)
        unique[key] = row
    return list(unique.values())


def time_window(hour: int) -> str:
    if 5 <= hour <= 9:
        return "early_morning"
    if 10 <= hour <= 11:
        return "late_morning"
    if 12 <= hour <= 16:
        return "afternoon"
    if 17 <= hour <= 20:
        return "evening"
    if 21 <= hour <= 23:
        return "night"
    return "overnight"


def enrich_upload_timing(
    video_rows: list[dict[str, Any]],
    *,
    timezone_name: str = DEFAULT_LOCAL_TIMEZONE,
) -> list[dict[str, Any]]:
    """Attach local publish day/hour/window using the actual publishedAt timestamp."""
    local_zone = ZoneInfo(timezone_name)
    result = []
    for source in video_rows or []:
        row = dict(source)
        published = _parse_datetime(row.get("published_at"))
        if published:
            local = published.astimezone(local_zone)
            row.update({
                "published_at_utc": published.isoformat(),
                "published_at_local": local.isoformat(),
                "publish_timezone": timezone_name,
                "publish_weekday_local": local.strftime("%A"),
                "publish_hour_local": local.hour,
                "publish_minute_local": local.minute,
                "publish_time_window": time_window(local.hour),
            })
        else:
            row.update({
                "published_at_utc": None,
                "published_at_local": None,
                "publish_timezone": timezone_name,
                "publish_weekday_local": None,
                "publish_hour_local": None,
                "publish_minute_local": None,
                "publish_time_window": None,
            })
        result.append(row)
    return result


def _reporting_items(
    resource,
    item_key: str,
    *,
    cache_owner=None,
    cache_namespace: str = "list",
    **parameters,
) -> list[dict[str, Any]]:
    return list_reporting_items(
        resource,
        item_key,
        cache_owner=cache_owner,
        cache_namespace=cache_namespace,
        **parameters,
    )


def _get_activity_report_job(reporting):
    """Find or create channel_basic_a3 using shared, bounded Reporting API job discovery."""
    job = find_active_reporting_job(reporting, "channel_basic_a3")
    if job:
        return job, False

    report_types = _reporting_items(
        reporting.reportTypes(), "reportTypes",
        cache_owner=reporting, cache_namespace="report_types",
    )
    if "channel_basic_a3" not in {item.get("id") for item in report_types}:
        raise RuntimeError("YouTube Reporting API does not offer channel_basic_a3 for this channel.")
    job = reporting.jobs().create(
        body={
            "reportTypeId": "channel_basic_a3",
            "name": "AI Simplified Lab daily video activity intelligence",
        }
    ).execute()
    remember_reporting_job(reporting, job)
    return job, True


def _aggregate_reporting_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse channel_basic_a3's country/subscription/live dimensions to video/day."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        video_id = str(row.get("video_id") or "")
        metric_day = str(row.get("date") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) or not metric_day:
            continue
        try:
            date.fromisoformat(metric_day)
        except ValueError:
            continue
        grouped.setdefault((video_id, metric_day), []).append(row)

    output = []
    sum_fields = {
        "views": "views",
        "estimatedMinutesWatched": "watch_time_minutes",
        "likes": "likes",
        "comments": "comments",
        "shares": "shares",
        "subscribersGained": "subscribers_gained",
        "subscribersLost": "subscribers_lost",
    }
    average_fields = {
        "averageViewDuration": "average_view_duration_seconds",
        "averageViewPercentage": "average_view_duration_percentage",
    }
    for (video_id, metric_day), members in grouped.items():
        item: dict[str, Any] = {"video": video_id, "day": metric_day}
        for target, source in sum_fields.items():
            values = []
            for member in members:
                try:
                    value = float(member.get(source) or 0)
                except (TypeError, ValueError):
                    continue
                if value >= 0:
                    values.append(value)
            item[target] = sum(values) if values else None

        total_views = item.get("views") or 0
        for target, source in average_fields.items():
            weighted = []
            for member in members:
                try:
                    value = float(member.get(source))
                    views = float(member.get("views") or 0)
                except (TypeError, ValueError):
                    continue
                if views > 0 and value >= 0:
                    weighted.append((value, views))
            denominator = sum(views for _, views in weighted)
            item[target] = (
                sum(value * views for value, views in weighted) / denominator
                if denominator else None
            )
        output.append(item)
    return output


_REPORT_DOWNLOAD_MAX_ATTEMPTS = 4
_REPORT_DOWNLOAD_LEASE_SECONDS = 600
# Reporting API media downloads can be throttled independently of daily quota.
# Space every report request to avoid bursting multiple immutable files together.
_REPORT_DOWNLOAD_MIN_INTERVAL_SECONDS = 3.0
_LAST_REPORT_DOWNLOAD_AT = 0.0


def _reporting_error_details(response) -> tuple[int | None, str, str | None]:
    """Extract safe HTTP diagnostics without logging report URLs or credentials."""
    status = getattr(response, "status_code", None) or getattr(response, "status", None)
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    reason = ""
    try:
        body = response.json()
        error = body.get("error", {}) if isinstance(body, dict) else {}
        errors = error.get("errors", []) if isinstance(error, dict) else []
        reason = str(errors[0].get("reason") or "") if errors and isinstance(errors[0], dict) else str(error.get("status") or "")
    except Exception:
        pass
    headers = getattr(response, "headers", {}) or {}
    try:
        retry_after = headers.get("Retry-After")
    except Exception:
        retry_after = None
    return status, reason[:80], str(retry_after)[:80] if retry_after is not None else None


def _retry_delay(retry_after: str | None, attempt: int) -> float:
    """Bounded exponential backoff; honor numeric or HTTP-date Retry-After values."""
    if retry_after:
        try:
            return max(0.0, min(float(retry_after), 30.0))
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(retry_after)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(0.0, min((retry_at - datetime.now(timezone.utc)).total_seconds(), 30.0))
            except (TypeError, ValueError, OverflowError):
                pass
    return min(2 ** attempt, 8) + random.uniform(0.0, 0.25)


def _claim_reporting_download(store, owner_key: str, report: dict[str, Any]) -> bool:
    if not store or not owner_key or not report.get("id"):
        return True
    result = store._request("POST", "rpc/claim_channel_reporting_download", payload={
        "p_owner_key": owner_key,
        "p_job_id": str(report.get("jobId") or ""),
        "p_report_id": str(report["id"]),
        "p_report_type_id": "channel_basic_a3",
        "p_lease_seconds": _REPORT_DOWNLOAD_LEASE_SECONDS,
    })
    if isinstance(result, bool):
        return result
    if isinstance(result, list) and result:
        return result[0] is True
    return False


def _complete_reporting_download(store, owner_key: str, report: dict[str, Any], row_count: int) -> None:
    if store and owner_key and report.get("id"):
        store._request("POST", "rpc/complete_channel_reporting_download", payload={
            "p_owner_key": owner_key,
            "p_report_id": str(report["id"]),
            "p_row_count": int(row_count),
        })


def _release_reporting_download(store, owner_key: str, report: dict[str, Any]) -> None:
    if store and owner_key and report.get("id"):
        store._request("POST", "rpc/release_channel_reporting_download", payload={
            "p_owner_key": owner_key,
            "p_report_id": str(report["id"]),
        })


def _download_reporting_payload(session, report: dict[str, Any]) -> bytes:
    """Download one report with bounded 429/5xx/network retries and safe diagnostics."""
    global _LAST_REPORT_DOWNLOAD_AT
    report_id = str(report.get("id") or "unknown")
    for attempt in range(_REPORT_DOWNLOAD_MAX_ATTEMPTS):
        elapsed = time.monotonic() - _LAST_REPORT_DOWNLOAD_AT
        if _LAST_REPORT_DOWNLOAD_AT and elapsed < _REPORT_DOWNLOAD_MIN_INTERVAL_SECONDS:
            time.sleep(_REPORT_DOWNLOAD_MIN_INTERVAL_SECONDS - elapsed)
        try:
            response = session.get(report["downloadUrl"], timeout=60)
            _LAST_REPORT_DOWNLOAD_AT = time.monotonic()
            status, reason, retry_after = _reporting_error_details(response)
            if status is not None and status >= 400:
                retryable = status in {408, 429} or status >= 500 or (
                    status == 403 and reason in {
                        "rateLimitExceeded", "userRateLimitExceeded", "RESOURCE_EXHAUSTED"
                    }
                )
                log.warning(
                    "YouTube Reporting API download response method=GetReportMedia report_id=%s "
                    "http_status=%s api_reason=%s attempt=%s retry_after=%s",
                    report_id, status, reason or "unspecified", attempt + 1, retry_after or "absent",
                )
                if retryable and attempt + 1 < _REPORT_DOWNLOAD_MAX_ATTEMPTS:
                    time.sleep(_retry_delay(retry_after, attempt))
                    continue
                raise RuntimeError(
                    f"YouTube Reporting API GetReportMedia failed (HTTP {status}; "
                    f"reason={reason or 'unspecified'}; attempts={attempt + 1})."
                )
            return response.content
        except RuntimeError:
            raise
        except Exception as error:
            # Count network exceptions toward the same global spacing limit.
            _LAST_REPORT_DOWNLOAD_AT = time.monotonic()
            response = getattr(error, "response", None)
            status, reason, retry_after = _reporting_error_details(response) if response is not None else (None, "", None)
            log.warning(
                "YouTube Reporting API download exception method=GetReportMedia report_id=%s "
                "http_status=%s exception=%s api_reason=%s attempt=%s retry_after=%s",
                report_id, status or "unavailable", type(error).__name__, reason or "unavailable",
                attempt + 1, retry_after or "absent",
            )
            if attempt + 1 >= _REPORT_DOWNLOAD_MAX_ATTEMPTS:
                raise RuntimeError(
                    f"YouTube Reporting API GetReportMedia download failed after "
                    f"{attempt + 1} attempts ({type(error).__name__})."
                ) from error
            time.sleep(_retry_delay(retry_after, attempt))
    raise RuntimeError("YouTube Reporting API GetReportMedia download attempts exhausted.")


def fetch_daily_video_activity(
    reporting,
    credentials,
    start_date: date,
    end_date: date,
    video_ids: list[str] | None = None,
    *,
    store=None,
    owner_key: str | None = None,
    claimed_reports: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Download unprocessed channel_basic_a3 reports and aggregate daily video rows."""
    if reporting is None or credentials is None:
        raise ValueError("YouTube Reporting API client and credentials are required.")
    job, job_created = _get_activity_report_job(reporting)
    end_exclusive = end_date + timedelta(days=1)
    reports = _reporting_items(
        reporting.jobs().reports(),
        "reports",
        cache_owner=reporting, cache_namespace=f"reports:{job['id']}",
        jobId=job["id"],
        startTimeAtOrAfter=start_date.isoformat() + "T00:00:00Z",
        startTimeBefore=end_exclusive.isoformat() + "T00:00:00Z",
    )
    if not reports:
        if job_created:
            raise RuntimeError(
                "The channel_basic_a3 report job was just created; YouTube has not generated its first daily file yet."
            )
        return []

    session = AuthorizedSession(credentials)
    selected_ids = set(video_ids or [])
    raw_rows = []
    ledger_available = bool(store and owner_key)
    if ledger_available:
        try:
            offset = 0
            while True:
                params = {
                    "select": "video_id,metric_date,views,watch_time_minutes,average_view_duration_seconds,average_view_percentage,likes,comments,shares,subscribers_gained,subscribers_lost",
                    "owner_key": f"eq.{owner_key}",
                    "and": f"(metric_date.gte.{start_date.isoformat()},metric_date.lte.{end_date.isoformat()})",
                    "order": "metric_date.asc",
                    "limit": "1000",
                    "offset": str(offset),
                }
                if selected_ids:
                    params["video_id"] = "in.(" + ",".join(sorted(selected_ids)) + ")"
                stored = store._request("GET", "channel_video_daily_metrics", params=params) or []
                for item in stored:
                    # _aggregate_reporting_rows expects the source-report column
                    # names. Map persisted Supabase columns back to that schema.
                    raw_rows.append({
                        "video_id": item.get("video_id"),
                        "date": item.get("metric_date"),
                        "views": item.get("views"),
                        "watch_time_minutes": item.get("watch_time_minutes"),
                        "average_view_duration_seconds": item.get("average_view_duration_seconds"),
                        "average_view_duration_percentage": item.get("average_view_percentage"),
                        "likes": item.get("likes"),
                        "comments": item.get("comments"),
                        "shares": item.get("shares"),
                        "subscribers_gained": item.get("subscribers_gained"),
                        "subscribers_lost": item.get("subscribers_lost"),
                    })
                if len(stored) < 1000:
                    break
                offset += len(stored)
        except Exception as error:
            ledger_available = False
            raw_rows = []
            log.warning("Persisted Reporting API history unavailable; disabling report deduplication for this run (%s)", type(error).__name__)
    for report in reports:
        if not isinstance(report, dict) or not report.get("downloadUrl"):
            log.warning("Skipping malformed YouTube Reporting API report catalogue item.")
            continue
        ledger_enabled = bool(ledger_available and report.get("id"))
        if ledger_enabled:
            try:
                if not _claim_reporting_download(store, owner_key, report):
                    log.info("Skipping previously downloaded or currently leased Reporting API report_id=%s", report.get("id"))
                    continue
            except Exception as error:
                log.warning("Reporting download ledger unavailable; proceeding without deduplication (%s)", type(error).__name__)
                ledger_enabled = False
        try:
            payload = _download_reporting_payload(session, report)
            if payload.startswith(b"\x1f\x8b"):
                payload = gzip.decompress(payload)
            reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
            required = {"date", "video_id", "views"}
            if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                raise ValueError("channel_basic_a3 report is missing documented date/video_id/views columns.")
            report_rows = [
                dict(row) for row in reader
                if not selected_ids or str(row.get("video_id") or "") in selected_ids
            ]
            raw_rows.extend(report_rows)
            if ledger_enabled and claimed_reports is not None:
                claimed_reports.append({"id": str(report["id"]), "row_count": len(report_rows)})
            elif ledger_enabled:
                _complete_reporting_download(store, owner_key, report, len(report_rows))
        except Exception:
            if ledger_enabled:
                try:
                    _release_reporting_download(store, owner_key, report)
                except Exception as ledger_error:
                    log.warning("Unable to release Reporting API download lease report_id=%s error=%s", report.get("id"), type(ledger_error).__name__)
            for claimed in claimed_reports or []:
                try:
                    _release_reporting_download(store, owner_key, claimed)
                except Exception as ledger_error:
                    log.warning("Unable to release Reporting API download lease report_id=%s error=%s", claimed.get("id"), type(ledger_error).__name__)
            if claimed_reports is not None:
                claimed_reports.clear()
            raise
    return _aggregate_reporting_rows(raw_rows)


def _sum_rows(rows: list[dict[str, Any]], key: str) -> float | None:
    values = [_as_number(item.get(key)) for item in rows]
    present = [value for value in values if value is not None]
    return sum(present) if present else None


def _weighted_average(rows: list[dict[str, Any]], metric: str) -> float | None:
    pairs = [
        (_as_number(item.get(metric)), _as_number(item.get("views")))
        for item in rows
    ]
    pairs = [(value, views) for value, views in pairs if value is not None and views and views > 0]
    total_views = sum(views for _, views in pairs)
    return (sum(value * views for value, views in pairs) / total_views) if total_views else None


def enrich_with_early_performance(
    video_rows: list[dict[str, Any]],
    daily_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute measured first-7/28-day outcomes, aligned to Analytics' Pacific date."""
    by_video: dict[str, list[dict[str, Any]]] = {}
    for source in daily_rows or []:
        video_id = str(source.get("video") or source.get("video_id") or "")
        if video_id:
            by_video.setdefault(video_id, []).append(source)

    analytics_zone = ZoneInfo(ANALYTICS_TIMEZONE)
    result = []
    for source in video_rows or []:
        row = dict(source)
        published = _parse_datetime(row.get("published_at"))
        rows = by_video.get(str(row.get("video_id") or ""), [])
        if not published:
            row.update({"first_7d_views": None, "first_7d_watch_minutes": None,
                        "first_7d_subscribers": None, "first_28d_views": None,
                        "first_28d_watch_minutes": None, "first_28d_subscribers": None,
                        "daily_history_days": len(rows)})
            result.append(row)
            continue

        # Analytics day dimensions use the channel's reporting timezone (Pacific).
        release_day = published.astimezone(analytics_zone).date()
        parsed_rows = []
        for item in rows:
            try:
                item_day = date.fromisoformat(str(item.get("day") or item.get("metric_date") or ""))
            except ValueError:
                continue
            parsed_rows.append((item_day, item))
        video_days = []
        for item in rows:
            try:
                video_days.append(date.fromisoformat(str(item.get("day") or item.get("metric_date") or "")))
            except ValueError:
                continue
        latest_video_day = max(video_days) if video_days else None
        first7_complete = bool(latest_video_day and latest_video_day >= release_day + timedelta(days=6))
        first28_complete = bool(latest_video_day and latest_video_day >= release_day + timedelta(days=27))
        first7 = [
            item for item_day, item in parsed_rows
            if release_day <= item_day < release_day + timedelta(days=7)
        ] if first7_complete else []
        first28 = [
            item for item_day, item in parsed_rows
            if release_day <= item_day < release_day + timedelta(days=28)
        ] if first28_complete else []
        row.update({
            "analytics_publish_date": release_day.isoformat(),
            "first_7d_complete": first7_complete,
            "first_7d_views": _sum_rows(first7, "views") if first7_complete else None,
            "first_7d_watch_minutes": _sum_rows(first7, "estimatedMinutesWatched") if first7_complete else None,
            "first_7d_subscribers": _sum_rows(first7, "subscribersGained") if first7_complete else None,
            "first_7d_average_view_percentage": _weighted_average(first7, "averageViewPercentage") if first7_complete else None,
            "first_28d_complete": first28_complete,
            "first_28d_views": _sum_rows(first28, "views") if first28_complete else None,
            "first_28d_watch_minutes": _sum_rows(first28, "estimatedMinutesWatched") if first28_complete else None,
            "first_28d_subscribers": _sum_rows(first28, "subscribersGained") if first28_complete else None,
            "daily_history_days": len(rows),
        })
        result.append(row)
    return result


def _median_field(rows: list[dict[str, Any]], field: str) -> float | None:
    values = [float(item[field]) for item in rows if _number(item.get(field))]
    return float(median(values)) if values else None


def _cohort(rows: list[dict[str, Any]], *, group_field: str, score_field: str) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        fmt = str(row.get("format_group") or "Format unconfirmed")
        group = row.get(group_field)
        score = row.get(score_field)
        if not group or not _number(score):
            continue
        groups.setdefault((fmt, str(group)), []).append(row)
    output = []
    for (fmt, group), members in groups.items():
        n = len(members)
        output.append({
            "format_group": fmt,
            "group": group,
            "sample_size": n,
            "median_first_7d_views": round(_median_field(members, score_field) or 0, 2),
            "median_first_7d_subscribers": round(_median_field(members, "first_7d_subscribers") or 0, 2),
            "median_first_7d_watch_minutes": round(_median_field(members, "first_7d_watch_minutes") or 0, 2),
            "median_upload_hour_local": round(_median_field(members, "publish_hour_local") or 0, 1),
            "evidence_strength": (
                "strong" if n >= STRONG_PATTERN_SAMPLE
                else "provisional" if n >= MIN_PATTERN_SAMPLE
                else "insufficient"
            ),
        })
    return sorted(output, key=lambda item: (item["format_group"], -item["median_first_7d_views"]))


def _title_features(row: dict[str, Any]) -> list[str]:
    title = str(row.get("current_metadata", {}).get("title") or row.get("title") or "")
    features = []
    if "?" in title:
        features.append("question_title")
    if re.search(r"\d", title):
        features.append("contains_number")
    if re.match(r"(?i)^\s*how\s+to\b", title):
        features.append("how_to_opening")
    if ":" in title:
        features.append("colon_structure")
    length = len(title)
    features.append("short_title" if length <= 45 else "medium_title" if length <= 65 else "long_title")
    return features


def _metadata_pattern_cohorts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        score = row.get("first_7d_views")
        if not _number(score):
            continue
        for feature in _title_features(row):
            groups.setdefault((str(row.get("format_group") or "Format unconfirmed"), feature), []).append(row)
    output = []
    for (fmt, feature), members in groups.items():
        n = len(members)
        output.append({
            "format_group": fmt,
            "title_feature": feature,
            "sample_size": n,
            "median_first_7d_views": round(_median_field(members, "first_7d_views") or 0, 2),
            "median_first_7d_subscribers": round(_median_field(members, "first_7d_subscribers") or 0, 2),
            "evidence_strength": (
                "strong" if n >= STRONG_PATTERN_SAMPLE
                else "provisional" if n >= MIN_PATTERN_SAMPLE
                else "insufficient"
            ),
        })
    return sorted(output, key=lambda item: (item["format_group"], -item["median_first_7d_views"]))


def _joint_timing_cohorts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = (
            str(row.get("format_group") or "Format unconfirmed"),
            str(row.get("publish_weekday_local") or ""),
            str(row.get("publish_time_window") or ""),
        )
        if not key[1] or not key[2] or not _number(row.get("first_7d_views")):
            continue
        groups.setdefault(key, []).append(row)
    result = []
    for (format_group, weekday, window), members in groups.items():
        n = len(members)
        result.append({
            "format_group": format_group,
            "weekday": weekday,
            "time_window": window,
            "sample_size": n,
            "median_first_7d_views": round(_median_field(members, "first_7d_views") or 0, 2),
            "median_first_7d_subscribers": round(_median_field(members, "first_7d_subscribers") or 0, 2),
            "median_publish_hour_local": round(_median_field(members, "publish_hour_local") or 0, 1),
            "median_publish_minute_local": round(_median_field(members, "publish_minute_local") or 0, 1),
            "evidence_strength": (
                "strong" if n >= STRONG_PATTERN_SAMPLE
                else "provisional" if n >= MIN_PATTERN_SAMPLE
                else "insufficient"
            ),
        })
    return sorted(result, key=lambda item: (
        item["format_group"], -item["median_first_7d_views"], item["weekday"], item["time_window"]
    ))


def build_channel_patterns(video_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Build auditable cohorts. Small samples remain visible but cannot drive rescheduling."""
    mature = [
        row for row in video_rows or []
        if _number(row.get("first_7d_views"))
        and row.get("publish_weekday_local")
        and row.get("publish_time_window")
        and (
            str(row.get("creator_content_type") or "").upper() not in {"UNSPECIFIED", "MIXED", ""}
            or row.get("format_group") == "Standard videos (>180 sec)"
        )
    ]
    return {
        "minimum_sample_for_recommendation": MIN_PATTERN_SAMPLE,
        "strong_sample_threshold": STRONG_PATTERN_SAMPLE,
        "timing_by_weekday": _cohort(mature, group_field="publish_weekday_local", score_field="first_7d_views"),
        "timing_by_time_window": _cohort(mature, group_field="publish_time_window", score_field="first_7d_views"),
        "timing_by_weekday_and_window": _joint_timing_cohorts(mature),
        "metadata_title_features": _metadata_pattern_cohorts(mature),
        "videos_with_first_7d_history": len(mature),
        "note": (
            "First-seven-day measures come from YouTube Reporting API daily video rows. "
            "Groups below five videos are descriptive only; schedule recommendations require at least five "
            "comparable videos in both the current and proposed slot. Observed association is not proof "
            "that publishing time caused the result."
        ),
    }


def _persist_batches(
    store,
    path: str,
    rows: list[dict[str, Any]],
    conflict: str,
    batch_size: int = 500,
    *,
    ignore_duplicates: bool = False,
) -> int:
    if not rows:
        return 0
    conflict_fields = tuple(
        field.strip() for field in str(conflict or "").split(",") if field.strip()
    )
    unique_rows = _deduplicate_conflict_rows(rows, conflict_fields)
    removed = len(rows) - len(unique_rows)
    if removed:
        log.warning(
            "Removed duplicate channel-intelligence upsert rows path=%s count=%s conflict=%s",
            path, removed, conflict,
        )
    written = 0
    for offset in range(0, len(unique_rows), batch_size):
        batch = unique_rows[offset:offset + batch_size]
        store._request(
            "POST", path,
            params={"on_conflict": conflict},
            payload=batch,
            prefer=(
                "resolution=ignore-duplicates,return=minimal"
                if ignore_duplicates else "resolution=merge-duplicates,return=minimal"
            ),
        )
        written += len(batch)
    return written


def persist_intelligence_history(
    store,
    owner_key: str,
    *,
    video_rows: list[dict[str, Any]],
    daily_rows: list[dict[str, Any]],
    scheduled_uploads: list[dict[str, Any]],
    allow_extended_storage: bool = False,
) -> dict[str, int]:
    """Persist a deduplicated daily history, metadata revisions and current schedule state."""
    if not owner_key:
        raise ValueError("Owner scope is required for intelligence history.")
    now = datetime.now(timezone.utc).isoformat()

    daily_payload = []
    for source in daily_rows or []:
        video_id = str(source.get("video") or "")
        metric_day = str(source.get("day") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) or not metric_day:
            continue
        try:
            # PostgreSQL casts all accepted ISO date representations to the
            # same DATE value. Canonicalize before Python conflict-key
            # deduplication so e.g. YYYYMMDD and YYYY-MM-DD cannot collide
            # only after PostgREST has sent the batch to PostgreSQL.
            metric_day = date.fromisoformat(metric_day).isoformat()
        except ValueError:
            continue
        daily_payload.append({
            "owner_key": owner_key,
            "video_id": video_id,
            "metric_date": metric_day,
            "views": _as_number(source.get("views")),
            "watch_time_minutes": _as_number(source.get("estimatedMinutesWatched")),
            "average_view_duration_seconds": _as_number(source.get("averageViewDuration")),
            "average_view_percentage": _as_number(source.get("averageViewPercentage")),
            "likes": _as_number(source.get("likes")),
            "comments": _as_number(source.get("comments")),
            "shares": _as_number(source.get("shares")),
            "subscribers_gained": _as_number(source.get("subscribersGained")),
            "subscribers_lost": _as_number(source.get("subscribersLost")),
            "source": "youtube_analytics_api",
            "updated_at": now,
        })

    metadata_payload = []
    for row in video_rows or []:
        video_id = str(row.get("video_id") or "")
        metadata = row.get("current_metadata")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) or not isinstance(metadata, dict):
            continue
        serialized = json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        metadata_payload.append({
            "owner_key": owner_key,
            "video_id": video_id,
            "metadata_hash": hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
            "metadata_snapshot": metadata,
            "published_at": _parse_datetime(row.get("published_at")).isoformat() if _parse_datetime(row.get("published_at")) else None,
            "creator_content_type": row.get("creator_content_type"),
            "duration_seconds": row.get("duration_seconds"),
            "first_observed_at": now,
        })

    schedule_payload = []
    for item in scheduled_uploads or []:
        video_id = str(item.get("video_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            continue
        schedule_payload.append({
            "owner_key": owner_key,
            "video_id": video_id,
            "video_title": str(item.get("title") or "")[:200],
            "scheduled_publish_at": item.get("publish_at"),
            "privacy_status": item.get("privacy_status"),
            "creator_content_type": item.get("creator_content_type"),
            "duration_seconds": item.get("duration_seconds"),
            "last_observed_at": now,
            "schedule_snapshot": item,
        })

    daily_written = _persist_batches(
        store, "channel_video_daily_metrics", daily_payload,
        "owner_key,video_id,metric_date",
    )

    # Video titles, descriptions and tags are Authorized Data that must be
    # refreshed or deleted within 30 days. Deduplicate the RPC payload as well:
    # PostgreSQL cannot update the same unique revision twice in one INSERT.
    metadata_payload_before_deduplication = len(metadata_payload)
    metadata_payload = _deduplicate_conflict_rows(
        metadata_payload, ("owner_key", "video_id", "metadata_hash")
    )
    metadata_duplicates_removed = metadata_payload_before_deduplication - len(metadata_payload)
    if metadata_duplicates_removed:
        log.warning(
            "Removed duplicate channel-intelligence metadata revisions count=%s",
            metadata_duplicates_removed,
        )
    metadata_written = 0
    for offset in range(0, len(metadata_payload), 250):
        batch = metadata_payload[offset:offset + 250]
        if not batch:
            continue
        store._request("POST", "rpc/record_channel_video_metadata_revisions", payload={
            "p_owner_key": owner_key,
            "p_revisions": [{
                "video_id": item["video_id"],
                "metadata_hash": item["metadata_hash"],
                "metadata_snapshot": item["metadata_snapshot"],
                "published_at": item.get("published_at"),
                "creator_content_type": item.get("creator_content_type"),
                "duration_seconds": item.get("duration_seconds"),
            } for item in batch],
        })
        metadata_written += len(batch)

    schedule_written = _persist_batches(
        store, "channel_scheduled_video_state", schedule_payload,
        "owner_key,video_id",
    )

    active_video_ids = sorted({
        str(row.get("video_id"))
        for row in (video_rows or [])
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", str(row.get("video_id") or ""))
    })
    scheduled_video_ids = sorted({
        str(item.get("video_id"))
        for item in (scheduled_uploads or [])
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", str(item.get("video_id") or ""))
    })
    if active_video_ids:
        store._request("POST", "rpc/prune_channel_intelligence_history", payload={
            "p_owner_key": owner_key,
            "p_active_video_ids": active_video_ids,
            "p_scheduled_video_ids": scheduled_video_ids,
            "p_allow_extended_storage": bool(allow_extended_storage),
        })

    return {
        "daily_rows": daily_written,
        "metadata_revisions": metadata_written,
        "scheduled_uploads": schedule_written,
    }


def discover_scheduled_uploads(
    details: dict[str, dict[str, Any]],
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return only future, private, never-published schedule candidates from video resources."""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    scheduled = []
    for video_id, resource in (details or {}).items():
        snippet = resource.get("snippet") or {}
        status = resource.get("status") or {}
        publish_at = _parse_datetime(status.get("publishAt"))
        if (
            status.get("privacyStatus") != "private"
            or not publish_at
            or publish_at <= now_utc
        ):
            continue
        duration = None
        duration_text = str((resource.get("contentDetails") or {}).get("duration") or "")
        match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration_text)
        if match:
            hours, minutes, seconds = (int(value or 0) for value in match.groups())
            duration = hours * 3600 + minutes * 60 + seconds
        scheduled.append({
            "video_id": str(video_id),
            "title": str(snippet.get("title") or "Untitled video"),
            "published_at": snippet.get("publishedAt"),
            "publish_at": publish_at.isoformat(),
            "privacy_status": "private",
            "creator_content_type": None,
            "format_group": "Standard videos (>180 sec)" if duration is not None and duration > 180 else "Format unconfirmed",
            "duration_seconds": duration,
            "has_live_stream_details": bool(resource.get("liveStreamingDetails")),
            "current_metadata": {
                "title": str(snippet.get("title") or ""),
                "description": str(snippet.get("description") or ""),
                "tags": list(snippet.get("tags") or []),
                "category_id": str(snippet.get("categoryId") or ""),
            },
            "current_status": {
                "privacyStatus": "private",
                "publishAt": publish_at.isoformat(),
            },
        })
    return sorted(scheduled, key=lambda item: item["publish_at"])




def recommend_schedule_changes(
    scheduled_uploads: list[dict[str, Any]],
    patterns: dict[str, Any],
    *,
    now: datetime | None = None,
    timezone_name: str = DEFAULT_LOCAL_TIMEZONE,
    min_improvement_ratio: float = 1.20,
    minimum_lead_hours: int = 48,
    max_shift_days: int = 7,
    collision_hours: int = 12,
) -> list[dict[str, Any]]:
    """Propose evidence-backed schedule moves; never writes to YouTube.

    Standard long-form uploads can be classified by duration (>180 seconds),
    excluding live streams. Shorts are eligible only when YouTube Analytics
    explicitly confirms creatorContentType=SHORTS; short duration alone is
    never used to label a scheduled upload as a Short.
    """
    zone = ZoneInfo(timezone_name)
    now_utc = (now or datetime.now(timezone.utc))
    if now_utc.tzinfo is None:
        raise ValueError("now must be timezone-aware.")
    now_utc = now_utc.astimezone(timezone.utc)
    minimum_lead = now_utc + timedelta(hours=max(48, int(minimum_lead_hours)))
    max_shift = max(1, min(int(max_shift_days), 7))
    collision = timedelta(hours=max(1, int(collision_hours)))
    try:
        improvement = max(1.01, float(min_improvement_ratio))
    except (TypeError, ValueError):
        improvement = 1.20

    cohorts = [
        item for item in (patterns or {}).get("timing_by_weekday_and_window", [])
        if isinstance(item, dict)
    ]
    scheduled = [
        item for item in (scheduled_uploads or [])
        if isinstance(item, dict) and _parse_datetime(item.get("publish_at"))
    ]
    recommendations = []
    reserved_targets: list[tuple[str, datetime]] = []

    for video in scheduled:
        video_id = str(video.get("video_id") or "")
        current_utc = _parse_datetime(video.get("publish_at"))
        if not video_id or not current_utc or current_utc <= minimum_lead:
            continue

        # Duration >180 sec cannot be a Short, but explicit live/story/mixed
        # classifications remain excluded. Short-duration uploads are eligible
        # only when YouTube Analytics explicitly confirms creatorContentType=SHORTS.
        duration = video.get("duration_seconds")
        creator_type = str(video.get("creator_content_type") or "UNSPECIFIED").upper()
        is_standard_video = (
            _number(duration) and duration > 180
            and not video.get("has_live_stream_details", False)
            and creator_type not in {"SHORTS", "LIVE_STREAM", "STORY", "MIXED"}
            and video.get("format_group") == "Standard videos (>180 sec)"
        )
        is_confirmed_short = (
            creator_type == "SHORTS"
            and _number(duration) and duration <= 180
            and video.get("format_group") == "Shorts"
        )
        if not (is_standard_video or is_confirmed_short):
            continue

        current_local = current_utc.astimezone(zone)
        current_window = time_window(current_local.hour)
        format_group = str(video.get("format_group") or "")
        baseline = next((
            item for item in cohorts
            if item.get("format_group") == format_group
            and item.get("weekday") == current_local.strftime("%A")
            and item.get("time_window") == current_window
            and int(item.get("sample_size") or 0) >= MIN_PATTERN_SAMPLE
        ), None)
        if not baseline or not _number(baseline.get("median_first_7d_views")):
            continue
        baseline_views = float(baseline["median_first_7d_views"])
        if baseline_views <= 0:
            continue

        alternatives = [
            item for item in cohorts
            if item.get("format_group") == format_group
            and int(item.get("sample_size") or 0) >= MIN_PATTERN_SAMPLE
            and _number(item.get("median_first_7d_views"))
            and float(item["median_first_7d_views"]) >= baseline_views * improvement
            and (
                item.get("weekday") != current_local.strftime("%A")
                or item.get("time_window") != current_window
            )
        ]
        if not alternatives:
            continue
        alternatives.sort(key=lambda item: (
            -float(item.get("median_first_7d_views") or 0),
            -int(item.get("sample_size") or 0),
            str(item.get("weekday") or ""),
            str(item.get("time_window") or ""),
        ))
        best = alternatives[0]

        target_hour = int(round(float(best.get("median_publish_hour_local") or 0))) % 24
        target_minute = int(round(float(best.get("median_publish_minute_local") or 0))) % 60
        target_weekday = str(best.get("weekday") or "")
        current_date = current_local.date()
        possible_targets = []
        for offset in range(-max_shift, max_shift + 1):
            target_date = current_date + timedelta(days=offset)
            if target_date.strftime("%A") != target_weekday:
                continue
            target_local = datetime(
                target_date.year, target_date.month, target_date.day,
                target_hour, target_minute, tzinfo=zone,
            )
            target_utc = target_local.astimezone(timezone.utc)
            if target_utc <= minimum_lead or target_utc == current_utc:
                continue
            if abs(target_utc - current_utc) > timedelta(days=max_shift):
                continue
            possible_targets.append((abs(target_utc - current_utc), target_utc, target_local))
        if not possible_targets:
            continue
        possible_targets.sort(key=lambda item: (item[0], item[1]))
        _, target_utc, target_local = possible_targets[0]

        # Avoid colliding with any other already scheduled video or another
        # recommendation staged during this same run.
        collision_found = False
        for other in scheduled:
            other_id = str(other.get("video_id") or "")
            other_time = _parse_datetime(other.get("publish_at"))
            if other_id != video_id and other_time and abs(other_time - target_utc) < collision:
                collision_found = True
                break
        if collision_found:
            continue
        if any(abs(existing_time - target_utc) < collision for _, existing_time in reserved_targets):
            continue

        uplift = (float(best["median_first_7d_views"]) / baseline_views) - 1.0
        recommendation = {
            "video_id": video_id,
            "title": str(video.get("title") or "Untitled video"),
            "format_group": format_group,
            "current_publish_at": current_utc.isoformat(),
            "recommended_publish_at": target_utc.isoformat(),
            "current_slot": {
                "weekday": current_local.strftime("%A"),
                "time_window": current_window,
                "local_time": current_local.isoformat(),
                "sample_size": int(baseline.get("sample_size") or 0),
                "median_first_7d_views": baseline_views,
            },
            "recommended_slot": {
                "weekday": target_local.strftime("%A"),
                "time_window": time_window(target_local.hour),
                "local_time": target_local.isoformat(),
                "sample_size": int(best.get("sample_size") or 0),
                "median_first_7d_views": float(best["median_first_7d_views"]),
            },
            "evidence": {
                "current_slot_videos": int(baseline.get("sample_size") or 0),
                "recommended_slot_videos": int(best.get("sample_size") or 0),
                "current_slot_median_first_7d_views": baseline_views,
                "recommended_slot_median_first_7d_views": float(best["median_first_7d_views"]),
                "observed_median_view_difference_percent": round(uplift * 100, 1),
                "minimum_required_difference_percent": round((improvement - 1.0) * 100, 1),
            },
            "rationale": (
                f"Comparable {format_group.lower()} uploads in the proposed "
                f"{target_local.strftime('%A')} {time_window(target_local.hour).replace('_', ' ')} "
                f"slot had a {float(best['median_first_7d_views']):,.0f} median first-seven-day views "
                f"({int(best.get('sample_size') or 0)} uploads), versus {baseline_views:,.0f} "
                f"({int(baseline.get('sample_size') or 0)} uploads) in the currently scheduled slot. "
                f"This is a {uplift * 100:.1f}% observed difference, not proof that the time caused it."
            ),
            "evidence_note": (
                "Descriptive early-performance association only. This is not a prediction or a claim "
                "about long-term YouTube recommendations."
            ),
            "requires_owner_approval": True,
        }
        recommendations.append(recommendation)
        reserved_targets.append((video_id, target_utc))

    return recommendations

def collect_channel_intelligence(
    *,
    reporting,
    credentials,
    store,
    owner_key: str,
    video_rows: list[dict[str, Any]],
    all_video_ids: list[str],
    scheduled_uploads: list[dict[str, Any]],
    today: date | None = None,
    history_days: int = 60,
    timezone_name: str = DEFAULT_LOCAL_TIMEZONE,
    derived_metrics_allowed: bool = False,
) -> dict[str, Any]:
    """Persist authorized raw history; derive cohort metrics only after YouTube's policy approval."""
    today = today or date.today()
    end_date = today - timedelta(days=3)
    # Without YouTube's extended-storage approval, keep the requested Reporting
    # window within the same 30-day retention boundary enforced by Supabase.
    max_history_days = 60 if derived_metrics_allowed else 30
    effective_history_days = max(1, min(int(history_days), max_history_days))
    start_date = end_date - timedelta(days=effective_history_days - 1)
    daily_error = None
    claimed_reports: list[dict[str, Any]] = []
    try:
        raw_daily = fetch_daily_video_activity(
            reporting, credentials, start_date, end_date, video_ids=all_video_ids,
            store=store, owner_key=owner_key, claimed_reports=claimed_reports,
        )
    except Exception as error:
        # Intelligence collection must never block the existing strategist or its
        # publishing pipeline. Metadata/schedule snapshots are still persisted.
        raw_daily = []
        response = getattr(error, "resp", None)
        status = getattr(response, "status", None) or getattr(error, "status_code", None)
        safe_error_text = str(error)
        if str(status) == "429" or "HTTP 429" in safe_error_text or "ratelimitexceeded" in safe_error_text.casefold():
            daily_error = (
                "YouTube Reporting API rate limit reached (HTTP 429). Daily activity "
                "was skipped for this run; the rest of the channel scan completed. "
                "The next scheduled run will try again."
            )
        else:
            daily_error = f"{type(error).__name__}: daily activity unavailable; see safe Reporting API diagnostics."
        log.warning("Daily video activity query unavailable exception=%s status=%s", type(error).__name__, status or "unavailable")
    if derived_metrics_allowed:
        enriched = enrich_upload_timing(video_rows, timezone_name=timezone_name)
        enriched = enrich_with_early_performance(enriched, raw_daily)
        patterns = build_channel_patterns(enriched)
        metadata_rows_to_persist = enriched
    else:
        # YouTube's additional-metrics amendment requires an explicit audit
        # request and Google's determination that the API client qualifies.
        # Until the owner records that approval, persist only raw authorized
        # Reporting API stats and live metadata snapshots; create no derived
        # timing scores, cohort medians, or performance recommendations.
        enriched = []
        patterns = {
            "status": "disabled_pending_youtube_approval",
            "note": (
                "Custom metrics and pattern analysis are disabled until YouTube "
                "approves this API client's additional Analytics & Reporting use case."
            ),
        }
        metadata_rows_to_persist = video_rows

    try:
        persistence = persist_intelligence_history(
            store, owner_key,
            video_rows=metadata_rows_to_persist,
            daily_rows=raw_daily,
            scheduled_uploads=scheduled_uploads,
            allow_extended_storage=derived_metrics_allowed,
        )
        for completed in claimed_reports:
            try:
                _complete_reporting_download(
                    store, owner_key, completed, completed.get("row_count", 0)
                )
            except Exception as ledger_error:
                # A missing completion marker only causes a safe re-download after lease expiry.
                log.warning("Unable to complete Reporting API download ledger report_id=%s error=%s",
                            completed.get("id"), type(ledger_error).__name__)
    except Exception:
        for claimed in claimed_reports:
            try:
                _release_reporting_download(store, owner_key, claimed)
            except Exception as ledger_error:
                log.warning("Unable to release Reporting API download ledger report_id=%s error=%s",
                            claimed.get("id"), type(ledger_error).__name__)
        raise
    return {
        "timezone": timezone_name,
        "analytics_timezone": ANALYTICS_TIMEZONE,
        "history_period": {"start": start_date.isoformat(), "end": end_date.isoformat()},
        "daily_rows_collected": len(raw_daily),
        "daily_activity_status": "available" if raw_daily else ("unavailable" if daily_error else "no_rows"),
        "daily_activity_error": daily_error,
        "videos_enriched": len(enriched),
        "derived_metrics_allowed": bool(derived_metrics_allowed),
        "derived_metrics_status": (
            "enabled_by_owner_after_youtube_approval"
            if derived_metrics_allowed else "disabled_pending_youtube_approval"
        ),
        "patterns": patterns,
        "persistence": persistence,
        "scheduled_uploads": scheduled_uploads,
        "scheduled_upload_count": len(scheduled_uploads),
        "enriched_video_rows": enriched,
        "note": (
            "Upload time is the actual publishedAt timestamp converted to the configured local timezone. "
            "Daily performance comes from YouTube Analytics and is not hourly attribution. "
            "Timing patterns are descriptive associations, not causal claims."
        ),
    }
