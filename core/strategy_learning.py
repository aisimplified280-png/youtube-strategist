"""Learning loop, multi-window performance evaluation, and safe rollback for YouTube metadata."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import youtube_analytics_connector as connector
from core.metadata_diff import metadata_changed_fields

log = logging.getLogger("youtube-strategy-learning")
from core.derived_metrics_policy import derived_metrics_allowed as is_derived_metrics_allowed

EVALUATION_WINDOWS = (7, 14, 28)
VIDEO_METRICS = (
    "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
    "likes,comments,shares,subscribersGained,subscribersLost"
)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_metric_deltas(
    baseline: Dict[str, Any],
    post: Dict[str, Any],
) -> Dict[str, Any]:
    """Compute absolute and percentage deltas between baseline and post-change metrics."""
    deltas: Dict[str, Any] = {}

    # CTR
    base_ctr = baseline.get("ctr_percent")
    post_ctr = post.get("ctr_percent")
    if _number(base_ctr) and _number(post_ctr):
        deltas["ctr_delta_absolute"] = round(post_ctr - base_ctr, 3)
        if base_ctr > 0:
            deltas["ctr_growth_percent"] = round(((post_ctr - base_ctr) / base_ctr) * 100, 2)

    # Impressions
    base_imp = baseline.get("impressions")
    post_imp = post.get("impressions")
    if _number(base_imp) and _number(post_imp):
        deltas["impressions_delta"] = post_imp - base_imp
        if base_imp > 0:
            deltas["impressions_growth_percent"] = round(((post_imp - base_imp) / base_imp) * 100, 2)

    # Views
    base_views = baseline.get("views")
    post_views = post.get("views")
    if _number(base_views) and _number(post_views):
        deltas["views_delta"] = post_views - base_views
        if base_views > 0:
            deltas["views_growth_percent"] = round(((post_views - base_views) / base_views) * 100, 2)

    # Average view percentage
    base_avp = baseline.get("average_view_percentage")
    post_avp = post.get("average_view_percentage")
    if _number(base_avp) and _number(post_avp):
        deltas["avp_delta_absolute"] = round(post_avp - base_avp, 2)

    # Subscribers gained
    base_subs = baseline.get("subscribers_gained")
    post_subs = post.get("subscribers_gained")
    if _number(base_subs) and _number(post_subs):
        deltas["subs_delta"] = post_subs - base_subs

    return deltas


def _sample_meets(value: Any, minimum: float) -> bool:
    return _number(value) and value >= minimum


def classify_evaluation_with_diagnostics(
    baseline: Dict[str, Any],
    post: Dict[str, Any],
    deltas: Dict[str, Any],
) -> Tuple[str, Dict[str, Any]]:
    """Classify an action only when its comparison has a defensible sample.

    Reach and CTR require at least 50 impressions in both matched windows.
    View growth requires at least 10 views in both windows. Retention and
    subscriber-gain deltas require at least 20 views in both windows.
    Missing values are never treated as zero.
    """
    base_imp = baseline.get("impressions")
    post_imp = post.get("impressions")
    base_views = baseline.get("views")
    post_views = post.get("views")

    ctr_delta = deltas.get("ctr_delta_absolute")
    impressions_growth = deltas.get("impressions_growth_percent")
    views_growth = deltas.get("views_growth_percent")
    avp_delta = deltas.get("avp_delta_absolute")
    subs_delta = deltas.get("subs_delta")

    reach_eligible = (
        _sample_meets(base_imp, 50)
        and _sample_meets(post_imp, 50)
    )
    ctr_eligible = reach_eligible and _number(ctr_delta)
    impressions_eligible = reach_eligible and _number(impressions_growth)
    views_eligible = (
        _sample_meets(base_views, 10)
        and _sample_meets(post_views, 10)
        and _number(views_growth)
    )
    deep_view_sample = (
        _sample_meets(base_views, 20)
        and _sample_meets(post_views, 20)
    )
    retention_eligible = deep_view_sample and _number(avp_delta)
    subscribers_eligible = deep_view_sample and _number(subs_delta)

    positive_signals: List[str] = []
    negative_signals: List[str] = []
    eligible_signals: List[str] = []

    if impressions_eligible:
        eligible_signals.append("impressions")
        if impressions_growth >= 20.0:
            positive_signals.append("impressions")
        elif impressions_growth <= -20.0:
            negative_signals.append("impressions")

    if ctr_eligible:
        eligible_signals.append("ctr")
        if ctr_delta >= 0.3:
            positive_signals.append("ctr")
        elif ctr_delta <= -0.5:
            negative_signals.append("ctr")

    if views_eligible:
        eligible_signals.append("views")
        if views_growth >= 15.0:
            positive_signals.append("views")
        elif views_growth <= -20.0:
            negative_signals.append("views")

    if retention_eligible:
        eligible_signals.append("retention")
        if avp_delta >= 5.0:
            positive_signals.append("retention")
        elif avp_delta <= -5.0:
            negative_signals.append("retention")

    if subscribers_eligible:
        eligible_signals.append("subscriber_gains")
        if subs_delta >= 1:
            positive_signals.append("subscriber_gains")
        elif subs_delta <= -1:
            negative_signals.append("subscriber_gains")

    if positive_signals and negative_signals:
        outcome = "inconclusive"
        reason_code = "mixed_performance_signals"
        reason = (
            "Eligible metrics conflict: positive signal(s) "
            + ", ".join(positive_signals)
            + " and negative signal(s) "
            + ", ".join(negative_signals)
            + ". The result is not attributed as a success or failure."
        )
    elif negative_signals:
        outcome = "declined"
        reason_code = "performance_declined"
        reason = "Sufficiently sampled metric(s) declined: " + ", ".join(negative_signals) + "."
    elif positive_signals:
        outcome = "improved"
        reason_code = "performance_improved"
        reason = "Sufficiently sampled metric(s) improved: " + ", ".join(positive_signals) + "."
    elif eligible_signals:
        outcome = "no_change"
        reason_code = "stable_with_sufficient_sample"
        reason = (
            "At least one metric met its minimum sample requirement, and no measured "
            "signal crossed the improvement or decline threshold."
        )
    else:
        outcome = "inconclusive"
        reach_values_present = _number(base_imp) and _number(post_imp)
        view_values_present = _number(base_views) and _number(post_views)
        reach_insufficient = not (
            _sample_meets(base_imp, 50) and _sample_meets(post_imp, 50)
        )
        views_insufficient = not (
            _sample_meets(base_views, 10) and _sample_meets(post_views, 10)
        )

        if not reach_values_present and not view_values_present:
            reason_code = "reach_and_view_data_unavailable"
            reason = (
                "Neither comparable reach nor view totals were available for both "
                "windows; missing values were not treated as zero."
            )
        elif not reach_values_present:
            reason_code = "missing_impression_comparison"
            reason = (
                "CTR could not be judged because impressions were unavailable for "
                "at least one of the two windows."
            )
        elif not view_values_present:
            reason_code = "missing_view_comparison"
            reason = (
                "View growth could not be judged because views were unavailable "
                "for at least one of the two windows."
            )
        elif reach_insufficient and views_insufficient:
            reason_code = "insufficient_reach_and_view_sample"
            reason = (
                "Neither comparison met its minimum sample: CTR needs at least 50 "
                "impressions in both windows; view growth needs at least 10 views "
                "in both windows."
            )
        elif reach_insufficient:
            reason_code = "insufficient_impression_sample"
            reason = (
                "CTR could not be judged because both windows need at least 50 "
                "reported impressions."
            )
        elif views_insufficient:
            reason_code = "insufficient_view_sample"
            reason = (
                "View growth could not be judged because both windows need at least "
                "10 reported views."
            )
        else:
            reason_code = "insufficient_comparable_metrics"
            reason = (
                "The available metrics did not produce a sufficiently sampled "
                "comparison for CTR, views, or retention."
            )

    diagnostics = {
        "reason_code": reason_code,
        "reason": reason,
        "eligible_signals": eligible_signals,
        "positive_signals": positive_signals,
        "negative_signals": negative_signals,
        "thresholds": {
            "impressions_per_window_for_reach_and_ctr": 50,
            "views_per_window_for_view_growth": 10,
            "views_per_window_for_retention_and_subscriber_gains": 20,
            "impressions_improved_growth_percent": 20.0,
            "impressions_declined_growth_percent": -20.0,
            "ctr_improved_delta_points": 0.3,
            "ctr_declined_delta_points": -0.5,
            "views_improved_growth_percent": 15.0,
            "views_declined_growth_percent": -20.0,
            "retention_improved_delta_points": 5.0,
            "retention_declined_delta_points": -5.0,
            "subscriber_gains_improved_delta": 1,
            "subscriber_gains_declined_delta": -1,
        },
    }
    return outcome, diagnostics


def classify_evaluation_outcome(
    baseline: Dict[str, Any],
    post: Dict[str, Any],
    deltas: Dict[str, Any],
) -> str:
    """Compatibility wrapper returning only the classified outcome."""
    return classify_evaluation_with_diagnostics(baseline, post, deltas)[0]


def evaluate_action_performance(
    analytics,
    reporting,
    credentials,
    action: Dict[str, Any],
    observation_days: int,
    *,
    today: Optional[date] = None,
) -> Optional[Dict[str, Any]]:
    """Measure post-change performance vs matched baseline pre-change window."""
    today = today or date.today()
    executed_str = action.get("executed_at") or action.get("created_at")
    if not executed_str:
        return None

    try:
        if "T" in executed_str:
            exec_date = datetime.fromisoformat(executed_str.replace("Z", "+00:00")).date()
        else:
            exec_date = date.fromisoformat(executed_str[:10])
    except (ValueError, TypeError):
        return None

    days_since = (today - exec_date).days
    # Allow 3 days YouTube Analytics lag
    required_days = observation_days + 3
    if days_since < required_days:
        return None

    video_id = action.get("video_id")
    if not video_id:
        return None

    # Baseline window: [exec_date - observation_days .. exec_date - 1]
    base_start = exec_date - timedelta(days=observation_days)
    base_end = exec_date - timedelta(days=1)

    # Post window: [exec_date + 1 .. exec_date + observation_days]
    post_start = exec_date + timedelta(days=1)
    post_end = exec_date + timedelta(days=observation_days)

    try:
        base_rows = connector._query_analytics(
            analytics, base_start.isoformat(), base_end.isoformat(),
            VIDEO_METRICS, video_ids=[video_id], dimensions="video",
        )
        post_rows = connector._query_analytics(
            analytics, post_start.isoformat(), post_end.isoformat(),
            VIDEO_METRICS, video_ids=[video_id], dimensions="video",
        )
    except Exception as error:
        log.warning("Analytics query failed for video %s evaluation: %s", video_id, error)
        return None

    base_metric = base_rows[0] if base_rows else {}
    post_metric = post_rows[0] if post_rows else {}

    # Reach / CTR queries
    import youtube_dashboard
    try:
        base_reach, base_status = youtube_dashboard.fetch_reach_metrics(
            reporting, credentials, [video_id], base_start, base_end
        )
        post_reach, post_status = youtube_dashboard.fetch_reach_metrics(
            reporting, credentials, [video_id], post_start, post_end
        )
    except Exception as error:
        log.warning("Reporting reach query failed for video %s evaluation: %s", video_id, error)
        base_reach, post_reach = {}, {}

    base_r = base_reach.get(video_id) or {}
    post_r = post_reach.get(video_id) or {}

    baseline_data = {
        "period": f"{base_start.isoformat()}..{base_end.isoformat()}",
        "views": base_metric.get("views"),
        "impressions": base_r.get("impressions"),
        "ctr_percent": base_r.get("ctr"),
        "average_view_percentage": base_metric.get("averageViewPercentage"),
        "subscribers_gained": base_metric.get("subscribersGained"),
    }
    post_data = {
        "period": f"{post_start.isoformat()}..{post_end.isoformat()}",
        "views": post_metric.get("views"),
        "impressions": post_r.get("impressions"),
        "ctr_percent": post_r.get("ctr"),
        "average_view_percentage": post_metric.get("averageViewPercentage"),
        "subscribers_gained": post_metric.get("subscribersGained"),
    }

    deltas = compute_metric_deltas(baseline_data, post_data)
    outcome, diagnostics = classify_evaluation_with_diagnostics(
        baseline_data, post_data, deltas
    )
    # Reason codes live in the existing JSON evaluation payload; no table,
    # schema, or additional YouTube Analytics fields are required.
    deltas["evaluation_diagnostics"] = diagnostics

    return {
        "action_id": action.get("id"),
        "video_id": video_id,
        "observation_days": observation_days,
        "baseline_metrics": baseline_data,
        "post_metrics": post_data,
        "metric_deltas": deltas,
        "outcome": outcome,
        "evaluated_at": _utc_now(),
    }


def record_channel_evaluations(
    store,
    analytics,
    reporting,
    credentials,
    owner_key: str,
    *,
    today: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """Scan published actions only after derived-metrics approval is enabled."""
    if not is_derived_metrics_allowed():
        log.info("Skipping empirical action evaluations: derived-metrics approval is disabled.")
        return []
    recorded = []
    actions = store.list_strategy_actions(status="auto_published", limit=50)
    actions.extend(store.list_strategy_actions(status="approved_published", limit=50))

    existing_evals = store.list_action_evaluations(limit=100)
    evaluated_keys = {
        (ev.get("action_id"), ev.get("observation_days"))
        for ev in existing_evals
    }

    for action in actions:
        action_id = action.get("id")
        if not action_id:
            continue
        for window in EVALUATION_WINDOWS:
            if (action_id, window) in evaluated_keys:
                continue
            eval_data = evaluate_action_performance(
                analytics, reporting, credentials, action, window, today=today
            )
            if eval_data:
                try:
                    res = store.create_action_evaluation(owner_key, eval_data)
                    recorded.append(res)
                    evaluated_keys.add((action_id, window))
                except Exception as error:
                    log.warning("Could not persist evaluation for action %s window %sd: %s", action_id, window, error)
    return recorded


def _classify_stored_evaluation(
    evaluation: Dict[str, Any],
) -> Tuple[str, Dict[str, Any]]:
    """Re-score stored evidence using current minimum-sample guardrails."""
    baseline = evaluation.get("baseline_metrics") or {}
    post = evaluation.get("post_metrics") or {}
    stored_deltas = evaluation.get("metric_deltas") or {}
    numeric_deltas = {
        key: value for key, value in stored_deltas.items()
        if key != "evaluation_diagnostics"
    }

    if baseline or post:
        return classify_evaluation_with_diagnostics(baseline, post, numeric_deltas)

    # Legacy rows without comparable metric payloads cannot prove improvement,
    # decline, or stability. Never learn from an outcome label without evidence.
    diagnostics = stored_deltas.get("evaluation_diagnostics") or {
        "reason_code": "missing_stored_metrics",
        "reason": "The stored evaluation does not contain comparable metric values.",
        "eligible_signals": [],
    }
    return "inconclusive", diagnostics


def _collapse_action_evaluations(
    evaluations: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Give each published metadata action one vote, not one vote per window.

    7-, 14-, and 28-day rows overlap. If sample-qualified windows disagree, the
    action is conservatively inconclusive. Otherwise the longest conclusive
    window is used; if no window is conclusive, the longest diagnostic window
    represents the action.
    """
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for evaluation in evaluations:
        action_id = str(evaluation.get("action_id") or "").strip()
        if action_id:
            grouped.setdefault(action_id, []).append(evaluation)

    collapsed: List[Dict[str, Any]] = []
    for action_id, rows in grouped.items():
        classified = []
        for evaluation in rows:
            outcome, diagnostics = _classify_stored_evaluation(evaluation)
            try:
                days = int(evaluation.get("observation_days") or 0)
            except (TypeError, ValueError):
                days = 0
            classified.append((evaluation, outcome, diagnostics, days))

        conclusive = [
            item for item in classified
            if item[1] in {"improved", "declined", "no_change"}
        ]
        conclusive_outcomes = {item[1] for item in conclusive}

        if len(conclusive_outcomes) > 1:
            selected = max(conclusive, key=lambda item: item[3])
            window_results = [
                {
                    "observation_days": item[3],
                    "outcome": item[1],
                }
                for item in sorted(classified, key=lambda item: item[3])
            ]
            action_outcome = "inconclusive"
            action_diagnostics = {
                "reason_code": "conflicting_observation_windows",
                "reason": (
                    "The same edit had different sample-qualified outcomes across "
                    "overlapping observation windows. It counts once as inconclusive."
                ),
                "eligible_signals": [],
                "window_results": window_results,
            }
        elif conclusive:
            selected = max(conclusive, key=lambda item: item[3])
            action_outcome = selected[1]
            action_diagnostics = selected[2]
        else:
            selected = max(classified, key=lambda item: item[3])
            action_outcome = "inconclusive"
            action_diagnostics = selected[2]

        result = dict(selected[0])
        result["action_id"] = action_id
        result["action_outcome"] = action_outcome
        result["action_diagnostics"] = action_diagnostics
        result["observation_windows"] = sorted({
            item[3] for item in classified if item[3] > 0
        })
        collapsed.append(result)

    return collapsed


