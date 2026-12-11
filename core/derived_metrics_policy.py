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


_METADATA_ONLY_VIDEO_FIELDS = {
    "video_id",
    "title",
    "url",
    "published_at",
    "duration_seconds",
    "creator_content_type",
    "format_group",
    "current_metadata",
    "trusted_creator_content_type",
}


def metadata_only_strategy_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Remove Analytics/Reporting evidence before AI prompting when approval is off."""
    safe = dict(snapshot or {})
    metadata_rows = []
    for row in safe.get("video_rows") or []:
        if not isinstance(row, dict):
            continue
        metadata_rows.append({
            key: row.get(key)
            for key in _METADATA_ONLY_VIDEO_FIELDS
            if key in row
        })

    catalogue = safe.get("catalogue")
    if isinstance(catalogue, dict):
        safe["catalogue"] = {
            key: catalogue.get(key)
            for key in ("uploads_found", "catalogue_limit")
            if key in catalogue
        }

    safe.update({
        "derived_metrics_allowed": False,
        "derived_metrics_status": "disabled_pending_approval",
        "channel_metrics": {},
        "previous_channel_metrics": {},
        "period_deltas_percent": {},
        "benchmarks": {},
        "opportunities": [],
        "top_videos_by_views": [],
        "top_videos_by_subscriber_conversion": [],
        "daily_trend": [],
        "traffic_sources": [],
        "growth_evidence": {},
        "growth_evidence_coverage": {},
        "channel_metrics_status": "disabled_pending_approval",
        "previous_metrics_status": "disabled_pending_approval",
        "traffic_sources_status": "disabled_pending_approval",
        "video_analytics_statuses": [],
        "learning_context": [],
        "video_rows": metadata_rows,
        # Keep the current metadata catalogue eligible for metadata-only review.
        "unscored_short_duration_uploads": metadata_rows,
    })
    intelligence = safe.get("channel_intelligence")
    if isinstance(intelligence, dict):
        safe["channel_intelligence"] = {
            "derived_metrics_status": "disabled_pending_approval",
            "daily_activity_status": intelligence.get("daily_activity_status", "unknown"),
            "scheduled_upload_count": intelligence.get("scheduled_upload_count", 0),
        }
    return safe

def derived_metrics_disabled_message() -> str:
    return (
        "Custom performance scoring and empirical metric learning are disabled "
        "until YouTube approval is granted for this API client's additional derived-metrics use case."
    )
