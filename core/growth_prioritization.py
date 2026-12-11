"""Deterministic prioritization for model-proposed channel growth actions.

Only existing, qualified video-opportunity evidence and already-computed channel
period deltas can promote an action above exploratory status. Detailed audience,
demographic, geography, and search-term reports are intentionally not used here:
those rows may be threshold-suppressed and are descriptive context only.
"""

from __future__ import annotations

from typing import Any
from core.derived_metrics_policy import derived_metrics_disabled_message


_AREA_ALIASES = {
    "packaging": "packaging",
    "ctr": "packaging",
    "thumbnail": "packaging",
    "retention": "retention",
    "watch_time": "channel_watch_time",
    "watchtime": "channel_watch_time",
    "distribution": "distribution",
    "reach": "distribution",
    "views": "channel_views",
    "channel_views": "channel_views",
    "channel_watch_time": "channel_watch_time",
    "subscribers": "channel_subscribers",
    "subscriber_growth": "channel_subscribers",
    "channel_subscribers": "channel_subscribers",
    "conversion": "conversion",
    "content_ideation": "content_ideation",
    "content_ideas": "content_ideation",
    "community": "community",
    "other": "other",
}

_DIAGNOSIS_TO_AREA = {
    "packaging": "packaging",
    "retention": "retention",
    "distribution": "distribution",
    "conversion": "conversion",
}

_AREA_TO_DIAGNOSES = {
    "packaging": {"packaging"},
    "retention": {"retention"},
    "distribution": {"distribution"},
    "conversion": {"conversion"},
}

_CHANNEL_METRICS = {
    "channel_views": ("views", "views"),
    "channel_watch_time": ("estimatedMinutesWatched", "watch time"),
    "channel_subscribers": ("subscribersGained", "subscribers gained"),
}

_TIER_ORDER = {"High": 0, "Medium": 1, "Explore": 2}


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _normalize_area(value: Any) -> str:
    raw = str(value or "").strip().casefold().replace("-", "_").replace(" ", "_")
    return _AREA_ALIASES.get(raw, "other")


def _infer_area_from_text(action: dict[str, Any]) -> str:
    """Infer a broad action area without manufacturing performance evidence."""
    text = " ".join(
        str(action.get(key) or "")
        for key in ("action", "reason")
    ).casefold()

    if any(term in text for term in (
        "subscriber conversion", "conversion", "subs per 1,000",
        "subscribers per 1,000",
    )):
        return "conversion"
    if any(term in text for term in (
        "retention", "opening hook", "first 30 seconds",
        "first 15 seconds", "viewer drop", "average percentage viewed",
        "pacing",
    )):
        return "retention"
    if any(term in text for term in (
        "packaging", "thumbnail", "click-through rate",
        "click through rate", "low ctr", "title ctr",
    )):
        return "packaging"
    if any(term in text for term in (
        "watch time", "watchtime", "estimated minutes watched",
        "minutes watched",
    )):
        return "channel_watch_time"
    if any(term in text for term in (
        "channel views", "total views", "views declined",
        "view decline", "viewership decline",
    )) or "views" in text:
        return "channel_views"
    if any(term in text for term in (
        "subscriber growth", "subscriber gains", "subscribers gained",
        "net subscribers", "channel subscribers", "subscribers",
    )):
        return "channel_subscribers"
    if any(term in text for term in ("distribution", "reach")):
        return "distribution"
    if any(term in text for term in ("content idea", "content series", "topic idea")):
        return "content_ideation"
    if "community" in text:
        return "community"
    return "other"


def _clean_ids(value: Any, allowed_ids: set[str]) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for raw in value:
        video_id = str(raw or "").strip()
        if video_id in allowed_ids and video_id not in result:
            result.append(video_id)
        if len(result) >= 5:
            break
    return result


