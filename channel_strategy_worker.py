"""Daily owner-authorized YouTube strategy agent and guarded minor-metadata publisher."""

from __future__ import annotations

import json
import logging
import os
import re
import time as time_module
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from googleapiclient.discovery import build

import core.batch_metadata as batch_metadata
import youtube_analytics_connector as connector
from core.metadata_gatekeeper import evaluate_metadata_gatekeeper
from core.channel_intelligence import collect_channel_intelligence, recommend_schedule_changes
from core.metadata.resource import fetch_video_resource, normalize_video_resource
from core.channel_strategy_agent import (
    DEFAULT_STRATEGY_MODEL,
    DEFAULT_STRATEGY_FALLBACKS,
    DEFAULT_GROQ_STRATEGY_MODEL,
    DEFAULT_GROQ_STRATEGY_FALLBACKS,
    _chunks,
    classify_metadata_change,
    collect_channel_snapshot,
    evaluate_autonomous_policy,
    generate_strategy_report,
)
from core.llm import resolve_ai_profile
from core.persistent_store import SupabasePersistentStore
from core.derived_metrics_policy import (
    derived_metrics_allowed as is_derived_metrics_allowed,
    raw_metrics_only_strategy_snapshot,
)
from core.strategy_learning import (
    format_learning_feedback_for_prompt,
    record_channel_evaluations,
    rollback_strategy_action,
)
from metadata_snapshot_worker import resolve_channel_owner
from core.strategy_rag import retrieve_strategy_metadata_context
from worker import (
    _cipher,
    _get_owner_credentials,
    _record_live_metadata_snapshot,
    _snapshot_allows_publish,
)

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("youtube-channel-strategy-agent")
OWNER_CHANNEL_ID = connector.CHANNEL_ID


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _watchdog_already_claimed(existing_period_runs: list[dict], trigger_source: str) -> bool:
    """The backup trigger must not repeat a daily run already recorded by any source."""
    return trigger_source == "supabase_watchdog" and bool(existing_period_runs)


def _safe_metadata(snippet: dict) -> dict:
    return {
        "title": snippet.get("title") or "",
        "description": snippet.get("description") or "",
        "tags": list(snippet.get("tags") or []),
        "categoryId": snippet.get("categoryId") or "",
    }


def _compact_snapshot(snapshot: dict) -> dict:
    """Persist enough provenance for diagnosis without copying the full video catalogue."""
    return {
        key: snapshot.get(key)
        for key in (
            "metrics_period", "catalogue", "channel_intelligence", "channel_metrics",
            "derived_metrics_allowed", "derived_metrics_status",
            "previous_channel_metrics", "period_deltas_percent",
            "channel_metrics_status", "previous_metrics_status",
            "daily_trend_status", "daily_trend", "traffic_sources_status",
            "traffic_sources", "reach_status", "video_analytics_statuses",
            "top_videos_by_views", "top_videos_by_subscriber_conversion",
            "unscored_short_duration_uploads", "opportunities", "growth_evidence_coverage",
        )
    }