_CONFIRMED_CREATOR_CONTENT_TYPES = {
    "SHORTS", "VIDEO_ON_DEMAND", "LIVE_STREAM", "STORY",
}


def _action_learning_family(
    action: Dict[str, Any],
) -> Tuple[str, str, str, Tuple[str, ...]]:
    """Fingerprint a strategy family within its trusted YouTube format cohort."""
    evidence = action.get("evidence") or {}
    raw_content_type = (
        str(evidence.get("creator_content_type") or "").strip().upper()
        if isinstance(evidence, dict) else ""
    )
    creator_content_type = (
        raw_content_type
        if raw_content_type in _CONFIRMED_CREATOR_CONTENT_TYPES
        else "UNCONFIRMED"
    )
    diagnosis = str(action.get("diagnosis") or "unknown").strip().lower() or "unknown"
    action_type = (
        str(action.get("action_type") or "metadata_optimization").strip().lower()
        or "metadata_optimization"
    )
    changed_fields = tuple(metadata_changed_fields(
        action.get("before_metadata") or {},
        action.get("proposed_metadata") or {},
    ))
    return creator_content_type, diagnosis, action_type, changed_fields


def _is_learning_eligible_action(action: Dict[str, Any]) -> bool:
    """Exclude non-live, reversed, or shadow-only actions from strategy learning."""
    status = str(action.get("status") or "").strip().lower()
    if status and status not in {"auto_published", "approved_published"}:
        return False
    if action.get("rollback_of"):
        return False
    evidence = action.get("evidence") or {}
    if isinstance(evidence, dict) and evidence.get("rollback") is True:
        return False
    return True


