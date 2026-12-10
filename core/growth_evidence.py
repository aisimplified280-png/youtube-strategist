"""Bounded, privacy-aware audience and discovery evidence for Channel Strategist.

The detailed reports are fetched only for a small current-period video shortlist.
Raw report rows are returned to the caller for the current strategy prompt and are
not added to the durable channel-run metrics snapshot.
"""

from __future__ import annotations

import re
from typing import Any, Callable
from core.derived_metrics_policy import derived_metrics_disabled_message

from core.growth_evidence_coverage import summarize_growth_evidence_coverage

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_REPORT_SOURCE = "YouTube Analytics API reports.query"
_PRIVACY_NOTE = (
    "YouTube may suppress low-volume traffic-source, search-term, demographic, "
    "or geography rows. Missing rows are not zero and must not be treated as a "
    "complete audience profile."
)

_CHANNEL_REPORTS = (
    (
        "audience_demographics",
        "viewerPercentage",
        "ageGroup,gender",
        25,
    ),
    (
        "geography",
        "views,estimatedMinutesWatched",
        "country",
        200,
    ),
    (
        "devices",
        "views,estimatedMinutesWatched",
        "deviceType",
        50,
    ),
    (
        "subscriber_status",
        "views,estimatedMinutesWatched",
        "subscribedStatus",
        5,
    ),
)

_VIDEO_REPORTS = (
    (
        "traffic_sources",
        "views,estimatedMinutesWatched",
        "insightTrafficSourceType",
        20,
        {},
    ),
    (
        "search_terms",
        "views,estimatedMinutesWatched",
        "insightTrafficSourceDetail",
        25,
        {
            "traffic_source_type": "YT_SEARCH",
            "sort": "-views",
        },
    ),
    (
        "audience_demographics",
        "viewerPercentage",
        "ageGroup,gender",
        20,
        {},
    ),
    (
        "subscriber_status",
        "views,estimatedMinutesWatched",
        "subscribedStatus",
        10,
        {},
    ),
)


def _safe_status(status: Any, rows: list[dict[str, Any]]) -> str:
    value = str(status or "").strip().lower()
    if value.startswith("unavailable"):
        return "unavailable"
    if rows:
        return "available"
    return "no_rows"


def _collect_report(
    query: Callable[..., tuple[list[dict[str, Any]], str]],
    *,
    report_name: str,
    metrics: str,
    dimensions: str,
    max_results: int,
    video_id: str | None = None,
    extra_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "dimensions": dimensions,
        "max_results": max_results,
    }
    if video_id:
        kwargs["video_id"] = video_id
    kwargs.update(extra_kwargs or {})

    rows: list[dict[str, Any]] = []
    status: Any = "unavailable"
    try:
        result_rows, status = query(metrics, **kwargs)
        if isinstance(result_rows, list):
            rows = [row for row in result_rows if isinstance(row, dict)]
    except Exception as error:  # Extra evidence must never abort the core strategy run.
        status = f"unavailable: {type(error).__name__}"

    normalized_status = _safe_status(status, rows)
    if rows:
        primary_metric = "viewerPercentage" if metrics == "viewerPercentage" else "views"
        rows.sort(
            key=lambda row: (
                row.get(primary_metric)
                if isinstance(row.get(primary_metric), (int, float))
                and not isinstance(row.get(primary_metric), bool)
                else -1
            ),
            reverse=True,
        )
    note = (
        _PRIVACY_NOTE
        if normalized_status == "no_rows"
        else "The report could not be retrieved; do not substitute zero."
        if normalized_status == "unavailable"
        else _PRIVACY_NOTE
    )
    return {
        "status": normalized_status,
        "source": _REPORT_SOURCE,
        "metrics": metrics,
        "dimensions": dimensions,
        "rows": rows,
        "note": note,
    }


