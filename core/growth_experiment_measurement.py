"""Read-only, format-aware growth experiment summaries for the strategist UI.

Published actions are counted once, even when several observation windows exist.
Learning is isolated by YouTube's trusted creatorContentType classification.
"""

from __future__ import annotations

from typing import Any

from core.strategy_learning import (
    _action_learning_family,
    _collapse_action_evaluations,
    _is_learning_eligible_action,
)


_OUTCOMES = ("improved", "declined", "no_change", "inconclusive")
_CONFIRMED_FORMATS = {"SHORTS", "VIDEO_ON_DEMAND", "LIVE_STREAM", "STORY"}


def _trusted_format(action: dict[str, Any]) -> str:
    """Read only the source-derived format captured in the action evidence JSON."""
    evidence = action.get("evidence") or {}
    raw = str(evidence.get("creator_content_type") or "").strip().upper() if isinstance(evidence, dict) else ""
    return raw if raw in _CONFIRMED_FORMATS else "UNCONFIRMED"


def _learning_signal(stats: dict[str, int]) -> str:
    """Return a cautious pattern label from independent action outcomes."""
    conclusive = stats["improved"] + stats["declined"] + stats["no_change"]
    if stats["actions"] < 5 or conclusive < 3:
        return "insufficient_evidence"
    if stats["improved"] >= 3 and stats["improved"] / conclusive >= 0.75:
        return "consistent_positive"
    if stats["declined"] >= 3 and stats["declined"] / conclusive >= 0.75:
        return "consistent_negative"
    if stats["no_change"] >= 3 and stats["no_change"] / conclusive >= 0.75:
        return "mostly_stable"
    return "mixed"


def summarize_growth_experiments(
    evaluations: list[dict[str, Any]],
    actions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarize published edits once each, with no cross-format strategy pooling."""
    actions_by_id = {
        str(action.get("id")): action
        for action in (actions or [])
        if isinstance(action, dict) and action.get("id")
    }
    collapsed = _collapse_action_evaluations(evaluations or [])
    counts = {outcome: 0 for outcome in _OUTCOMES}
    family_counts: dict[tuple[str, str, str, tuple[str, ...]], dict[str, int]] = {}
    format_counts: dict[str, dict[str, int]] = {}
    rows = []
    excluded = 0
    unmatched = 0

    for result in collapsed:
        action_id = str(result.get("action_id") or "")
        action = actions_by_id.get(action_id)
        if not action:
            unmatched += 1
            continue
        if not _is_learning_eligible_action(action):
            excluded += 1
            continue

        outcome = result.get("action_outcome")
        if outcome not in _OUTCOMES:
            outcome = "inconclusive"
        counts[outcome] += 1

        creator_content_type = _trusted_format(action)
        diagnosis, action_type, changed_fields = _action_learning_family(action)
        family = (creator_content_type, diagnosis, action_type, changed_fields)
        family_stat = family_counts.setdefault(family, {
            "actions": 0,
            "improved": 0,
            "declined": 0,
            "no_change": 0,
            "inconclusive": 0,
        })
        family_stat["actions"] += 1
        family_stat[outcome] += 1

        format_stat = format_counts.setdefault(creator_content_type, {
            "actions": 0,
            "improved": 0,
            "declined": 0,
            "no_change": 0,
            "inconclusive": 0,
        })
        format_stat["actions"] += 1
        format_stat[outcome] += 1

        diagnostics = result.get("action_diagnostics") or {}
        deltas = result.get("metric_deltas") or {}
        rows.append({
            "action_id": action_id,
            "video_id": result.get("video_id") or action.get("video_id") or "",
            "creator_content_type": creator_content_type,
            "diagnosis": diagnosis,
            "action_type": action_type,
            "changed_fields": list(changed_fields),
            "observation_days": result.get("observation_days"),
            "observation_windows": result.get("observation_windows") or [],
            "outcome": outcome,
            "reason_code": diagnostics.get("reason_code") or "unspecified",
            "reason": diagnostics.get("reason") or "",
            "ctr_delta_absolute": deltas.get("ctr_delta_absolute"),
            "views_growth_percent": deltas.get("views_growth_percent"),
            "average_view_percentage_delta": deltas.get("avp_delta_absolute"),
            "subscribers_delta": deltas.get("subs_delta"),
            "evaluated_at": result.get("evaluated_at"),
        })

    rows.sort(
        key=lambda row: (
            str(row.get("evaluated_at") or ""),
            str(row.get("action_id") or ""),
        ),
        reverse=True,
    )
    family_rows = [
        {
            "creator_content_type": family[0],
            "diagnosis": family[1],
            "action_type": family[2],
            "changed_fields": list(family[3]),
            **stats,
            "learning_signal": _learning_signal(stats),
        }
        for family, stats in family_counts.items()
    ]
    family_rows.sort(
        key=lambda row: (
            -row["actions"],
            row["creator_content_type"],
            row["diagnosis"],
            row["changed_fields"],
        )
    )
    format_rows = [
        {
            "creator_content_type": content_type,
            **stats,
            "learning_signal": _learning_signal(stats),
        }
        for content_type, stats in format_counts.items()
    ]
    format_rows.sort(key=lambda row: (-row["actions"], row["creator_content_type"]))

    return {
        "observation_rows": len(evaluations or []),
        "distinct_actions": len(collapsed),
        "eligible_actions": len(rows),
        "excluded_actions": excluded,
        "unmatched_actions": unmatched,
        "outcomes": counts,
        "formats": format_rows,
        "families": family_rows,
        "actions": rows,
    }