def _build_action_family_stats(
    action_results: List[Dict[str, Any]],
    actions_by_id: Dict[str, Dict[str, Any]],
) -> Dict[Tuple[str, str, str, Tuple[str, ...]], Dict[str, int]]:
    """Count distinct eligible actions by format, diagnosis, and changed fields."""
    groups: Dict[Tuple[str, str, str, Tuple[str, ...]], Dict[str, int]] = {}
    seen_action_ids = set()

    for result in action_results:
        action_id = str(result.get("action_id") or "")
        if not action_id or action_id in seen_action_ids:
            continue
        action = actions_by_id.get(action_id) or {}
        if not action or not _is_learning_eligible_action(action):
            continue
        seen_action_ids.add(action_id)

        family = _action_learning_family(action)
        counts = groups.setdefault(family, {
            "actions": 0,
            "improved": 0,
            "declined": 0,
            "no_change": 0,
            "inconclusive": 0,
        })
        counts["actions"] += 1
        outcome = result.get("action_outcome")
        if outcome not in {"improved", "declined", "no_change"}:
            outcome = "inconclusive"
        counts[outcome] += 1

    return groups


def _directional_action_families(
    family_stats: Dict[Tuple[str, str, str, Tuple[str, ...]], Dict[str, int]],
    *,
    minimum_actions: int = 5,
    minimum_conclusive: int = 3,
    directional_share: float = 0.75,
) -> set:
    """Return only families with enough independent outcomes for a directional hint."""
    directional = set()
    for family, counts in family_stats.items():
        _creator_content_type, diagnosis, _action_type, fields = family
        # Without a known diagnosis and actual changed fields, the examples
        # cannot be considered members of a comparable strategy family.
        if diagnosis == "unknown" or not fields:
            continue
        conclusive = counts["improved"] + counts["declined"] + counts["no_change"]
        if counts["actions"] < minimum_actions or conclusive < minimum_conclusive:
            continue
        if (
            counts["improved"] >= minimum_conclusive
            and counts["improved"] / conclusive >= directional_share
        ):
            directional.add(family)
        elif (
            counts["declined"] >= minimum_conclusive
            and counts["declined"] / conclusive >= directional_share
        ):
            directional.add(family)
    return directional