def _video_shortlist(
    video_rows: list[dict[str, Any]],
    opportunities: list[dict[str, Any]] | None,
    limit: int,
    *,
    derived_metrics_allowed: bool = False,
) -> list[dict[str, Any]]:
    """Prioritize approved scored opportunities or raw-view rows only."""
    chosen: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(rows: list[dict[str, Any]]) -> None:
        for row in rows:
            if len(chosen) >= limit or not isinstance(row, dict):
                return
            video_id = str(row.get("video_id") or "").strip()
            if not _VIDEO_ID_RE.fullmatch(video_id) or video_id in seen:
                continue
            chosen.append(row)
            seen.add(video_id)

    if derived_metrics_allowed:
        add(list(opportunities or []))
        add(sorted(
            video_rows,
            key=lambda row: (
                row.get("subscribers_per_1000_views")
                if isinstance(row.get("subscribers_per_1000_views"), (int, float))
                else -1,
                row.get("views") if isinstance(row.get("views"), (int, float)) else -1,
            ),
            reverse=True,
        ))
    add(sorted(
        video_rows,
        key=lambda row: (
            row.get("views") if isinstance(row.get("views"), (int, float)) else -1
        ),
        reverse=True,
    ))
    return chosen[:limit]


def collect_growth_evidence(
    query: Callable[..., tuple[list[dict[str, Any]], str]],
    video_rows: list[dict[str, Any]],
    *,
    opportunities: list[dict[str, Any]] | None = None,
    period: dict[str, Any] | None = None,
    max_videos: int = 3,
    derived_metrics_allowed: bool = False,
) -> dict[str, Any]:
    """Collect channel audience reports plus detailed reports for at most 3 videos.

    This makes four channel-level requests and four requests per shortlisted video.
    Search-term details are restricted to YT_SEARCH and sorted/capped at 25 rows.
    """
    if not derived_metrics_allowed:
        period_data = period if isinstance(period, dict) else {}
        return {
            "status": "disabled_pending_approval",
            "period": {
                key: str(value)[:32]
                for key, value in period_data.items()
                if key in {"current_start", "current_end"}
            },
            "video_scope_count": 0,
            "videos": [],
            "channel": {},
            "collection_note": derived_metrics_disabled_message(),
            "privacy_note": _PRIVACY_NOTE,
        }

    try:
        video_limit = max(0, min(int(max_videos), 3))
    except (TypeError, ValueError):
        video_limit = 3

    shortlist = _video_shortlist(
        [row for row in (video_rows or []) if isinstance(row, dict)],
        opportunities,
        video_limit,
        derived_metrics_allowed=derived_metrics_allowed,
    )

    channel_reports = {}
    for report_name, metrics, dimensions, max_results in _CHANNEL_REPORTS:
        channel_reports[report_name] = _collect_report(
            query,
            report_name=report_name,
            metrics=metrics,
            dimensions=dimensions,
            max_results=max_results,
        )

    video_reports = []
    for video in shortlist:
        video_id = str(video.get("video_id") or "")
        reports = {}
        for report_name, metrics, dimensions, max_results, extra_kwargs in _VIDEO_REPORTS:
            reports[report_name] = _collect_report(
                query,
                report_name=report_name,
                metrics=metrics,
                dimensions=dimensions,
                max_results=max_results,
                video_id=video_id,
                extra_kwargs=extra_kwargs,
            )
        video_reports.append({
            "video_id": video_id,
            "title": str(video.get("title") or "Untitled video")[:160],
            "creator_content_type": str(
                video.get("creator_content_type") or "UNSPECIFIED"
            )[:40],
            "reports": reports,
        })

    statuses = [
        report.get("status")
        for report in channel_reports.values()
    ]
    statuses.extend(
        report.get("status")
        for video in video_reports
        for report in (video.get("reports") or {}).values()
    )
    available_count = sum(status == "available" for status in statuses)
    evidence = {
        "status": "available" if available_count else "no_data",
        "period": dict(period or {}),
        "video_scope_count": len(video_reports),
        "videos": video_reports,
        "channel": channel_reports,
        "collection_note": (
            f"Collected {available_count} of {len(statuses)} additional reports. "
            "Channel traffic-source categories are also available separately in "
            "the existing strategy snapshot. No rows do not mean zero."
        ),
        "privacy_note": _PRIVACY_NOTE,
    }
    evidence["coverage"] = summarize_growth_evidence_coverage(evidence)
    return evidence