def prioritize_growth_actions(
    actions: list[dict[str, Any]],
    opportunities: list[dict[str, Any]],
    *,
    period_deltas: dict[str, Any] | None = None,
    channel_metrics_status: str = "",
    previous_metrics_status: str = "",
    derived_metrics_allowed: bool = False,
) -> list[dict[str, Any]]:
    """Rank growth actions by measured support, never by the model's own priority.

    High means the action matches an existing high-priority video opportunity.
    Medium means it matches a measured review-level video opportunity or a
    relevant negative channel trend. Explore means no qualifying support exists.
    The output is a triage order, not a forecast or estimate of causal impact.
    """
    if not derived_metrics_allowed:
        normalized = []
        for original_index, source_action in enumerate(actions or []):
            if not isinstance(source_action, dict):
                continue
            action = dict(source_action)
            model_priority = action.get("priority")
            if model_priority is not None:
                action["model_priority"] = str(model_priority)[:40]
            action.update({
                "growth_area": _normalize_area(action.get("growth_area")),
                "related_video_ids": [],
                "priority": "Explore",
                "priority_tier": "Explore",
                "priority_rank": None,
                "evidence_level": "exploratory",
                "priority_reason": derived_metrics_disabled_message(),
                "evidence_basis": [],
                "_priority_sort": (_TIER_ORDER["Explore"], 0.0, original_index),
            })
            normalized.append(action)
        normalized.sort(key=lambda item: item["_priority_sort"])
        for rank, action in enumerate(normalized, 1):
            action["priority_rank"] = rank
            action.pop("_priority_sort", None)
        return normalized

    source_rows = [
        row for row in (opportunities or [])
        if isinstance(row, dict) and str(row.get("video_id") or "").strip()
    ]
    by_id = {str(row["video_id"]): row for row in source_rows}
    normalized = []

    for original_index, source_action in enumerate(actions or []):
        if not isinstance(source_action, dict):
            continue
        action = dict(source_action)
        requested_ids = _clean_ids(
            action.get("related_video_ids"), set(by_id)
        )
        linked_rows = [by_id[video_id] for video_id in requested_ids]

        area_raw = action.get("growth_area")
        area = _normalize_area(area_raw)
        if area == "other":
            area = _infer_area_from_text(action)
        if area == "other" and linked_rows:
            diagnoses = {
                str(row.get("diagnosis") or "").strip().casefold()
                for row in linked_rows
            }
            diagnoses.discard("")
            if len(diagnoses) == 1:
                area = _DIAGNOSIS_TO_AREA.get(next(iter(diagnoses)), "other")

        allowed_diagnoses = _AREA_TO_DIAGNOSES.get(area, set())
        matched_rows = [
            row for row in linked_rows
            if str(row.get("diagnosis") or "").strip().casefold() in allowed_diagnoses
        ]

        evidence_basis = []
        measured_scores = []
        for row in matched_rows:
            score = row.get("opportunity_score")
            score = float(score) if _number(score) else None
            if score is not None:
                measured_scores.append(score)
            reasons = row.get("reasons")
            if not isinstance(reasons, list):
                reasons = []
            evidence_basis.append({
                "video_id": str(row.get("video_id")),
                "title": str(row.get("title") or "Untitled video")[:180],
                "diagnosis": str(row.get("diagnosis") or "unknown"),
                "opportunity_score": score,
                "reasons": [str(reason)[:400] for reason in reasons[:3] if reason],
            })

        tier = "Explore"
        evidence_level = "exploratory"
        strength = 0.0
        priority_reason = (
            "No qualifying linked video weakness or relevant channel-level decline "
            "was found in the supplied evidence. Treat this as an experiment idea, "
            "not a measured priority."
        )

        if matched_rows and measured_scores:
            strongest_score = max(measured_scores)
            strength = strongest_score
            evidence_level = "direct_video"
            if strongest_score >= 4:
                tier = "High"
                priority_reason = (
                    "Matches an existing high-priority measured video opportunity "
                    f"(current video-opportunity score: {strongest_score:g}). "
                    "This is an investigation priority, not a predicted growth result."
                )
            elif strongest_score >= 2:
                tier = "Medium"
                priority_reason = (
                    "Matches an existing measured video weakness "
                    f"(current video-opportunity score: {strongest_score:g}). "
                    "Validate the proposed work before committing."
                )
            else:
                evidence_level = "exploratory"
        elif (
            area in _CHANNEL_METRICS
            and str(channel_metrics_status).strip().casefold() == "available"
            and str(previous_metrics_status).strip().casefold() == "available"
        ):
            metric_key, metric_label = _CHANNEL_METRICS[area]
            delta = (period_deltas or {}).get(metric_key)
            if _number(delta) and delta < 0:
                tier = "Medium"
                evidence_level = "channel_trend"
                strength = abs(float(delta))
                priority_reason = (
                    f"Channel {metric_label} declined {abs(float(delta)):.1f}% "
                    "versus the previous comparable period. This is a descriptive "
                    "trend, not proof that the suggested action will reverse it."
                )

        model_priority = action.get("priority")
        if model_priority is not None:
            action["model_priority"] = str(model_priority)[:40]

        action["growth_area"] = area
        action["related_video_ids"] = [row["video_id"] for row in matched_rows]
        action["priority"] = tier
        action["priority_tier"] = tier
        action["priority_rank"] = None
        action["evidence_level"] = evidence_level
        action["priority_reason"] = priority_reason
        action["evidence_basis"] = evidence_basis
        action["_priority_sort"] = (
            _TIER_ORDER[tier],
            -strength,
            original_index,
        )
        normalized.append(action)

    normalized.sort(key=lambda item: item["_priority_sort"])
    for rank, action in enumerate(normalized, 1):
        action["priority_rank"] = rank
        action.pop("_priority_sort", None)
    return normalized