def _summarize_action_families(
    action_results: List[Dict[str, Any]],
    actions_by_id: Dict[str, Dict[str, Any]],
    *,
    minimum_actions: int = 5,
    minimum_conclusive: int = 3,
    directional_share: float = 0.75,
    limit: int = 6,
) -> List[str]:
    """Summarize outcome patterns using independent, sample-qualified actions."""
    groups = _build_action_family_stats(action_results, actions_by_id)
    directional = _directional_action_families(
        groups,
        minimum_actions=minimum_actions,
        minimum_conclusive=minimum_conclusive,
        directional_share=directional_share,
    )
    ordered = sorted(
        groups.items(),
        key=lambda item: (-item[1]["actions"], item[0]),
    )
    lines = []
    for family, counts in ordered[:max(1, min(limit, 10))]:
        creator_content_type, diagnosis, action_type, fields = family
        field_label = "+".join(fields) if fields else "unknown_fields"
        conclusive = counts["improved"] + counts["declined"] + counts["no_change"]
        label = (
            f"format={creator_content_type} / {diagnosis} / "
            f"{action_type} / fields={field_label}"
        )
        lines.append(
            f"- {label}: {counts['actions']} distinct action(s); "
            f"{conclusive} sample-qualified "
            f"({counts['improved']} improved, {counts['declined']} declined, "
            f"{counts['no_change']} stable); "
            f"{counts['inconclusive']} inconclusive."
        )

        if counts["actions"] < minimum_actions or conclusive < minimum_conclusive:
            lines.append(
                f"  Not enough evidence for a directional pattern: require at least "
                f"{minimum_actions} distinct actions and {minimum_conclusive} "
                "sample-qualified action outcomes in this exact family."
            )
        elif family in directional and counts["improved"] / conclusive >= directional_share:
            lines.append(
                "  Preliminary positive signal only. Reuse cautiously only when the "
                "format, diagnosis, changed fields, and video context are comparable; "
                "this is not proof of causation."
            )
        elif family in directional and counts["declined"] / conclusive >= directional_share:
            lines.append(
                "  Preliminary negative signal only. Avoid treating this exact "
                "approach as a default within this format cohort; this is not proof of causation."
            )
        else:
            lines.append(
                "  No consistent directional result. Do not label this family "
                "as a winning or losing strategy."
            )

    return lines