def _stage_schedule_recommendations(
    store,
    youtube,
    owner_key: str,
    recommendations: list[dict],
) -> dict:
    """Persist exact schedule recommendations for owner review; never writes to YouTube."""
    counts = {"staged": 0, "duplicate_pending": 0, "stale": 0, "failed": 0}
    if youtube is None or not recommendations:
        return counts

    now = datetime.now(timezone.utc)
    for recommendation in recommendations:
        video_id = str(recommendation.get("video_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            counts["failed"] += 1
            continue

        try:
            recent_audits = store.list_metadata_editor_audits(
                video_id=video_id,
                limit=20,
                include_metadata=False,
            )
            expected_current = str(recommendation.get("current_publish_at") or "")
            expected_target = str(recommendation.get("recommended_publish_at") or "")
            duplicate = any(
                str((item.get("result") or {}).get("kind") or "") == "schedule_recommendation"
                and str(((item.get("result") or {}).get("schedule_recommendation") or {}).get("current_publish_at") or "") == expected_current
                and str(((item.get("result") or {}).get("schedule_recommendation") or {}).get("recommended_publish_at") or "") == expected_target
                and str(item.get("status") or "") in {
                    "pending_review", "approved", "publishing", "approved_published", "rejected"
                }
                for item in (recent_audits or [])
            )
            if duplicate:
                counts["duplicate_pending"] += 1
                continue

            # Re-fetch the live owner resource just before staging. The schedule
            # recommendation is discarded if the owner changed it after scanning.
            before = normalize_video_resource(fetch_video_resource(youtube, video_id))
            current_status = before.get("status") or {}
            if current_status.get("privacyStatus") != "private":
                counts["stale"] += 1
                continue
            current_raw = str(current_status.get("publishAt") or "")
            current_time = datetime.fromisoformat(current_raw.replace("Z", "+00:00"))
            if current_time.tzinfo is None:
                current_time = current_time.replace(tzinfo=timezone.utc)
            target_raw = str(recommendation.get("recommended_publish_at") or "")
            target_time = datetime.fromisoformat(target_raw.replace("Z", "+00:00"))
            if target_time.tzinfo is None:
                target_time = target_time.replace(tzinfo=timezone.utc)
            expected_raw = str(recommendation.get("current_publish_at") or "")
            expected_time = datetime.fromisoformat(expected_raw.replace("Z", "+00:00"))
            if expected_time.tzinfo is None:
                expected_time = expected_time.replace(tzinfo=timezone.utc)

            if (
                abs((current_time.astimezone(timezone.utc) - expected_time.astimezone(timezone.utc)).total_seconds()) > 1
                or target_time.astimezone(timezone.utc) <= now + timedelta(hours=48)
                or target_time == current_time
            ):
                counts["stale"] += 1
                continue

            proposed = deepcopy(before)
            proposed_status = deepcopy(current_status)
            proposed_status["privacyStatus"] = "private"
            proposed_status["publishAt"] = target_time.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            proposed["status"] = proposed_status
            digest = connector.metadata_proposal_digest(video_id, before, proposed)

            store.create_metadata_editor_audit({
                "video_id": video_id,
                "video_title": str(recommendation.get("title") or "")[:200],
                "before_metadata": before,
                "proposed_metadata": proposed,
                "updated_parts": ["status"],
                "approval_digest": digest,
                "status": "pending_review",
                "result": {
                    "kind": "schedule_recommendation",
                    "schedule_recommendation": recommendation,
                    "staging_note": "No schedule change has been made. Owner approval is required.",
                },
            })
            counts["staged"] += 1
        except Exception as error:
            counts["failed"] += 1
            log.warning("Could not stage schedule recommendation for %s: %s", video_id, error)
    return counts

def _infer_review_only_fields(candidate: dict, source: dict) -> list[str]:
    """Recover an omitted field list only from explicit, non-empty changed proposals.

    This repair is limited to review-only metadata-quality candidates. It never
    infers deletions, never invents content, and still relies on exact source
    evidence plus the downstream live-metadata equality check.
    """
    fields = []
    proposed_title = candidate.get("proposed_title")
    if (
        isinstance(proposed_title, str)
        and proposed_title.strip()
        and proposed_title.strip() != str(source.get("title") or "")
    ):
        fields.append("title")

    proposed_description = candidate.get("proposed_description")
    if (
        isinstance(proposed_description, str)
        and proposed_description.strip()
        and proposed_description.strip() != str(source.get("description") or "")
    ):
        fields.append("description")

    proposed_tags = candidate.get("proposed_tags")
    if isinstance(proposed_tags, list):
        normalized_tags = [str(tag).strip() for tag in proposed_tags if str(tag).strip()]
        source_tags = [str(tag).strip() for tag in (source.get("tags") or []) if str(tag).strip()]
        # Empty tags are ambiguous (no suggestion vs. deletion), so never infer
        # a tags change from an empty list.
        if normalized_tags and normalized_tags != source_tags:
            fields.append("tags")
    return fields


def _metadata_evidence_is_verbatim(factual_evidence: str, source_metadata: dict) -> bool:
    """Require one exact contiguous quote from a single source metadata field."""
    if not isinstance(factual_evidence, str) or not factual_evidence.strip():
        return False
    if not isinstance(source_metadata, dict):
        return False
    source_fields = [
        source_metadata.get("title") or "",
        source_metadata.get("description") or "",
        *(source_metadata.get("tags") or []),
    ]
    return any(
        isinstance(value, str) and factual_evidence in value
        for value in source_fields
    )


def _metadata_candidates(snapshot: dict, strategy_report: dict, limit: int = 3) -> list[dict]:
    """Accept measured packaging candidates or tightly constrained review-only metadata audits."""
    limit = max(0, min(int(limit), 10))
    if limit == 0:
        return []
    opportunities = snapshot.get("opportunities") or []
    unscored = snapshot.get("unscored_short_duration_uploads") or []
    evidence_pool = [*opportunities, *unscored]
    by_id = {
        str(item.get("video_id")): item
        for item in evidence_pool if item.get("video_id")
    }
    selected = []
    for item in strategy_report.get("metadata_candidates") or []:
        video_id = str(item.get("video_id") or "")
        evidence = by_id.get(video_id)
        if not evidence:
            continue
        reasons = evidence.get("reasons") or []
        has_ctr_evidence = any(
            isinstance(reason, str) and reason.startswith("Thumbnail CTR is ")
            for reason in reasons
        )
        impressions = evidence.get("impressions")
        ctr_eligible = (
            has_ctr_evidence
            and isinstance(impressions, (int, float))
            and not isinstance(impressions, bool)
            and impressions >= 50
        )

        # Metadata-quality candidates are never autonomous. They must be grounded
        # in an exact quote from the source metadata and request explicit review.
        confidence = item.get("confidence")
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = None
        fields = item.get("fields_to_modify")
        source = evidence.get("current_metadata") or {}
        repaired_fields = False
        if (
            item.get("diagnosis") == "metadata_quality"
            and isinstance(fields, list)
            and not fields
        ):
            inferred = _infer_review_only_fields(item, source)
            if inferred:
                fields = inferred
                repaired_fields = True
        factual_evidence = str(item.get("factual_evidence") or "").strip()
        factual_evidence_is_verbatim = _metadata_evidence_is_verbatim(
            factual_evidence, source
        )
        valid_fields = (
            isinstance(fields, list)
            and bool(fields)
            and set(fields).issubset({"title", "description", "tags"})
        )
        metadata_review_eligible = (
            item.get("diagnosis") == "metadata_quality"
            and item.get("decision") == "review"
            and confidence is not None
            and 0.60 <= confidence <= 0.84
            and valid_fields
            and factual_evidence_is_verbatim
            and bool(source.get("title"))
        )
        if item.get("diagnosis") == "metadata_quality":
            if not metadata_review_eligible:
                continue
        elif not ctr_eligible:
            continue

        merged = {
            **evidence,
            **item,
            "fields_to_modify": fields,
            "fields_to_modify_repaired": repaired_fields,
            "evidence_reasons": reasons,
            "reasons": reasons,
            "title": evidence.get("title") or item.get("video_title") or "",
            "current_metadata": source,
            "targeted_test": bool(evidence.get("targeted_test")),
        }
        if metadata_review_eligible:
            merged["decision"] = "review"
            merged["confidence"] = confidence
            merged["metadata_audit_only"] = True
            merged["rationale"] = (
                str(item.get("rationale") or "")
                + " Metadata-quality audit: explicitly held for owner review; "
                "no performance causation or autonomous publishing is permitted."
            ).strip()
        selected.append(merged)
        if len(selected) >= limit:
            break

    # Fill unused recommendation slots with independently measured CTR bottlenecks.
    # Previously this fallback ran only when the model returned zero candidates, so
    # a single model suggestion suppressed every other eligible evidence-backed item.
    # These deterministic additions are review-only and never authorize publishing.
    selected_ids = {str(item.get("video_id") or "") for item in selected}
    for evidence in opportunities:
        if len(selected) >= limit:
            break
        video_id = str(evidence.get("video_id") or "")
        if not video_id or video_id in selected_ids:
            continue
        reasons = evidence.get("reasons") or []
        impressions = evidence.get("impressions")
        if not (
            any(isinstance(reason, str) and reason.startswith("Thumbnail CTR is ") for reason in reasons)
            and isinstance(impressions, (int, float))
            and not isinstance(impressions, bool)
            and impressions >= 50
            and isinstance(evidence.get("current_metadata"), dict)
            and evidence["current_metadata"].get("title")
        ):
            continue
        selected.append({
            **evidence,
            "confidence": None,
            "decision": "review",
            "diagnosis": "packaging",
            "fields_to_modify": [],
            "proposed_title": "",
            "proposed_description": "",
            "proposed_tags": [],
            "proposed_hashtags": [],
            "factual_evidence": "",
            "rationale": (
                "Deterministic evidence-based fallback: measured thumbnail CTR bottleneck "
                "with sufficient impressions. Held for owner review; no metadata is changed "
                "until an explicit proposal is generated and approved."
            ),
        })
        selected_ids.add(video_id)
    return selected

def _prepare_gemini_metadata_proposals(youtube, candidates: list[dict]) -> list[dict]:
    """Validate Gemini's proposal against the exact source metadata included in its prompt."""
    if not candidates:
        return []

    video_ids = [str(c.get("video_id")) for c in candidates if c.get("video_id")]
    snippets_by_id = {}
    fetch_errors = {}
    for batch in _chunks(video_ids, 50):
        try:
            resp = youtube.videos().list(part="snippet", id=",".join(batch)).execute()
            for item in resp.get("items") or []:
                video_id = str(item.get("id") or "")
                if video_id:
                    snippets_by_id[video_id] = item.get("snippet") or {}
        except Exception as error:
            message = f"Could not fetch fresh YouTube metadata: {type(error).__name__}: {str(error)[:500]}"
            for video_id in batch:
                fetch_errors[video_id] = message
            log.warning("%s for batch %s", message, batch)

    rows = []
    for candidate in candidates:
        video_id = str(candidate.get("video_id") or "")
        source_metadata = candidate.get("current_metadata")

        def failed(message):
            return {
                "video_id": video_id,
                "status": "failed",
                "before": {},
                "proposed": {},
                "fields_to_modify": [],
                "errors": [message],
            }

        if not video_id:
            rows.append(failed("Candidate is missing a video_id."))
            continue

        if video_id in fetch_errors:
            rows.append(failed(fetch_errors[video_id]))
            continue

        live_snippet = snippets_by_id.get(video_id)
        if not isinstance(live_snippet, dict) or not live_snippet.get("title"):
            rows.append(failed("Fresh live YouTube metadata was not returned for this video; refusing to build a proposal from incomplete or stale context."))
            continue

        if not isinstance(source_metadata, dict):
            rows.append(failed("Gemini source metadata is missing; the proposal cannot be grounded to the prompt context."))
            continue

        required_source_keys = {"title", "description", "tags"}
        if not required_source_keys.issubset(source_metadata):
            rows.append(failed("Gemini source metadata is incomplete (title, description, and tags are required)."))
            continue

        source_tags = source_metadata.get("tags")
        if not isinstance(source_tags, list):
            rows.append(failed("Gemini source metadata tags are not a list; refusing to infer the original tags."))
            continue

        before_full = {
            "title": str(live_snippet.get("title") or ""),
            "description": str(live_snippet.get("description") or ""),
            "tags": [str(tag).strip() for tag in (live_snippet.get("tags") or []) if str(tag).strip()],
            "categoryId": str(live_snippet.get("categoryId") or source_metadata.get("category_id") or "22"),
        }
        expected_source = {
            "title": str(source_metadata.get("title") or ""),
            "description": str(source_metadata.get("description") or ""),
            "tags": [str(tag).strip() for tag in source_tags if str(tag).strip()],
        }
        actual_source = {
            "title": before_full["title"],
            "description": before_full["description"],
            "tags": before_full["tags"],
        }
        if actual_source != expected_source:
            rows.append(failed("Live YouTube metadata changed after Gemini received its context; discarding this stale proposal. Rerun the strategy worker to generate against the current metadata."))
            continue

        raw_fields = candidate.get("fields_to_modify")
        if not isinstance(raw_fields, list):
            rows.append(failed("Gemini must return fields_to_modify as an explicit list; no fields were inferred."))
            continue

        fields = []
        invalid_fields = []
        for raw_field in raw_fields:
            field_name = str(raw_field).strip().lower()
            if field_name not in {"title", "description", "tags"}:
                invalid_fields.append(field_name or repr(raw_field))
            elif field_name not in fields:
                fields.append(field_name)
        if invalid_fields:
            rows.append(failed("Gemini returned unsupported fields_to_modify value(s): " + ", ".join(invalid_fields)))
            continue

        proposed_full = {
            "title": before_full["title"],
            "description": before_full["description"],
            "tags": list(before_full["tags"]),
            "categoryId": before_full["categoryId"],
        }

        if "title" in fields:
            proposed_title = candidate.get("proposed_title")
            if not isinstance(proposed_title, str) or not proposed_title.strip():
                rows.append(failed("Gemini selected the title field but did not provide a non-empty proposed_title."))
                continue
            proposed_full["title"] = proposed_title.strip()

        if "description" in fields:
            proposed_description = candidate.get("proposed_description")
            if not isinstance(proposed_description, str) or not proposed_description.strip():
                rows.append(failed("Gemini selected the description field but did not provide a non-empty proposed_description."))
                continue
            desc = proposed_description.strip()
            hashtags = candidate.get("proposed_hashtags") or []
            if isinstance(hashtags, list):
                normalized_hashtags = [
                    str(tag).strip() for tag in hashtags if str(tag).strip()
                ]
                if normalized_hashtags and not any(tag.lower() in desc.lower() for tag in normalized_hashtags):
                    hashtag_text = " ".join(
                        tag if tag.startswith("#") else f"#{tag}"
                        for tag in normalized_hashtags
                    )
                    desc = f"{desc}\n\n{hashtag_text}".strip()
            proposed_full["description"] = desc

        if "tags" in fields:
            proposed_tags = candidate.get("proposed_tags")
            if not isinstance(proposed_tags, list):
                rows.append(failed("Gemini selected the tags field but did not provide proposed_tags as a list."))
                continue
            proposed_full["tags"] = [
                str(tag).strip() for tag in proposed_tags if str(tag).strip()
            ]

        rows.append({
            "video_id": video_id,
            "status": "ready",
            "before": before_full,
            "proposed": proposed_full,
            "fields_to_modify": fields,
            "errors": [],
        })
    return rows

def _inject_targeted_video_evidence(snapshot: dict, youtube, channel_id: str, video_id: str) -> dict:
    """Add one owner-channel video to Gemini's evidence without fabricating performance metrics."""
    video_id = str(video_id or "").strip()
    if not video_id:
        return snapshot
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError("target_video_id must be an 11-character YouTube video ID.")

    response = youtube.videos().list(
        part="snippet,contentDetails,statistics",
        id=video_id,
    ).execute()
    items = response.get("items") or []
    video = next((item for item in items if str(item.get("id") or "") == video_id), None)
    if not video:
        raise RuntimeError(f"Target video {video_id} was not returned by YouTube.")
    snippet = video.get("snippet") or {}
    if str(snippet.get("channelId") or "") != str(channel_id):
        raise RuntimeError("Target video does not belong to the configured owner channel.")
    title = str(snippet.get("title") or "").strip()
    if not title:
        raise RuntimeError("YouTube returned the target video without a title.")

    metadata = {
        "title": title,
        "description": str(snippet.get("description") or ""),
        "tags": [str(tag).strip() for tag in (snippet.get("tags") or []) if str(tag).strip()],
        "category_id": str(snippet.get("categoryId") or ""),
    }
    existing = next(
        (item for item in (snapshot.get("opportunities") or []) + (snapshot.get("unscored_short_duration_uploads") or [])
         if str(item.get("video_id") or "") == video_id),
        None,
    )
    if existing is None:
        existing = next(
            (item for item in (snapshot.get("video_rows") or [])
             if str(item.get("video_id") or "") == video_id),
            None,
        )
    evidence = dict(existing or {})
    evidence.update({
        "video_id": video_id,
        "title": title,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "current_metadata": metadata,
        "targeted_test": True,
        "targeted_test_note": "Owner-selected test target. Use metadata-quality evidence only; do not infer performance defects from missing metrics.",
    })
    opportunities = list(snapshot.get("opportunities") or [])
    opportunities = [item for item in opportunities if str(item.get("video_id") or "") != video_id]
    opportunities.append(evidence)
    snapshot["opportunities"] = opportunities
    snapshot["unscored_short_duration_uploads"] = [
        item for item in (snapshot.get("unscored_short_duration_uploads") or [])
        if str(item.get("video_id") or "") != video_id
    ]
    snapshot["targeted_video_id"] = video_id
    return snapshot



def _targeted_strategy_report(strategy_report: dict, video_id: str) -> dict:
    """Keep only the requested video's metadata candidate in a focused test.

    The model may rank ordinary channel opportunities ahead of the target. A
    targeted test must not let the normal per-run review limit silently discard
    the requested video and process unrelated candidates instead.
    """
    report = dict(strategy_report or {})
    report["metadata_candidates"] = [
        item for item in (strategy_report or {}).get("metadata_candidates") or []
        if str(item.get("video_id") or "") == str(video_id)
    ]
    return report


def _daily_auto_count(store, owner_key: str) -> int:
    # Match the configured owner timezone rather than UTC midnight.
    local_today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    start = datetime.combine(local_today, time.min, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc).isoformat()
    rows = store._request("GET", "channel_strategy_actions", params={
        "owner_key": f"eq.{owner_key}",
        "status": "in.(auto_published,auto_publishing,verification_unavailable,failed)",
        "executed_at": f"gte.{start}",
        "select": "id",
        "limit": "100",
    })
    return len(rows or [])


def _cadence_auto_count(store, owner_key: str, cadence: str) -> int:
    local_today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    if cadence == "monthly":
        period_start = date(local_today.year, local_today.month, 1)
    elif cadence == "weekly":
        period_start = local_today - timedelta(days=local_today.weekday())
    else:
        period_start = local_today
    start = datetime.combine(period_start, time.min, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc).isoformat()
    rows = store._request("GET", "channel_strategy_actions", params={
        "owner_key": f"eq.{owner_key}",
        "cadence": f"eq.{cadence}",
        "status": "in.(auto_published,auto_publishing,verification_unavailable,failed)",
        "executed_at": f"gte.{start}",
        "select": "id",
        "limit": "100",
    })
    return len(rows or [])


def _update_action(store, action_id: str, owner_key: str, values: dict):
    store.update_strategy_action(action_id, owner_key, values)


def _recover_interrupted_actions(store, owner_key: str, *, stale_minutes: int = 20) -> int:
    """Never retry a possibly-sent write after a worker crash; mark it for manual verification."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=stale_minutes)).isoformat()
    rows = store._request("GET", "channel_strategy_actions", params={
        "owner_key": f"eq.{owner_key}",
        "status": "eq.auto_publishing",
        "executed_at": f"lt.{cutoff}",
        "select": "id,video_title,video_id",
        "limit": "100",
    })
    recovered = 0
    for item in rows or []:
        action_id = item.get("id")
        if not action_id:
            continue
        _update_action(store, action_id, owner_key, {
            "status": "verification_unavailable",
            "error": "The scheduled worker was interrupted during a metadata write. The request was not retried because YouTube may already have accepted it. Reload the live video metadata and verify manually before taking another action.",
            "updated_at": _utc_now(),
        })
        recovered += 1
    return recovered


def _process_candidate(
    store,
    youtube,
    owner_key: str,
    run_id: str,
    candidate: dict,
    row: dict,
    settings: dict,
    *,
    cadence: str = "daily",
    daily_count: int = 0,
    cadence_count: int = 0,
    model_name: str = "",
    allow_cross_provider_fallback: bool = True,
) -> tuple[str, int, int]:
    video_id = str(row.get("video_id") or candidate.get("video_id") or "")
    before_full = row.get("before") or {}
    proposed_full = row.get("proposed") or {}
    if row.get("status") != "ready" or not before_full or not proposed_full:
        error = "; ".join(str(item) for item in (row.get("errors") or [])) or row.get("result_message") or "No valid metadata proposal was returned."
        store.create_strategy_action(owner_key, {
            "run_id": run_id,
            "video_id": video_id,
            "video_title": candidate.get("title") or row.get("current_title") or "Untitled video",
            "priority": int(candidate.get("opportunity_score") or 0),
            "action_type": "metadata_optimization",
            "classification": "major",
            "status": "failed",
            "cadence": cadence,
            "confidence": candidate.get("confidence"),
            "diagnosis": candidate.get("diagnosis"),
            "reason": "The metadata proposal could not be validated.",
            "evidence": {"reasons": candidate.get("reasons") or []},
            "before_metadata": before_full if before_full else {},
            "proposed_metadata": {},
            "error": str(error)[:1500],
            "model_name": model_name,
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
        })
        return "failed", daily_count, cadence_count

    before = _safe_metadata(before_full)
    proposed = _safe_metadata(proposed_full)

    # Check cooldown ledger
    try:
        cooldown = _record_live_metadata_snapshot(
            store, owner_key, video_id, before_full, source="worker"
        )
        cooldown_allowed = _snapshot_allows_publish(cooldown)
        cooldown_reason = "" if cooldown_allowed else "The seven-day metadata baseline/cooldown is not satisfied."
    except Exception as error:
        cooldown = {}
        cooldown_allowed = False
        cooldown_reason = f"Could not check cooldown ledger: {error}"

    candidate_decision = {
        "confidence": candidate.get("confidence"),
        "decision": candidate.get("decision"),
        "rationale": candidate.get("rationale") or candidate.get("reason") or "",
        "cadence": cadence,
        "diagnosis": candidate.get("diagnosis", "packaging"),
        "fields_to_modify": candidate.get("fields_to_modify", []),
        "factual_evidence": candidate.get("factual_evidence", ""),
    }

    # Independent second-pass gatekeeper. It may promote a high-confidence
    # strategist review to auto_publish only when deterministic checks and a
    # separate Gemini critic both pass. Any uncertainty stays in the review queue.
    gatekeeper_result = {
        "decision": "SKIPPED",
        "confidence": 0.0,
        "reason": "Not eligible for independent autonomous review.",
    }
    try:
        min_confidence = float(settings.get("min_confidence_auto_publish", 0.60))
        strategist_confidence = float(candidate.get("confidence"))
    except (TypeError, ValueError):
        min_confidence = 0.60
        strategist_confidence = 0.0

    mode = str(
        settings.get("automation_mode")
        or ("autonomous" if settings.get("autonomous_mode_enabled") else "shadow")
    ).strip().lower()
    if (
        mode == "autonomous"
        and settings.get("emergency_pause") is not True
        and str(candidate.get("diagnosis") or "").lower() == "packaging"
        and str(candidate.get("decision") or "").lower() in {"review", "auto_publish"}
        and strategist_confidence >= min_confidence
    ):
        gatekeeper_result = evaluate_metadata_gatekeeper(
            candidate,
            before,
            proposed,
            min_confidence=min_confidence,
            groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
            # Do not let the same provider review its own generated proposal.
            allow_groq_fallback=(
                allow_cross_provider_fallback
                and not str(model_name or "").lower().startswith("groq:")
            ),
            strategist_provider=str(model_name or "").split(":", 1)[0].lower() or "gemini",
            allow_cross_provider_fallback=allow_cross_provider_fallback,
        )
        if gatekeeper_result.get("decision") == "PASS":
            candidate_decision["decision"] = "auto_publish"
            candidate_decision["rationale"] = (
                f"{candidate_decision['rationale']} | Independent gatekeeper PASS "
                f"({float(gatekeeper_result.get('confidence') or 0):.2f}): "
                f"{gatekeeper_result.get('reason') or 'All checks passed.'}"
            )
        else:
            candidate_decision["decision"] = "review"
            candidate_decision["rationale"] = (
                f"{candidate_decision['rationale']} | Independent gatekeeper "
                f"{gatekeeper_result.get('decision') or 'HOLD'}: "
                f"{gatekeeper_result.get('reason') or 'Owner review required.'}"
            )
    elif str(candidate.get("diagnosis") or "").lower() == "metadata_quality":
        gatekeeper_result = {
            "decision": "HOLD",
            "confidence": 0.0,
            "reason": "Metadata-quality audits are permanently review-only.",
        }
        candidate_decision["decision"] = "review"
        candidate_decision["rationale"] = (
            f"{candidate_decision['rationale']} | {gatekeeper_result['reason']}"
        )

    candidate["gatekeeper"] = gatekeeper_result

    policy_decision, policy_reason, changed_fields = evaluate_autonomous_policy(
        settings,
        candidate_decision,
        before,
        proposed,
        cooldown_allows_publish=cooldown_allowed,
        cooldown_reason=cooldown_reason,
        daily_count=daily_count,
        cadence_count=cadence_count,
    )

    if policy_decision == "no_change":
        store.create_strategy_action(owner_key, {
            "run_id": run_id,
            "video_id": video_id,
            "video_title": before.get("title") or candidate.get("title") or "Untitled video",
            "priority": int(candidate.get("opportunity_score") or 0),
            "action_type": "metadata_optimization",
            "classification": "none",
            "status": "no_change",
            "cadence": cadence,
            "confidence": candidate.get("confidence"),
            "diagnosis": candidate.get("diagnosis"),
            "reason": policy_reason,
            "evidence": {"reasons": candidate.get("reasons") or []},
            "before_metadata": before_full,
            "proposed_metadata": proposed_full,
            "model_name": model_name,
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
        })
        return "no_change", daily_count, cadence_count

    if policy_decision == "rejected":
        store.create_strategy_action(owner_key, {
            "run_id": run_id,
            "video_id": video_id,
            "video_title": before.get("title") or candidate.get("title") or "Untitled video",
            "priority": int(candidate.get("opportunity_score") or 0),
            "action_type": "metadata_optimization",
            "classification": "major",
            "status": "failed",
            "cadence": cadence,
            "confidence": candidate.get("confidence"),
            "diagnosis": candidate.get("diagnosis"),
            "reason": policy_reason,
            "evidence": {"reasons": candidate.get("reasons") or [],
                "creator_content_type": candidate.get("trusted_creator_content_type") or "UNSPECIFIED", "changed_fields": changed_fields},
            "before_metadata": before_full,
            "proposed_metadata": proposed_full,
            "error": policy_reason[:1500],
            "model_name": model_name,
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
        })
        return "failed", daily_count, cadence_count

    digest = connector.metadata_proposal_digest(video_id, before_full, proposed_full)
    classification = "minor" if len(changed_fields) == 1 and changed_fields[0] == "tags" else "major"

    if policy_decision == "shadow_publish":
        store.create_strategy_action(owner_key, {
            "run_id": run_id,
            "video_id": video_id,
            "video_title": before.get("title") or candidate.get("title") or "Untitled video",
            "priority": int(candidate.get("opportunity_score") or 0),
            "action_type": "metadata_optimization",
            "classification": classification,
            "status": "shadow_published",
            "cadence": cadence,
            "confidence": candidate.get("confidence"),
            "diagnosis": candidate.get("diagnosis"),
            "reason": policy_reason,
            "evidence": {
                "reasons": candidate.get("reasons") or [],
                "creator_content_type": candidate.get("trusted_creator_content_type") or "UNSPECIFIED",
                "views": candidate.get("views"),
                "impressions": candidate.get("impressions"),
                "ctr_percent": candidate.get("ctr_percent"),
                "average_view_percentage": candidate.get("average_view_percentage"),
                "subscribers_gained": candidate.get("subscribers_gained"),
                "subscribers_per_1000_views": candidate.get("subscribers_per_1000_views"),
                "changed_fields": changed_fields,
                "shadow": True,
                "cooldown_blocked": not cooldown_allowed,
                "cooldown_reason": cooldown_reason if not cooldown_allowed else "",
                "factual_evidence": candidate.get("factual_evidence") or "",
                "rationale": candidate.get("rationale") or "",
                "confidence": candidate.get("confidence"),
            },
            "before_metadata": before_full,
            "proposed_metadata": proposed_full,
            "approval_digest": digest,
            "model_name": model_name,
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
        })
        return "shadow_published", daily_count, cadence_count

    if policy_decision == "pending_review":
        store.create_strategy_action(owner_key, {
            "run_id": run_id,
            "video_id": video_id,
            "video_title": before.get("title") or candidate.get("title") or "Untitled video",
            "priority": int(candidate.get("opportunity_score") or 0),
            "action_type": "metadata_optimization",
            "classification": classification,
            "status": "pending_review",
            "cadence": cadence,
            "confidence": candidate.get("confidence"),
            "diagnosis": candidate.get("diagnosis"),
            "reason": policy_reason,
            "evidence": {
                "reasons": candidate.get("reasons") or [],
                "creator_content_type": candidate.get("trusted_creator_content_type") or "UNSPECIFIED",
                "views": candidate.get("views"),
                "impressions": candidate.get("impressions"),
                "ctr_percent": candidate.get("ctr_percent"),
                "average_view_percentage": candidate.get("average_view_percentage"),
                "subscribers_gained": candidate.get("subscribers_gained"),
                "subscribers_per_1000_views": candidate.get("subscribers_per_1000_views"),
                "changed_fields": changed_fields,
                "cooldown_blocked": not cooldown_allowed,
                "cooldown_reason": cooldown_reason if not cooldown_allowed else "",
                "factual_evidence": candidate.get("factual_evidence") or "",
                "rationale": candidate.get("rationale") or "",
            },
            "before_metadata": before_full,
            "proposed_metadata": proposed_full,
            "approval_digest": digest,
            "model_name": model_name,
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
        })
        return "pending_review", daily_count, cadence_count

    # Autonomous write path
    action = store.create_strategy_action(owner_key, {
        "run_id": run_id,
        "video_id": video_id,
        "video_title": before.get("title") or candidate.get("title") or "Untitled video",
        "priority": int(candidate.get("opportunity_score") or 0),
        "action_type": "metadata_optimization",
        "classification": classification,
        "status": "auto_publishing",
        "cadence": cadence,
        "confidence": candidate.get("confidence"),
        "diagnosis": candidate.get("diagnosis"),
        "reason": policy_reason,
        "evidence": {
            "reasons": candidate.get("reasons") or [],
                "creator_content_type": candidate.get("trusted_creator_content_type") or "UNSPECIFIED",
            "views": candidate.get("views"),
            "impressions": candidate.get("impressions"),
            "ctr_percent": candidate.get("ctr_percent"),
            "average_view_percentage": candidate.get("average_view_percentage"),
            "subscribers_gained": candidate.get("subscribers_gained"),
            "subscribers_per_1000_views": candidate.get("subscribers_per_1000_views"),
            "changed_fields": changed_fields,
        },
        "before_metadata": before_full,
        "proposed_metadata": proposed_full,
        "approval_digest": digest,
        "model_name": model_name,
        "executed_at": _utc_now(),
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
    })
    action_id = action.get("id")

    def audit_callback(entry):
        _update_action(store, action_id, owner_key, {
            "audit_log": entry,
            "updated_at": _utc_now(),
        })

    try:
        applied = connector.apply_approved_dashboard_proposal(
            youtube, video_id, before_full, proposed_full, digest,
            audit_callback=audit_callback,
        )
        if not isinstance(applied, dict) or applied.get("result") != "success":
            raise RuntimeError("YouTube did not confirm a successful metadata update.")
        after = None
        after_snapshot_warning = None
        try:
            after_full = connector.fetch_video_snippet(youtube, video_id)
            after = _safe_metadata(after_full)
        except Exception as snapshot_error:
            after_snapshot_warning = f"{type(snapshot_error).__name__}: {str(snapshot_error)[:800]}"
        _update_action(store, action_id, owner_key, {
            "status": "auto_published",
            "after_metadata": after,
            "result": {
                "result": applied.get("result"),
                "url": applied.get("url"),
                "post_write_snapshot_warning": after_snapshot_warning,
            },
            "error": None,
            "updated_at": _utc_now(),
        })
        return "auto_published", daily_count + 1, cadence_count + 1
    except connector.MetadataVerificationUnavailableError as error:
        _update_action(store, action_id, owner_key, {
            "status": "verification_unavailable",
            "error": f"{type(error).__name__}: {str(error)[:1500]}",
            "updated_at": _utc_now(),
        })
        return "verification_unavailable", daily_count, cadence_count
    except Exception as error:
        _update_action(store, action_id, owner_key, {
            "status": "failed",
            "error": f"{type(error).__name__}: {str(error)[:1500]}",
            "updated_at": _utc_now(),
        })
        return "failed", daily_count, cadence_count


def run_strategy_agent(store, cipher, *, trigger_source: str = "schedule", cadence: str = "daily", target_video_id: str = "") -> dict:
    """Execute one end-to-end cadence-aware analytics, strategy, proposal, and guarded-publish cycle."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY is required for the Gemini-first autonomous channel strategist. Configure it as a GitHub Actions repository secret.")

    cadence = str(cadence or os.getenv("STRATEGY_CADENCE", "daily")).strip().lower()
    if cadence not in {"daily", "weekly", "monthly"}:
        cadence = "daily"

    owner_key, _ = resolve_channel_owner(store, cipher, OWNER_CHANNEL_ID)
    # The worker client starts unscoped. Bind the owner only after the OAuth grant
    # has been verified against the configured channel; learning/history helpers
    # enforce this owner scope before querying private strategy records.
    store.owner_key = owner_key
    credentials = _get_owner_credentials(store, owner_key, cipher)
    youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
    analytics = build("youtubeAnalytics", "v2", credentials=credentials, cache_discovery=False)
    reporting = build("youtubereporting", "v1", credentials=credentials, cache_discovery=False)

    settings = store.get_strategy_settings(owner_key)

    # Concurrency and idempotency protection
    local_now = datetime.now(ZoneInfo("Asia/Kolkata"))
    if cadence == "monthly":
        period_key = local_now.strftime("%Y-%m")
    elif cadence == "weekly":
        period_key = local_now.strftime("%Y-W%W")
    else:
        period_key = local_now.strftime("%Y-%m-%d")

    base_dedup_key = f"{OWNER_CHANNEL_ID}_{cadence}_{period_key}"

    # Check for active running jobs in last 25 minutes
    stale_cutoff = (datetime.now(timezone.utc) - timedelta(minutes=25)).isoformat()
    active_runs = store._request("GET", "channel_strategy_runs", params={
        "owner_key": f"eq.{owner_key}",
        "status": "eq.running",
        "started_at": f"gte.{stale_cutoff}",
        "select": "id,cadence,started_at",
        "limit": "1",
    })
    if active_runs and trigger_source in {"schedule", "supabase_watchdog"}:
        log.warning("Another strategy run is currently active (%s). Concurrency guard holding execution.", active_runs[0].get("id"))
        return {"status": "concurrency_held", "message": "Another strategy run is currently active."}

    existing_period_runs = store._request("GET", "channel_strategy_runs", params={
        "owner_key": f"eq.{owner_key}",
        "dedup_key": f"like.{base_dedup_key}*",
        "select": "id,status,started_at,dedup_key",
        "order": "started_at.desc",
        "limit": "5",
    })

    completed_runs = [r for r in (existing_period_runs or []) if r.get("status") == "completed"]
    if _watchdog_already_claimed(existing_period_runs, trigger_source):
        latest = existing_period_runs[0]
        log.info(
            "Supabase watchdog found an existing %s run for %s (%s). Skipping duplicate dispatch.",
            latest.get("status"), cadence, period_key,
        )
        return {"status": "already_started", "message": f"A {cadence} run for {period_key} is already recorded."}
    if completed_runs and trigger_source == "schedule":
        log.info("Strategy run for %s (%s) already completed. Skipping scheduled run.", cadence, period_key)
        return {"status": "already_completed", "message": f"Strategy run for {cadence} {period_key} has already completed."}

    # The watchdog shares the scheduled dedup key, so a race between both triggers
    # is stopped by the existing unique (owner_key, dedup_key) index in Postgres.
    if trigger_source in ("workflow_dispatch", "manual"):
        dedup_key = f"{base_dedup_key}_manual_{datetime.now(timezone.utc).strftime('%H%M%S')}"
    elif trigger_source == "supabase_watchdog":
        dedup_key = base_dedup_key
    elif existing_period_runs and any(r.get("status") in ("failed", "partial") for r in existing_period_runs):
        dedup_key = f"{base_dedup_key}_retry_{datetime.now(timezone.utc).strftime('%H%M%S')}"
    else:
        dedup_key = base_dedup_key

    run = store.create_strategy_run(owner_key, {
        "channel_id": OWNER_CHANNEL_ID,
        "trigger_source": trigger_source,
        "cadence": cadence,
        "dedup_key": dedup_key,
        "status": "running",
        "started_at": _utc_now(),
    })
    run_id = run["id"]
    counters = {
        "proposals": 0, "auto_published": 0, "shadow_published": 0,
        "pending_review": 0, "failed": 0, "no_change": 0, "verification_unavailable": 0,
    }
    try:
        counters["verification_unavailable"] += _recover_interrupted_actions(store, owner_key)

        # Custom evaluation deltas and learned outcomes remain disabled until
        # the additional YouTube derived-metrics use case is approved.
        derived_metrics_allowed = is_derived_metrics_allowed()
        if derived_metrics_allowed:
            try:
                record_channel_evaluations(store, analytics, reporting, credentials, owner_key)
            except Exception as eval_error:
                log.warning("Non-fatal learning loop evaluation check error: %s", eval_error)
            learning_feedback = format_learning_feedback_for_prompt(store, owner_key)
        else:
            log.info("Derived metrics approval disabled; skipping evaluation API calls and learning feedback.")
            learning_feedback = ""

        catalogue_limit_raw = os.getenv("STRATEGY_CATALOGUE_LIMIT", "all").strip()
        catalogue_limit = None if catalogue_limit_raw.lower() in {"none", "0", "all", "unlimited", ""} else int(catalogue_limit_raw)

        snapshot = collect_channel_snapshot(
            youtube, analytics, reporting, credentials, OWNER_CHANNEL_ID,
            catalogue_limit=catalogue_limit,
            cadence=cadence,
            derived_metrics_allowed=derived_metrics_allowed,
        )
        # Collect historical daily performance and scheduled-upload inventory as
        # a separate, non-blocking intelligence layer. The existing strategy scan
        # remains authoritative if this optional source is unavailable.
        try:
            scheduled_inventory = snapshot.get("scheduled_uploads") or []
            channel_timezone = os.getenv("STRATEGY_CHANNEL_TIMEZONE", "Asia/Kolkata")
            intelligence = collect_channel_intelligence(
                reporting=reporting,
                credentials=credentials,
                store=store,
                owner_key=owner_key,
                video_rows=snapshot.get("metadata_catalogue") or [],
                all_video_ids=(snapshot.get("catalogue_video_ids") or []),
                scheduled_uploads=scheduled_inventory,
                today=datetime.now(ZoneInfo("America/Los_Angeles")).date(),
                history_days=max(28, min(int(os.getenv("STRATEGY_INTELLIGENCE_HISTORY_DAYS", "60")), 60)),
                timezone_name=channel_timezone,
                derived_metrics_allowed=derived_metrics_allowed,
            )
            schedule_recommendations = (
                recommend_schedule_changes(
                    scheduled_inventory,
                    intelligence.get("patterns") or {},
                    now=datetime.now(timezone.utc),
                    timezone_name=channel_timezone,
                )
                if derived_metrics_allowed else []
            )
            staging_counts = _stage_schedule_recommendations(
                store, youtube, owner_key, schedule_recommendations
            )
            intelligence["schedule_recommendation_count"] = len(schedule_recommendations)
            intelligence["schedule_recommendations_staged"] = staging_counts
            intelligence.pop("enriched_video_rows", None)
            intelligence.pop("scheduled_uploads", None)
            snapshot["channel_intelligence"] = intelligence
            # Preserve the existing snapshot's authoritative video rows. The new
            # intelligence collector does not replace any legacy evidence.
            log.info(
                "Channel intelligence: %s daily rows, %s scheduled uploads, derived metrics=%s, daily status=%s",
                intelligence.get("daily_rows_collected", 0),
                intelligence.get("scheduled_upload_count", 0),
                intelligence.get("derived_metrics_status", "unknown"),
                intelligence.get("daily_activity_status", "unknown"),
            )
        except Exception as intelligence_error:
            snapshot["channel_intelligence"] = {
                "daily_activity_status": "unavailable",
                "error": f"{type(intelligence_error).__name__}: {str(intelligence_error)[:500]}",
                "scheduled_upload_count": len(snapshot.get("scheduled_uploads") or []),
                "patterns": {},
            }
            log.warning("Channel intelligence collection failed safely: %s", intelligence_error)
        # These raw lists are not needed after the intelligence evidence is built.
        snapshot.pop("metadata_catalogue", None)
        snapshot.pop("catalogue_video_ids", None)

        target_video_id = str(target_video_id or os.getenv("STRATEGY_TARGET_VIDEO_ID", "")).strip()
        if target_video_id:
            snapshot = _inject_targeted_video_evidence(
                snapshot, youtube, OWNER_CHANNEL_ID, target_video_id
            )
        # Optional RAG contributes source-attributed metadata context only.
        # The feature is default-off; retrieval errors never block the ordinary strategy.
        rag_result = retrieve_strategy_metadata_context(snapshot, owner_key=owner_key)
        if rag_result.get("context"):
            snapshot["rag_metadata_context"] = rag_result["context"]
        log.info(
            "Strategy metadata RAG enabled=%s status=%s source_videos=%s error_type=%s",
            rag_result.get("enabled", False),
            rag_result.get("status", "unknown"),
            rag_result.get("source_count", 0),
            rag_result.get("error_type"),
        )
        groq_api_key = os.getenv("GROQ_API_KEY", "").strip()
        openrouter_api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        openrouter_enabled = (
            os.getenv("OPENROUTER_ENABLED", "false").strip().lower()
            in {"1", "true", "yes", "on", "enabled"}
        )
        openrouter_private_data_approved = (
            os.getenv("OPENROUTER_ALLOW_PRIVATE_DATA", "false").strip().lower()
            in {"1", "true", "yes", "on", "enabled"}
        )
        ai_policy = {
            "provider": os.getenv("AI_PROVIDER", "gemini"),
            "allow_model_fallbacks": os.getenv("AI_ALLOW_MODEL_FALLBACKS", "true"),
            "allow_cross_provider_fallback": os.getenv("AI_ALLOW_CROSS_PROVIDER_FALLBACK", "true"),
        }
        route_profile = resolve_ai_profile(
            {
                "ai": ai_policy,
                "gemini": {"api_key": gemini_key},
                "groq": {"api_key": groq_api_key},
                "openrouter": {
                    "api_key": openrouter_api_key,
                    "enabled": openrouter_enabled,
                    "allow_private_data": openrouter_private_data_approved,
                },
                "GEMINI_MODEL": os.getenv("GEMINI_MODEL", DEFAULT_STRATEGY_MODEL),
                "GEMINI_FALLBACK_MODELS": os.getenv(
                    "GEMINI_FALLBACK_MODELS", ",".join(DEFAULT_STRATEGY_FALLBACKS)
                ),
            },
            task="channel_strategy",
        )
        model = route_profile["gemini_model"]
        fallback_models = route_profile["gemini_fallbacks"] or list(DEFAULT_STRATEGY_FALLBACKS)
        allow_cross_provider_fallback = route_profile["allow_cross_provider_fallback"]
        groq_model = os.getenv("GROQ_STRATEGY_MODEL", DEFAULT_GROQ_STRATEGY_MODEL).strip()
        groq_fallback_models = [
            item.strip()
            for item in os.getenv(
                "GROQ_STRATEGY_FALLBACK_MODELS", ",".join(DEFAULT_GROQ_STRATEGY_FALLBACKS)
            ).split(",")
            if item.strip()
        ]
        strategy_report = {}
        model_used = "deterministic"
        analysis_error = None
        progress_state = {
            "last_write": 0.0, "last_phase": None, "last_chars": 0,
            "last_provider": None, "last_model": None, "started_at": None,
        }

        def persist_gemini_progress(event: dict):
            # Stream chunks are frequent; persist at a bounded cadence while always
            # writing phase/provider/model changes and terminal states for the live UI.
            try:
                phase = str(event.get("phase") or "working")
                provider = str(event.get("provider") or "gemini").strip().lower()
                model_name = str(event.get("model") or model)
                now = time_module.monotonic()
                chars = int(event.get("chars_received") or 0)
                phase_changed = (
                    phase != progress_state["last_phase"]
                    or provider != progress_state["last_provider"]
                    or model_name != progress_state["last_model"]
                )
                terminal = phase in {"stream_complete", "validated", "failed"}
                if (
                    not phase_changed and not terminal
                    and now - progress_state["last_write"] < 1.25
                    and chars - progress_state["last_chars"] < 500
                ):
                    return
                if phase == "connecting" and not progress_state["started_at"]:
                    progress_state["started_at"] = _utc_now()
                if provider not in {"gemini", "groq", "openrouter"}:
                    provider = "gemini"
                safe_progress = {
                    "started_at": progress_state["started_at"],
                    "provider": provider,
                    **{
                        key: event.get(key)
                        for key in (
                            "phase", "model", "attempt", "max_attempts", "preview", "chars_received",
                            "first_chunk_seconds", "elapsed_seconds", "finish_reason", "usage", "error",
                        )
                        if key in event
                    },
                }
                store.update_strategy_run(run_id, owner_key, {
                    "gemini_progress": safe_progress,
                    "model_name": f"{provider}:{event.get('model') or model}",
                    "updated_at": _utc_now(),
                })
                progress_state.update({
                    "last_write": now,
                    "last_phase": phase,
                    "last_chars": chars,
                    "last_provider": provider,
                    "last_model": model_name,
                })
            except Exception as progress_error:
                # Observability must never break strategy generation or publishing gates.
                log.warning("Could not persist AI strategy stream progress: %s", type(progress_error).__name__)

        prompt_snapshot = (
            snapshot
            if derived_metrics_allowed
            else raw_metrics_only_strategy_snapshot(snapshot)
        )
        try:
            strategy_report, model_used = generate_strategy_report(
                prompt_snapshot, gemini_key,
                model=model,
                fallback_models=fallback_models,
                cadence=cadence,
                learning_feedback=learning_feedback,
                min_confidence_auto_publish=float(settings.get("min_confidence_auto_publish", 0.60)),
                timeout_seconds=int(os.getenv("STRATEGY_LLM_TIMEOUT_SECONDS", "60")),
                progress_callback=persist_gemini_progress,
                groq_api_key=groq_api_key,
                groq_model=groq_model,
                groq_fallback_models=groq_fallback_models,
                openrouter_api_key=openrouter_api_key,
                openrouter_enabled=openrouter_enabled,
                openrouter_private_data_approved=openrouter_private_data_approved,
                model_order=route_profile.get("model_order") or [],
            )
        except Exception as error:
            analysis_error = f"{type(error).__name__}: {str(error)[:1200]}"
            strategy_report = {
                "executive_summary": "The configured capability-ranked free AI models were unavailable. Deterministic channel evidence and opportunities were saved; no model-generated content strategy was assumed.",
                "patterns": [],
                "growth_actions": [],
                "content_ideas": [],
                "metadata_candidates": [],
            }

        if not derived_metrics_allowed:
            # Keep the policy boundary: raw API values may inform descriptive context,
            # but custom scores, peer comparisons, and empirical learning stay disabled.
            strategy_report["patterns"] = []
            strategy_report["growth_actions"] = []
            strategy_report["executive_summary"] = (
                "Custom performance scores, peer comparisons, and empirical metric learning remain "
                "disabled pending YouTube approval. This run included raw YouTube Analytics/Reporting "
                "values and current video metadata; no custom ratios or scores were calculated."
            )
            strategy_report["audience_discovery_interpretation"] = ""
            strategy_report["audience_discovery_evidence_status"] = "not_claimed"

        # Retrieved metadata is prompt-only and must not enter persisted snapshots.
        snapshot.pop("rag_metadata_context", None)

        candidate_report = (
            _targeted_strategy_report(strategy_report, target_video_id)
            if target_video_id else strategy_report
        )
        candidate_limit = (
            1 if target_video_id else
            max(0, min(int(settings.get("max_metadata_reviews_per_run", 3)), 10))
        )
        candidates = _metadata_candidates(
            prompt_snapshot, candidate_report, limit=candidate_limit,
        )
        if not derived_metrics_allowed:
            # No proposal may bypass the owner's review queue while custom-metrics approval is off.
            for item in candidate_report.get("metadata_candidates") or []:
                if isinstance(item, dict):
                    item["decision"] = "review"
            for proposal in candidates:
                if isinstance(proposal, dict):
                    proposal["decision"] = "review"
                    proposal["auto_publish"] = False
        if target_video_id:
            # Defense in depth: a focused run may never process another channel video.
            candidates = [
                candidate for candidate in candidates
                if str(candidate.get("video_id") or "") == target_video_id
            ]
            if not candidates:
                counters["failed"] += 1
                log.error(
                    "Targeted test did not produce a valid review candidate for %s; "
                    "no unrelated channel candidates will be processed.",
                    target_video_id,
                )

        if candidates:
            daily_count = _daily_auto_count(store, owner_key)
            cadence_count = _cadence_auto_count(store, owner_key, cadence)
            try:
                rows = _prepare_gemini_metadata_proposals(youtube, candidates)
            except Exception as proposal_error:
                rows = [
                    {
                        "video_id": candidate["video_id"],
                        "status": "failed",
                        "errors": [f"{type(proposal_error).__name__}: {str(proposal_error)[:1000]}"],
                    }
                    for candidate in candidates
                ]
            # Persist the format only from the deterministic Analytics snapshot.
            # Model-returned labels are not trusted for cross-format learning.
            trusted_content_types = {
                str(video.get("video_id") or ""): str(
                    video.get("creator_content_type") or "UNSPECIFIED"
                ).strip().upper()
                for video in (snapshot.get("video_rows") or [])
                if isinstance(video, dict) and video.get("video_id")
            }
            for index, candidate in enumerate(candidates):
                candidate = dict(candidate)
                candidate["trusted_creator_content_type"] = trusted_content_types.get(
                    str(candidate.get("video_id") or ""), "UNSPECIFIED"
                )
                row = rows[index] if index < len(rows) else {
                    "video_id": candidate["video_id"],
                    "status": "failed",
                    "errors": ["No generated proposal row was returned."],
                }
                metadata_model = (
                    model_used if str(model_used).startswith(("gemini:", "groq:", "openrouter:"))
                    else f"gemini:{model_used}" if model_used else "gemini"
                )
                candidate_settings = settings
                if target_video_id and str(candidate.get("video_id") or "") == target_video_id:
                    # A focused test is always approval-gated, even if persistent settings
                    # are later changed to autonomous. This override is run-local only.
                    candidate_settings = {**settings, "emergency_pause": True}
                result, daily_count, cadence_count = _process_candidate(
                    store, youtube, owner_key, run_id, candidate, row, candidate_settings,
                    cadence=cadence,
                    daily_count=daily_count,
                    cadence_count=cadence_count,
                    model_name=metadata_model,
                    allow_cross_provider_fallback=allow_cross_provider_fallback,
                )
                if result in counters:
                    counters[result] += 1
                if result in {"pending_review", "shadow_published", "auto_published"}:
                    counters["proposals"] += 1

        status = "partial" if analysis_error or counters["failed"] or counters["verification_unavailable"] else "completed"
        stored_snapshot = _compact_snapshot(snapshot)
        store.update_strategy_run(run_id, owner_key, {
            "status": status,
            "cadence": cadence,
            "metrics_period": snapshot.get("metrics_period") or {},
            "metrics_snapshot": stored_snapshot,
            "strategy_report": strategy_report,
            "model_name": (
                "deterministic" if model_used == "deterministic"
                else model_used if str(model_used).startswith(("gemini:", "groq:", "openrouter:"))
                else f"gemini:{model_used}"
            ),
            "error": analysis_error,
            "result": counters,
            "finished_at": _utc_now(),
            "updated_at": _utc_now(),
        })
        log.info("Channel strategy %s run %s completed: %s", cadence, run_id, counters)
        return {"run_id": run_id, "cadence": cadence, "status": status, **counters}
    except Exception as error:
        store.update_strategy_run(run_id, owner_key, {
            "status": "failed",
            "cadence": cadence,
            "error": f"{type(error).__name__}: {str(error)[:1800]}",
            "finished_at": _utc_now(),
            "updated_at": _utc_now(),
        })
        log.exception("Channel strategy %s run %s failed", cadence, run_id)
        raise


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Autonomous YouTube Metadata Optimization Engine")
    parser.add_argument(
        "--cadence",
        choices=["daily", "weekly", "monthly"],
        default=os.getenv("STRATEGY_CADENCE", "daily"),
        help="Monitoring and optimization cadence (default: daily)",
    )
    parser.add_argument(
        "--trigger-source",
        default=os.getenv("STRATEGY_TRIGGER_SOURCE", "schedule"),
        help="Trigger source provenance (schedule, manual, workflow_dispatch)",
    )
    parser.add_argument(
        "--video-id",
        default=os.getenv("STRATEGY_TARGET_VIDEO_ID", ""),
        help="Optional owner-channel video ID for a focused, review-only strategy test.",
    )
    args = parser.parse_args()

    store = SupabasePersistentStore.worker_client(
        os.environ["SUPABASE_URL"],
        os.environ["SUPABASE_SERVICE_ROLE_KEY"],
    )
    cipher = _cipher(os.environ["YOUTUBE_STRATEGIST_STATE_SECRET"])
    result = run_strategy_agent(store, cipher, trigger_source=args.trigger_source, cadence=args.cadence, target_video_id=args.video_id)
    print(json.dumps(result, ensure_ascii=False))
    # A completed no-op/deduplicated run is healthy; partial or failed analysis
    # must fail the workflow so a green Actions badge reflects a real completion.
    if result.get("status") in {"partial", "failed"}:
        return 1
    if result.get("status") not in {"completed", "already_completed", "already_started"}:
        log.error("Unexpected Channel Strategist terminal status: %r", result.get("status"))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
