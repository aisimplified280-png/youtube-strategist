"""Owner-scoped experiment measurement summaries for the strategist UI.

This module is a read-only presentation layer over existing evaluation and action
records. It adds no persistence and never treats overlapping windows as separate
experiments.
"""

from __future__ import annotations

from typing import Any

from core.strategy_learning import (
    _action_learning_family,
    _collapse_action_evaluations,
    _is_learning_eligible_action,
)


_OUTCOMES = ("improved", "declined", "no_change", "inconclusive")


def summarize_growth_experiments(
    evaluations: list[dict[str, Any]],
    actions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarize published edits once each, retaining coverage and diagnostic reasons."""
    actions_by_id = {
        str(action.get("id")): action
        for action in (actions or [])
        if isinstance(action, dict) and action.get("id")
    }
    collapsed = _collapse_action_evaluations(evaluations or [])
    counts = {outcome: 0 for outcome in _OUTCOMES}
    family_counts: dict[tuple[str, str, tuple[str, ...]], dict[str, int]] = {}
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

        diagnosis, action_type, changed_fields = _action_learning_family(action)
        family = (diagnosis, action_type, changed_fields)
        family_stat = family_counts.setdefault(family, {
            "actions": 0,
            "improved": 0,
            "declined": 0,
            "no_change": 0,
            "inconclusive": 0,
        })
        family_stat["actions"] += 1
        family_stat[outcome] += 1

        diagnostics = result.get("action_diagnostics") or {}
        deltas = result.get("metric_deltas") or {}
        rows.append({
            "action_id": action_id,
            "video_id": result.get("video_id") or action.get("video_id") or "",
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
            "diagnosis": family[0],
            "action_type": family[1],
            "changed_fields": list(family[2]),
            **stats,
        }
        for family, stats in family_counts.items()
    ]
    family_rows.sort(key=lambda row: (-row["actions"], row["diagnosis"], row["changed_fields"]))

    return {
        "observation_rows": len(evaluations or []),
        "distinct_actions": len(collapsed),
        "eligible_actions": len(rows),
        "excluded_actions": excluded,
        "unmatched_actions": unmatched,
        "outcomes": counts,
        "families": family_rows,
        "actions": rows,
    }
