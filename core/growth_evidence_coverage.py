"""Compact coverage audit for Channel Strategist audience/discovery reports.

Only report availability metadata is retained. Raw Analytics rows remain prompt-only.
"""
from __future__ import annotations

from typing import Any

_REPORT_NAMES = (
    "audience_demographics",
    "geography",
    "devices",
    "subscriber_status",
    "traffic_sources",
    "search_terms",
)


def summarize_growth_evidence_coverage(evidence: Any) -> dict[str, Any]:
    """Summarize report availability without copying report rows or inferring zeros."""
    source = evidence if isinstance(evidence, dict) else {}
    if str(source.get("status") or "").strip().lower() == "disabled_pending_approval":
        return {
            "status": "disabled_pending_approval",
            "scope": "Audience and discovery reports are not requested until derived-metrics approval.",
            "shortlisted_video_count": 0,
            "report_count": 0,
            "available": 0,
            "no_rows": 0,
            "unavailable": 0,
            "unknown": 0,
            "reports": [],
            "interpretation": (
                "Audience and discovery report collection is disabled pending approval; "
                "no conclusion about report availability or channel performance is made."
            ),
        }
    channel = source.get("channel") if isinstance(source.get("channel"), dict) else {}
    videos = source.get("videos") if isinstance(source.get("videos"), list) else []
    reports: list[dict[str, str]] = []

    def add(scope: str, name: str, report: Any, *, video_id: str = "", title: str = "") -> None:
        item = report if isinstance(report, dict) else {}
        raw_status = str(item.get("status") or "unknown").strip().lower()
        status = raw_status if raw_status in {"available", "no_rows", "unavailable"} else "unknown"
        row = {"scope": scope, "report": name, "status": status}
        if video_id:
            row["video_id"] = str(video_id)[:11]
            row["video_title"] = str(title or "Untitled video")[:120]
        reports.append(row)

    for name in _REPORT_NAMES:
        # Channel-level reports do not include per-video traffic/search dimensions.
        if name in {"traffic_sources", "search_terms"}:
            continue
        add("channel", name, channel.get(name))

    for video in videos[:3]:
        if not isinstance(video, dict):
            continue
        video_reports = video.get("reports") if isinstance(video.get("reports"), dict) else {}
        video_id = str(video.get("video_id") or "")
        title = str(video.get("title") or "Untitled video")
        for name in _REPORT_NAMES:
            if name in {"geography", "devices"}:
                continue
            add("video", name, video_reports.get(name), video_id=video_id, title=title)

    counts = {
        status: sum(item["status"] == status for item in reports)
        for status in ("available", "no_rows", "unavailable", "unknown")
    }
    return {
        "status": "available" if counts["available"] else "no_data",
        "scope": "4 channel reports plus 4 reports per shortlisted video (maximum 3)",
        "shortlisted_video_count": min(len([v for v in videos if isinstance(v, dict)]), 3),
        "report_count": len(reports),
        **counts,
        "reports": reports,
        "interpretation": (
            "No rows are not zero. YouTube may suppress low-volume search, demographic, "
            "or geography data; unavailable reports are not evidence of poor performance."
        ),
    }
