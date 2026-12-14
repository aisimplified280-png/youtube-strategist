"""Central policy gate for custom metrics derived from YouTube API Data.

Keep this disabled until the API client's additional-metrics use case has
received the required YouTube approval. Raw Analytics/Reporting metrics remain
separate from custom ratios, peer comparisons, scores, and experiment outcomes.
"""
from __future__ import annotations

import os
from typing import Any


_TRUE_VALUES = {"1", "true", "yes", "approved", "on", "enabled"}


def derived_metrics_allowed(value: Any = None) -> bool:
    """Return whether custom derived-metric processing is explicitly approved."""
    if value is None:
        value = os.getenv("STRATEGY_DERIVED_METRICS_ALLOWED", "false")
    return str(value or "").strip().casefold() in _TRUE_VALUES


_RAW_VIDEO_FIELDS = {
    "video_id", "title", "url", "published_at", "duration_seconds",
    "creator_content_type", "current_metadata",
    # Values returned directly by YouTube Analytics/Reporting APIs.
    "views", "lifetime_views", "watch_time_minutes", "average_view_duration_seconds",
    "average_view_percentage", "likes", "comments", "shares", "subscribers_gained",
    "subscribers_lost", "impressions", "ctr_percent", "ctr_source", "ctr_period", "ctr_status",
}


def _raw_video_rows(rows: Any) -> list[dict[str, Any]]:
    safe_rows = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        safe_rows.append({key: row.get(key) for key in _RAW_VIDEO_FIELDS if key in row})
    return safe_rows


def raw_metrics_only_strategy_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Keep raw API values for descriptive analysis; remove unapproved derived metrics."""
    safe = dict(snapshot or {})
    catalogue = safe.get("catalogue")
    if isinstance(catalogue, dict):
        safe["catalogue"] = {
            key: value for key, value in catalogue.items()
            if key in {"uploads_found", "videos_with_analytics", "catalogue_limit"}
        }
    else:
        safe["catalogue"] = {}
    safe.update({
        "derived_metrics_allowed": False,
        "derived_metrics_status": "disabled_pending_approval",
        "period_deltas_percent": {},
        "benchmarks": {},
        "opportunities": [],
        "top_videos_by_subscriber_conversion": [],
        "growth_evidence": {},
        "growth_evidence_coverage": {},
        "learning_context": [],
        "video_rows": _raw_video_rows(safe.get("video_rows")),
        "unscored_short_duration_uploads": _raw_video_rows(
            safe.get("unscored_short_duration_uploads") or safe.get("video_rows")
        ),
        "top_videos_by_views": _raw_video_rows(safe.get("top_videos_by_views")),
    })
    intelligence = safe.get("channel_intelligence")
    if isinstance(intelligence, dict):
        safe["channel_intelligence"] = {
            "derived_metrics_status": "disabled_pending_approval",
            "daily_activity_status": intelligence.get("daily_activity_status", "unknown"),
            "scheduled_upload_count": intelligence.get("scheduled_upload_count", 0),
        }
    return safe


# Backwards-compatible name for callers that still use the previous policy helper.
metadata_only_strategy_snapshot = raw_metrics_only_strategy_snapshot

def derived_metrics_disabled_message() -> str:
    return (
        "Custom performance scoring and empirical metric learning are disabled "
        "until YouTube approval is granted for this API client's additional derived-metrics use case."
    )