def _compact_report(report: Any, row_limit: int) -> dict[str, Any]:
    if not isinstance(report, dict):
        return {"status": "unavailable", "rows": [], "note": "Report missing."}
    allowed_fields = {
        "video", "views", "estimatedMinutesWatched",
        "insightTrafficSourceType", "insightTrafficSourceDetail",
        "ageGroup", "gender", "viewerPercentage",
        "country", "deviceType", "subscribedStatus",
    }
    compact_rows = []
    rows = report.get("rows")
    if isinstance(rows, list):
        for row in rows[:row_limit]:
            if not isinstance(row, dict):
                continue
            compact_rows.append({
                key: (value[:160] if isinstance(value, str) else value)
                for key, value in row.items()
                if key in allowed_fields
            })
    return {
        "status": str(report.get("status") or "unavailable")[:24],
        "rows": compact_rows,
        "note": str(report.get("note") or "")[:220],
    }


def compact_growth_evidence(
    evidence: Any,
    *,
    max_videos: int = 3,
    row_limit: int = 6,
) -> dict[str, Any]:
    """Keep prompt context compact and scale it down for strict model input budgets."""
    if not isinstance(evidence, dict):
        return {}
    if str(evidence.get("status") or "no_data") != "available":
        return {}
    try:
        video_limit = max(0, min(int(max_videos), 3))
    except (TypeError, ValueError):
        video_limit = 3
    try:
        rows_per_report = max(1, min(int(row_limit), 6))
    except (TypeError, ValueError):
        rows_per_report = 6
    channel = evidence.get("channel") if isinstance(evidence.get("channel"), dict) else {}
    channel_limit = min(8, rows_per_report + 2)
    compact_channel = {
        "audience_demographics": _compact_report(channel.get("audience_demographics"), channel_limit),
        "geography": _compact_report(channel.get("geography"), channel_limit),
        "devices": _compact_report(channel.get("devices"), rows_per_report),
        "subscriber_status": _compact_report(channel.get("subscriber_status"), min(4, rows_per_report)),
    }
    compact_videos = []
    videos = evidence.get("videos")
    if isinstance(videos, list):
        for video in videos[:video_limit]:
            if not isinstance(video, dict):
                continue
            reports = video.get("reports") if isinstance(video.get("reports"), dict) else {}
            compact_videos.append({
                "video_id": str(video.get("video_id") or "")[:11],
                "title": str(video.get("title") or "")[:120],
                "creator_content_type": str(video.get("creator_content_type") or "")[:40],
                "reports": {
                    "traffic_sources": _compact_report(reports.get("traffic_sources"), rows_per_report),
                    "search_terms": _compact_report(reports.get("search_terms"), rows_per_report),
                    "audience_demographics": _compact_report(reports.get("audience_demographics"), rows_per_report),
                    "subscriber_status": _compact_report(reports.get("subscriber_status"), min(4, rows_per_report)),
                },
            })
    try:
        scope_count = max(0, min(int(evidence.get("video_scope_count") or 0), 3))
    except (TypeError, ValueError):
        scope_count = len(compact_videos)
    return {
        "status": str(evidence.get("status") or "no_data")[:24],
        "period": {
            key: str(value)[:32]
            for key, value in (evidence.get("period") or {}).items()
            if key in {"current_start", "current_end"}
        } if isinstance(evidence.get("period"), dict) else {},
        "video_scope_count": scope_count,
        "videos": compact_videos,
        "channel": compact_channel,
        "collection_note": str(evidence.get("collection_note") or "")[:240],
        "privacy_note": _PRIVACY_NOTE,
    }