def format_learning_feedback_for_prompt(
    store,
    owner_key: str,
    limit: int = 6,
) -> str:
    """Format action-level learning only after derived-metrics approval is enabled."""
    if not is_derived_metrics_allowed():
        return ""
    try:
        # Both methods apply the verified store owner's filter and cap reads at
        # 100 rows. Loading actions in one bounded call avoids one database
        # request per observation window.
        evals = store.list_action_evaluations(limit=100)
    except Exception:
        return ""

    if not evals:
        return ""

    try:
        actions = store.list_strategy_actions(limit=100)
    except Exception:
        actions = []

    actions_by_id = {
        str(action.get("id")): action
        for action in actions
        if isinstance(action, dict) and action.get("id")
    }

    action_results = _collapse_action_evaluations(evals)

    # Compatibility fallback for small stores/mocks and a few missing recent
    # action rows. Production's bounded bulk read handles the normal path.
    missing_ids = [
        str(item.get("action_id"))
        for item in action_results
        if (
            str(item.get("action_id") or "") not in actions_by_id
            and item.get("action_outcome") in {"improved", "declined"}
        )
    ]
    if len(missing_ids) <= 10:
        for action_id in missing_ids:
            try:
                action = store.get_strategy_action(action_id) or {}
                if action:
                    actions_by_id[action_id] = action
            except Exception:
                continue

    eligible_results = []
    unmapped_actions = 0
    for result in action_results:
        action = actions_by_id.get(str(result.get("action_id") or ""))
        if not action:
            unmapped_actions += 1
            # Without the action's diagnosis/metadata diff, a positive or
            # negative label cannot be assigned to a strategy family. Retain
            # existing inconclusive evidence in the channel count only.
            if result.get("action_outcome") in {"improved", "declined", "no_change"}:
                result["action_outcome"] = "inconclusive"
                result["action_diagnostics"] = {
                    "reason_code": "missing_action_metadata",
                    "reason": (
                        "The action metadata needed to identify its strategy family "
                        "was unavailable; this result is excluded from directional learning."
                    ),
                    "eligible_signals": [],
                }
            eligible_results.append(result)
            continue
        if not _is_learning_eligible_action(action):
            continue
        eligible_results.append(result)

    if not eligible_results:
        return (
            "Empirical Learning from Past Automated Optimizations on this Channel:\n"
            "No owner-scoped, currently published strategy actions could be matched "
            "to the stored evaluation history. Do not infer a strategy winner.\n"
        )

    outcome_counts = {
        "improved": 0,
        "declined": 0,
        "no_change": 0,
        "inconclusive": 0,
    }
    reason_counts: Dict[str, int] = {}
    for result in eligible_results:
        outcome = result.get("action_outcome")
        if outcome not in outcome_counts:
            outcome = "inconclusive"
        outcome_counts[outcome] += 1
        if outcome == "inconclusive":
            diagnostics = result.get("action_diagnostics") or {}
            reason_code = str(diagnostics.get("reason_code") or "unspecified")
            reason_counts[reason_code] = reason_counts.get(reason_code, 0) + 1

    summary = [
        "Action-level coverage (one vote per published metadata edit):",
        (
            f"- Reviewed {len(evals)} observation window(s) across "
            f"{len(eligible_results)} distinct action(s): "
            f"{outcome_counts['improved']} improved, "
            f"{outcome_counts['declined']} declined, "
            f"{outcome_counts['no_change']} stable, "
            f"{outcome_counts['inconclusive']} inconclusive."
        ),
        "- Overlapping 7-, 14-, and 28-day windows are reconciled into one action result; "
        "they are never counted as independent experiments.",
    ]

    if reason_counts:
        leading_reason = max(reason_counts.items(), key=lambda item: item[1])
        summary.append(
            f"- Most common inconclusive action reason: {leading_reason[0]} "
            f"({leading_reason[1]} distinct action(s))."
        )
        summary.append(
            "- Inconclusive means insufficient or conflicting evidence, not success "
            "and not failure. It is not proof of causation. Do not generalize from "
            "these edits or raise confidence because an inconclusive result exists."
        )

    if outcome_counts["no_change"]:
        summary.append(
            "- Stable results are neutral evidence; do not present them as a growth win."
        )
    if unmapped_actions:
        summary.append(
            f"- {unmapped_actions} action(s) could not be matched to current owner-scoped "
            "action metadata and were excluded from strategy-family comparisons."
        )

    family_stats = _build_action_family_stats(eligible_results, actions_by_id)
    directional_families = _directional_action_families(
        family_stats,
        minimum_actions=5,
        minimum_conclusive=3,
        directional_share=0.75,
    )
    family_lines = _summarize_action_families(
        eligible_results,
        actions_by_id,
        minimum_actions=5,
        minimum_conclusive=3,
        directional_share=0.75,
        limit=6,
    )

    examples = []
    for result in eligible_results:
        outcome = result.get("action_outcome")
        if outcome not in {"improved", "declined"}:
            continue

        action = actions_by_id.get(str(result.get("action_id") or "")) or {}
        title = action.get("video_title") or "an earlier video"
        days = result.get("observation_days")
        deltas = result.get("metric_deltas") or {}
        ctr_delta = deltas.get("ctr_delta_absolute")
        views_growth = deltas.get("views_growth_percent")
        delta_summary = ", ".join(filter(None, [
            f"{ctr_delta:+.2f} percentage points CTR" if _number(ctr_delta) else "",
            f"{views_growth:+.1f}% views" if _number(views_growth) else "",
        ])) or outcome
        tested_title = (action.get("proposed_metadata") or {}).get("title") or "(not recorded)"
        diagnostics = result.get("action_diagnostics") or {}
        reason_code = diagnostics.get("reason_code") or "classified_with_sample_guardrails"
        family = _action_learning_family(action)
        # Individual examples are exposed only after their family clears the
        # same independent-action and conclusive-outcome threshold as rollups.
        if family not in directional_families:
            continue
        family_label = (
            f"format={family[0]} / {family[1]} / fields={'+'.join(family[3]) if family[3] else 'unknown_fields'}"
        )

        examples.append(
            f"- Video '{title}' ({days}-day action-level result: {outcome.upper()}; "
            f"{delta_summary}; {family_label}; reason: {reason_code}). "
            f"Tested title: '{tested_title}'. "
            + (
                "Use as a channel-specific positive example only when the same "
                "strategy family and context are comparable; replicate this clarity cautiously."
                if outcome == "improved"
                else "Avoid repeating the tested approach without a materially different, "
                "evidence-based rationale."
            )
        )
        if len(examples) >= max(1, min(int(limit), 10)):
            break

    return (
        "Empirical Learning from Past Automated Optimizations on this Channel:\n"
        "Channel Strategy empirical evaluation guardrails:\n"
        + "\n".join(summary)
        + (
            "\nStrategy-family outcome rollups (grouped by diagnosis and exact changed fields):\n"
            + "\n".join(family_lines)
            if family_lines else ""
        )
        + ("\nConclusive action-level examples:\n" + "\n".join(examples) if examples else "")
        + "\nOnly sample-qualified, action-level outcomes may guide future proposals. "
        "Do not treat repeated windows as independent evidence, and do not claim causation.\n"
    )


def rollback_strategy_action(
    store,
    youtube,
    owner_key: str,
    action_id: str,
) -> Tuple[bool, str]:
    """Safely restore a video's stored before_metadata to undo a previous optimization."""
    if not store:
        return False, "Persistent store is required."
    if not youtube:
        return False, "Connected YouTube client is required for rollback."

    action = store.get_strategy_action(action_id)
    if not action:
        return False, f"Action {action_id} not found."

    status = action.get("status")
    if status not in {"auto_published", "approved_published", "shadow_published"}:
        return False, f"Action status '{status}' cannot be rolled back. Only published actions qualify."

    video_id = action.get("video_id")
    before_meta = action.get("before_metadata") or {}
    if not video_id or not before_meta.get("title"):
        return False, "Action does not have valid stored before_metadata to restore."

    # If it was only shadow published, update store without YouTube API call
    if status == "shadow_published":
        store.update_strategy_action(action_id, owner_key, {
            "status": "rolled_back",
            "reason": (action.get("reason") or "") + " (Shadow proposal rolled back/cleared by owner.)",
            "updated_at": _utc_now(),
        })
        return True, "Shadow proposal marked as rolled back."

    # Live rollback
    try:
        current_live = connector.fetch_video_snippet(youtube, video_id)
        current_meta = {
            "title": current_live.get("title") or "",
            "description": current_live.get("description") or "",
            "tags": list(current_live.get("tags") or []),
            "categoryId": current_live.get("categoryId") or "",
        }
    except Exception as error:
        return False, f"Could not fetch current live video metadata: {error}"

    # Target metadata to restore is the original before_metadata
    target_meta = {
        "title": before_meta.get("title") or "",
        "description": before_meta.get("description") or "",
        "tags": list(before_meta.get("tags") or []),
        "categoryId": before_meta.get("categoryId") or current_meta.get("categoryId") or "22",
    }

    digest = connector.metadata_proposal_digest(video_id, current_meta, target_meta)

    def audit_callback(entry):
        store.update_strategy_action(action_id, owner_key, {
            "audit_log": entry,
            "updated_at": _utc_now(),
        })

    try:
        applied = connector.apply_approved_dashboard_proposal(
            youtube, video_id, current_meta, target_meta, digest,
            audit_callback=audit_callback,
        )
        if not isinstance(applied, dict) or applied.get("result") != "success":
            raise RuntimeError("YouTube API did not confirm successful rollback.")

        # Record rollback action record
        store.create_strategy_action(owner_key, {
            "run_id": action.get("run_id"),
            "video_id": video_id,
            "video_title": target_meta["title"],
            "priority": 100,
            "action_type": "metadata_optimization",
            "classification": "major",
            "status": "approved_published",
            "cadence": action.get("cadence") or "daily",
            "rollback_of": action_id,
            "reason": f"Rollback to pre-optimization metadata (restoring original state from action {action_id}).",
            "evidence": {"rollback": True, "original_action_id": action_id},
            "before_metadata": current_meta,
            "proposed_metadata": target_meta,
            "after_metadata": target_meta,
            "approval_digest": digest,
            "model_name": "rollback_system",
            "executed_at": _utc_now(),
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
        })

        # Mark original action as rolled_back
        store.update_strategy_action(action_id, owner_key, {
            "status": "rolled_back",
            "reason": (action.get("reason") or "") + f" [Rolled back to original metadata on {_utc_now()}]",
            "updated_at": _utc_now(),
        })

        return True, f"Successfully rolled back video '{target_meta['title']}' to its pre-optimization state."
    except Exception as error:
        return False, f"Rollback failed: {type(error).__name__}: {str(error)[:500]}"

