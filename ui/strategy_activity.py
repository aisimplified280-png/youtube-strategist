"""In-app review and audit panel for the autonomous channel strategist."""

from __future__ import annotations

import hashlib
import hmac
import time
from datetime import datetime, timezone
import streamlit as st

import youtube_analytics_connector as connector
from core.strategy_learning import rollback_strategy_action
from core.growth_experiment_measurement import summarize_growth_experiments
from core.derived_metrics_policy import derived_metrics_allowed as is_derived_metrics_allowed, derived_metrics_disabled_message
from core.metadata.resource import apply_approved_resource_proposal, normalize_video_resource, validate_schedule_recommendation
from core.metadata_diff import build_metadata_diff
from core.channel_strategy_qa import answer_channel_question


def _pretty_status(value: str) -> str:
    return str(value or "unknown").replace("_", " ").title()


def _automation_policy_summary(settings: dict) -> dict:
    """Describe the active publishing policy without implying that autonomy bypasses gates."""
    source = settings or {}
    mode = str(source.get("automation_mode") or "shadow").strip().lower()
    if mode not in {"paused", "shadow", "autonomous"}:
        mode = "shadow"
    try:
        threshold = float(source.get("min_confidence_auto_publish", 0.60))
    except (TypeError, ValueError):
        threshold = 0.60
    threshold = max(0.50, min(threshold, 1.00))
    paused = bool(source.get("emergency_pause", False))
    if paused:
        state = "Emergency pause"
        explanation = "All scheduled publishing is blocked. Proposals remain review-only."
    elif mode == "paused":
        state = "Paused"
        explanation = "The strategist can analyse and record proposals, but cannot publish automatically."
    elif mode == "shadow":
        state = "Shadow mode"
        explanation = "The worker records what it would publish, but does not write metadata to YouTube."
    else:
        state = "Autonomous"
        explanation = (
            f"Publishing is permitted only when Gemini explicitly chooses auto_publish, confidence is at least "
            f"{threshold:.2f}, the seven-day cooldown passes, and daily/weekly/monthly caps remain. "
            "A model decision of review and all metadata-quality audits still require owner approval."
        )
    return {
        "mode": mode,
        "state": state,
        "threshold": threshold,
        "emergency_pause": paused,
        "explanation": explanation,
    }


def _invalidate_activity_cache(store) -> None:
    prefix = f"_strategy_activity_cache_{store.owner_key}_"
    for key in list(st.session_state.keys()):
        if str(key).startswith(prefix):
            st.session_state.pop(key, None)


def _render_custom_strategy_request(store, latest_run, secrets):
    """Render a focused, conversational workspace for channel questions."""
    owner_key = str(getattr(store, "owner_key", "") or "owner")
    history_key = f"strategy_custom_qa_history_{owner_key}"
    history = st.session_state.setdefault(history_key, [])
    evidence = (latest_run or {}).get("metrics_snapshot") or {}
    has_evidence = isinstance(evidence, dict) and bool(evidence)

    st.markdown("### Ask the Strategist")
    st.caption(
        "A conversation about your channel, grounded in the latest saved strategy scan. "
        "Ask follow-up questions, explore opportunities, and request practical recommendations."
    )

    if latest_run:
        run_date = _short_timestamp(latest_run.get("started_at") or latest_run.get("created_at"))
        cadence = str(latest_run.get("cadence") or "latest").replace("_", " ").title()
        meta_cols = st.columns([2, 2, 1])
        meta_cols[0].caption(f"**Evidence snapshot**  \n{run_date}")
        meta_cols[1].caption(f"**Scan type**  \n{cadence}")
        meta_cols[2].caption(f"**Conversation**  \n{len(history)} messages")
    else:
        st.info("Run Channel Strategist once to create a channel snapshot. Your questions will use that saved evidence.")

    if not has_evidence:
        return

    toolbar_col, clear_col = st.columns([5, 1])
    with toolbar_col:
        st.caption("Your questions are advisory. Nothing is edited or published from this chat.")
    with clear_col:
        if st.button("Clear", key="strategy_custom_qa_clear", help="Clear this conversation"):
            st.session_state[history_key] = []
            st.rerun()

    suggestions = [
        "What are my three biggest growth opportunities?",
        "Which discovery sources should I focus on?",
        "What should I improve first on my long-form videos?",
    ]
    st.caption("Try asking")
    suggestion_cols = st.columns(3)
    selected_prompt = None
    for index, (column, prompt) in enumerate(zip(suggestion_cols, suggestions)):
        with column:
            if st.button(
                prompt,
                key=f"strategy_custom_qa_suggestion_{index}",
                use_container_width=True,
                help="Send this question to the strategist",
            ):
                selected_prompt = prompt

    for item in history[-10:]:
        question = str(item.get("question") or "").strip()
        response = item.get("response") or {}
        if question:
            with st.chat_message("user"):
                st.write(question)
        with st.chat_message("assistant"):
            st.markdown(response.get("answer") or "No answer was returned.")
            findings = response.get("key_findings") or []
            actions = response.get("recommended_actions") or []
            gaps = response.get("data_gaps") or []
            followups = response.get("suggested_followups") or []
            if findings or actions or gaps or followups:
                with st.expander("Evidence, recommendations and data limits"):
                    for finding in findings:
                        if not isinstance(finding, dict):
                            continue
                        st.markdown(f"**{finding.get('finding') or 'Finding'}**")
                        if finding.get("evidence"):
                            st.write(f"Evidence: {finding['evidence']}")
                        if finding.get("implication"):
                            st.caption(f"Why it matters: {finding['implication']}")
                    if actions:
                        st.markdown("**Recommended next steps**")
                        for action in actions:
                            if not isinstance(action, dict):
                                continue
                            priority = str(action.get("priority") or "unranked").title()
                            st.markdown(f"- **{priority}: {action.get('action') or 'Review opportunity'}**")
                            if action.get("reason"):
                                st.caption(action["reason"])
                    if gaps:
                        st.markdown("**Data not available in this scan**")
                        for gap in gaps:
                            st.markdown(f"- {gap}")
                    if followups:
                        st.markdown("**Possible follow-up questions**")
                        for followup in followups:
                            st.markdown(f"- {followup}")
            st.caption(
                f"{response.get('provider', 'unknown')} · {response.get('model', 'unknown')}"
            )

    typed_question = st.chat_input(
        "Ask anything about your channel strategy…",
        key="strategy_custom_qa_chat_input",
        max_chars=1600,
    )
    question = str(selected_prompt or typed_question or "").strip()
    if question:
        try:
            with st.spinner("Reviewing your channel evidence…"):
                response = answer_channel_question(
                    snapshot=evidence,
                    question=question,
                    secrets=secrets,
                    history=history[-2:],
                    strategy_report=(latest_run or {}).get("strategy_report") or {},
                    run_context={
                        "cadence": (latest_run or {}).get("cadence"),
                        "status": (latest_run or {}).get("status"),
                        "started_at": (latest_run or {}).get("started_at"),
                        "metrics_period": (latest_run or {}).get("metrics_period") or {},
                        "model_name": (latest_run or {}).get("model_name"),
                    },
                )
            history.append({"question": question, "response": response})
            del history[:-10]
            st.session_state[history_key] = history
            st.rerun()
        except Exception as error:
            st.error(f"Could not complete this request: {type(error).__name__}: {str(error)[:400]}")

def _load_activity_snapshot(store, active_section: str = "Overview") -> dict:
    """Load and cache only the read-only data required by the active section."""
    section = str(active_section or "Overview")
    key = f"_strategy_activity_cache_{store.owner_key}_{section.casefold().replace(' ', '_')}"
    now = time.monotonic()
    cached = st.session_state.get(key) or {}
    if now - float(cached.get("loaded_at", 0)) < 15:
        return cached.get("data") or {}

    data = {"settings": store.get_strategy_settings()}
    if section in {"Overview", "Ask Strategist", "Run & action history"}:
        data["runs"] = store.list_strategy_runs(limit=30)
    if section == "Overview":
        data["watchdog_events"] = store.list_strategy_watchdog_events(limit=12)
    if section == "Run & action history":
        data["recent_actions"] = store.list_strategy_actions(limit=40)
    if section == "Learning":
        data["runs"] = store.list_strategy_runs(limit=30)
        if is_derived_metrics_allowed():
            data["evaluations"] = store.list_action_evaluations(limit=100)
            data["learning_actions"] = store.list_strategy_actions(limit=100)
        else:
            data["evaluations"] = []
            data["learning_actions"] = []

    st.session_state[key] = {"loaded_at": now, "data": data}
    return data


def _publish_review_action(store, youtube, action: dict) -> tuple[bool, str]:
    action_id = action.get("id")
    video_id = action.get("video_id")
    before = action.get("before_metadata") or {}
    proposed = action.get("proposed_metadata") or {}
    digest = action.get("approval_digest") or ""
    if youtube is None:
        return False, "Reconnect YouTube before publishing an approved proposal."
    if action.get("status") != "pending_review":
        return False, "This proposal is no longer pending review. Refresh the queue before publishing."
    if not action_id or not video_id or not before or not proposed or not digest:
        return False, "This saved action is incomplete. It was not published; run a fresh strategy scan."

    def audit_callback(entry):
        store.update_strategy_action(action_id, store.owner_key, {
            "audit_log": entry,
            "updated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        })

    try:
        result = connector.apply_approved_dashboard_proposal(
            youtube, video_id, before, proposed, digest,
            audit_callback=audit_callback,
        )
        if not isinstance(result, dict) or result.get("result") != "success":
            raise RuntimeError("YouTube did not confirm the metadata update.")
        after_metadata = None
        after_snapshot_warning = None
        try:
            after = connector.fetch_video_snippet(youtube, video_id)
            after_metadata = {
                "title": after.get("title") or "",
                "description": after.get("description") or "",
                "tags": list(after.get("tags") or []),
                "categoryId": after.get("categoryId") or "",
            }
        except Exception as snapshot_error:
            # apply_approved_dashboard_proposal has already verified the write.
            # This second fetch only enriches the audit record.
            after_snapshot_warning = f"{type(snapshot_error).__name__}: {str(snapshot_error)[:800]}"
        store.update_strategy_action(action_id, store.owner_key, {
            "status": "approved_published",
            "after_metadata": after_metadata,
            "result": {
                "result": result.get("result"),
                "url": result.get("url"),
                "post_write_snapshot_warning": after_snapshot_warning,
            },
            "error": None,
            "executed_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
            "updated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        })
        message = "Approved metadata update was published and verified."
        if after_snapshot_warning:
            message += " The extra after-snapshot could not be collected; the publisher verification is retained in the audit log."
        return True, message
    except connector.MetadataVerificationUnavailableError as error:
        store.update_strategy_action(action_id, store.owner_key, {
            "status": "verification_unavailable",
            "error": f"{type(error).__name__}: {str(error)[:1500]}",
            "updated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        })
        return False, "The update may have reached YouTube, but read-back verification was unavailable. Reload the video before retrying."
    except Exception as error:
        store.update_strategy_action(action_id, store.owner_key, {
            "status": "failed",
            "error": f"{type(error).__name__}: {str(error)[:1500]}",
            "updated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        })
        return False, f"Publishing failed safely: {type(error).__name__}: {str(error)[:500]}"


def _publish_metadata_editor_audit(store, youtube, audit: dict) -> tuple[bool, str]:
    """Publish one full-metadata draft from the central review queue."""
    audit_id = str(audit.get("id") or "")
    video_id = str(audit.get("video_id") or "")
    if youtube is None:
        return False, "Reconnect YouTube before publishing this metadata proposal."
    if not audit_id or not video_id or audit.get("status") != "pending_review":
        return False, "This metadata proposal is incomplete or no longer pending review."
    try:
        before = normalize_video_resource(audit.get("before_metadata") or {})
        proposed = normalize_video_resource(audit.get("proposed_metadata") or {})
        if str((audit.get("result") or {}).get("kind") or "") == "schedule_recommendation":
            validate_schedule_recommendation(proposed)
        digest = str(audit.get("approval_digest") or "")
        expected = connector.metadata_proposal_digest(video_id, before, proposed)
        if not digest or not hmac.compare_digest(expected, digest):
            store.update_metadata_editor_audit(audit_id, {
                "status": "stale",
                "error": "The saved proposal digest no longer matches its exact before/after metadata.",
            })
            return False, "The saved proposal changed after review. Reopen the video and stage a fresh draft."

        approved = store.update_metadata_editor_audit(audit_id, {
            "status": "approved",
            "approved_by": store.owner_key,
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "error": None,
        })
        if not approved:
            return False, "Could not persist the owner approval."
        claimed = store.claim_metadata_editor_audit(audit_id)
        if not claimed:
            return False, "This proposal was already claimed or is no longer approved."

        result = apply_approved_resource_proposal(
            youtube, video_id, before, proposed, digest
        )
        if result.get("result") != "success":
            store.update_metadata_editor_audit(audit_id, {
                "status": "rejected",
                "result": result,
                "error": "The proposal contained no metadata changes.",
            })
            return False, "There are no metadata changes to publish."

        prior_result = audit.get("result") or {}
        final_result = (
            {
                "kind": "schedule_recommendation",
                "schedule_recommendation": prior_result.get("schedule_recommendation") or {},
                "publish_result": result,
            }
            if prior_result.get("kind") == "schedule_recommendation"
            else result
        )
        store.update_metadata_editor_audit(audit_id, {
            "status": "approved_published",
            "after_metadata": result.get("resource") or proposed,
            "result": final_result,
            "published_at": datetime.now(timezone.utc).isoformat(),
            "error": None,
        })
        return True, "Metadata update was published and verified."
    except connector.MetadataVerificationUnavailableError as error:
        store.update_metadata_editor_audit(audit_id, {
            "status": "verification_unavailable",
            "error": str(error)[:1500],
        })
        return False, "The update may have reached YouTube, but verification is unavailable. Reload the video before retrying."
    except connector.MetadataValidationError as error:
        status = (
            "stale"
            if str((audit.get("result") or {}).get("kind") or "") == "schedule_recommendation"
            else "failed"
        )
        store.update_metadata_editor_audit(audit_id, {
            "status": status,
            "error": str(error)[:1500],
        })
        return False, str(error)
    except RuntimeError as error:
        status = "stale" if "changed after review" in str(error).casefold() else "failed"
        store.update_metadata_editor_audit(audit_id, {
            "status": status,
            "error": str(error)[:1500],
        })
        return False, str(error)
    except Exception as error:
        store.update_metadata_editor_audit(audit_id, {
            "status": "failed",
            "error": f"{type(error).__name__}: {str(error)[:1500]}",
        })
        return False, f"Publishing failed safely: {type(error).__name__}: {str(error)[:500]}"


def _friendly_gemini_error(error: str) -> str:
    """Translate noisy provider failures into clear, actionable UI messages."""
    message = str(error or "")
    lowered = message.casefold()
    if "groq_api_key is not configured" in lowered:
        return (
            "All four configured Gemini models were exhausted, but the Groq stage was skipped because "
            "the GROQ_API_KEY GitHub Actions repository secret is missing. Add that secret to enable "
            "GPT-OSS 120B → GPT-OSS 20B as the final fallback."
        )
    if "all configured gemini models and groq strategy fallbacks failed" in lowered:
        return (
            "The complete Gemini and Groq model chains were exhausted. The deterministic YouTube "
            "analytics snapshot was retained, but no incomplete or invalid model output was used."
        )
    if "readtimeout" in lowered or "timeout" in lowered:
        return (
            "The active AI provider did not deliver the next response chunk before its read deadline. "
            "Incomplete output was discarded. The worker advances through the configured Gemini models "
            "before trying Groq; no partial strategy is accepted."
        )
    if "http 429" in lowered or "resource_exhausted" in lowered:
        return (
            "An AI provider rate or quota limit was reached. The worker advances through the configured "
            "Gemini model chain, then tries Groq GPT-OSS when GROQ_API_KEY is configured. If the full "
            "chain fails, measured channel analytics are retained without accepting partial model output. "
            "Consumer AI subscriptions do not automatically raise developer API quotas."
        )
    if "http 503" in lowered or "service unavailable" in lowered:
        return (
            "Gemini was temporarily unavailable. The worker tries all four configured Gemini models in "
            "order and then the Groq GPT-OSS fallback chain. If those providers are also unavailable, "
            "channel metrics remain saved and no incomplete AI analysis is used."
        )
    if "groq strategy fallback rejected the request" in lowered:
        return (
            "Groq rejected the fallback request. Check the GROQ_API_KEY repository secret and that "
            "GPT-OSS models are enabled for this Groq project; no model output was accepted."
        )
    if "http 404" in lowered or "not_found" in lowered:
        return (
            "One configured model ID was unavailable. The worker records that model failure and moves "
            "to the next model in the configured sequence; inspect the technical error for the provider "
            "and model that failed."
        )
    if "http 401" in lowered or "authentication failed" in lowered:
        if "groq" in lowered:
            return "Groq rejected its API key. Check that the GitHub Actions GROQ_API_KEY secret is current."
        return "Gemini rejected the API key. Check that the GitHub Actions GEMINI_API_KEY secret is current."
    if "http 403" in lowered or "access is denied" in lowered:
        return (
            "Google denied Gemini API access for this project. Check the selected AI Studio project, "
            "API access and billing permissions."
        )
    return message[:1600]


def _short_timestamp(value: str) -> str:
    raw = str(value or "").replace("T", " ")
    if raw.endswith("+00:00"):
        raw = raw[:-6] + " UTC"
    return raw[:19] or "Not recorded"


@st.fragment(run_every="2s")
def _render_live_gemini_progress(store):
    """Poll the newest owner-scoped run while it is active and display streamed output."""
    try:
        current_runs = store.list_strategy_runs(limit=1)
        current = current_runs[0] if current_runs else None
    except Exception as error:
        st.caption(f"Live AI progress is temporarily unavailable ({type(error).__name__}).")
        return
    if not current or current.get("status") != "running":
        return

    progress = current.get("gemini_progress") or {}
    phase = str(progress.get("phase") or "preparing")
    provider = str(progress.get("provider") or "gemini").strip().title()
    model = str(progress.get("model") or current.get("model_name") or provider)
    attempt = progress.get("attempt")
    max_attempts = progress.get("max_attempts") or (3 if provider.casefold() == "gemini" else 2)
    chars = int(progress.get("chars_received") or 0)
    elapsed = progress.get("elapsed_seconds")
    started_at = progress.get("started_at")
    if started_at:
        try:
            started = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            live_elapsed = max(0.0, (datetime.now(timezone.utc) - started).total_seconds())
            elapsed = max(float(elapsed or 0), live_elapsed)
        except (TypeError, ValueError):
            pass
    first_chunk = progress.get("first_chunk_seconds")
    labels = {
        "preparing": "Preparing evidence",
        "connecting": f"Connecting to {provider}",
        "streaming": f"Receiving {provider} response",
        "retrying": f"Retrying {provider} request",
        "stream_complete": "Stream received; validating response",
        "validated": f"{provider} response validated",
        "failed": f"{provider} request failed",
    }
    with st.container(border=True):
        st.markdown("### Live AI response")
        st.caption(
            f"{labels.get(phase, phase.replace('_', ' ').title())} · {model}"
            + (f" · Attempt {attempt}/{max_attempts}" if attempt else "")
        )
        metric_cols = st.columns(3)
        metric_cols[0].metric("Characters received", f"{chars:,}")
        metric_cols[1].metric(
            "Time to first chunk",
            f"{first_chunk:.1f}s" if isinstance(first_chunk, (int, float)) else "Waiting",
        )
        metric_cols[2].metric(
            "Generation time",
            f"{elapsed:.1f}s" if isinstance(elapsed, (int, float)) else "—",
        )
        preview = str(progress.get("preview") or "")
        if preview:
            st.caption("Live response preview (partial output; not yet eligible for strategy or publishing)")
            st.text(preview[-2400:])
        elif phase in {"preparing", "connecting"}:
            st.info(f"Waiting for {provider}'s first response chunk. The timer and connection status will update automatically.")
        elif phase == "retrying":
            st.warning("The previous stream stalled. Its partial output was discarded; a complete retry is starting.")
        else:
            st.caption("No response text has arrived yet.")
        st.caption("This panel refreshes every 2 seconds while the worker is running.")


def render_strategy_activity(store, youtube=None, secrets=None):
    """Render a separated, user-centred channel strategist workspace."""
    secrets = secrets or {}
    if not store:
        st.info("Connect the owner workspace to load the Channel Strategist.")
        return

    st.markdown("## Channel Strategist")
    st.caption(
        "A dedicated workspace for scheduled channel monitoring, Gemini-first AI analysis, "
        "metadata approvals and measured outcomes."
    )

    active_section = st.segmented_control(
        "Strategist section",
        options=["Overview", "Ask Strategist", "Review queue", "Run & action history", "Learning", "Settings"],
        default="Overview",
        key="strategy_active_section",
        label_visibility="collapsed",
        width="stretch",
    ) or "Overview"

    refresh_col, note_col = st.columns([1, 3])
    with refresh_col:
        if st.button("Refresh strategist data", key="strategy_refresh_data"):
            _invalidate_activity_cache(store)
            st.rerun()
    with note_col:
        st.caption("The latest scan is a saved run snapshot. Refresh to fetch the newest run and live queue state.")

    try:
        snapshot = _load_activity_snapshot(store, active_section)
        settings = snapshot.get("settings") or {}
        runs = snapshot.get("runs") or []
        watchdog_events = snapshot.get("watchdog_events") or []
        # The mutable approval queue is fetched only when its section is open.
        pending = (
            store.list_strategy_actions(status="pending_review", limit=100)
            if active_section == "Review queue" else []
        )
        metadata_pending = (
            store.list_metadata_editor_audits(
                status="pending_review", limit=100, include_metadata=True
            )
            if active_section == "Review queue" else []
        )
        schedule_pending = [
            item for item in metadata_pending
            if str((item.get("result") or {}).get("kind") or "") == "schedule_recommendation"
        ]
        metadata_editor_pending = [
            item for item in metadata_pending
            if str((item.get("result") or {}).get("kind") or "") != "schedule_recommendation"
        ]
        live_pending_count = None
        if active_section == "Overview":
            try:
                live_pending_count = (
                    store.count_pending_strategy_actions()
                    + store.count_pending_metadata_editor_audits()
                )
            except Exception as count_error:
                # Keep the overview usable when a count-only read is temporarily unavailable.
                st.session_state["_strategy_pending_count_warning"] = (
                    f"Live review count unavailable: {type(count_error).__name__}"
                )
        recent_actions = snapshot.get("recent_actions") or []
        evaluations = snapshot.get("evaluations") or []
        learning_actions = snapshot.get("learning_actions") or []
        latest_run = runs[0] if runs else None
        if latest_run is None:
            latest_runs = store.list_strategy_runs(limit=1)
            latest_run = latest_runs[0] if latest_runs else None
        if active_section == "Ask Strategist":
            _render_custom_strategy_request(store, latest_run, secrets)
    except Exception as error:
        st.warning(f"Could not load strategist activity: {error}")
        return

    is_emergency_paused = bool(settings.get("emergency_pause", False))
    if is_emergency_paused:
        st.error(
            "GLOBAL EMERGENCY PAUSE IS ACTIVE — automated publishing is blocked across all monitoring schedules."
        )

    if active_section == "Overview":
        policy = _automation_policy_summary(settings)
        with st.container(border=True):
            policy_cols = st.columns([1, 1, 3])
            policy_cols[0].metric("Publishing policy", policy["state"])
            policy_cols[1].metric("Auto confidence floor", f"{policy['threshold']:.2f}")
            policy_cols[2].caption(policy["explanation"])

    if active_section == "Overview":
        # A quick status strip for the three schedules. No cadence filter or dropdown.
        latest_by_cadence = {}
        for cadence in ("daily", "weekly", "monthly"):
            latest_by_cadence[cadence] = next(
                (run for run in runs if str(run.get("cadence") or "daily").lower() == cadence),
                None,
            )
    
        cadence_cols = st.columns(3)
        cadence_descriptions = {
            "daily": "Daily monitoring · 08:00 IST",
            "weekly": "Weekly review · Sunday 09:00 IST",
            "monthly": "Monthly review · Day 5, 10:00 IST",
        }
        for col, cadence in zip(cadence_cols, ("daily", "weekly", "monthly")):
            run = latest_by_cadence[cadence]
            with col:
                with st.container(border=True):
                    st.markdown(f"**{cadence.title()}**")
                    st.caption(cadence_descriptions[cadence])
                    if run:
                        result = run.get("result") or {}
                        status = _pretty_status(run.get("status"))
                        st.markdown(f"**{status}**")
                        st.caption(_short_timestamp(run.get("started_at") or run.get("created_at")))
                        st.caption(
                            f"{int(result.get('proposals') or 0)} proposals · "
                            f"{int(result.get('shadow_published') or 0)} shadow · "
                            f"{int(result.get('pending_review') or 0)} review"
                        )
                    else:
                        st.caption("No run recorded yet")
    
        if watchdog_events:
            latest_watchdog = watchdog_events[0]
            st.markdown("### Backup trigger health")
            st.caption(
                f"Latest Supabase watchdog check: {_short_timestamp(latest_watchdog.get('created_at'))} · "
                f"{_pretty_status(latest_watchdog.get('status'))}"
            )
            st.caption(str(latest_watchdog.get("detail") or "No additional details recorded."))
            with st.expander("Recent backup-trigger checks"):
                status_labels = {
                    "dispatch_submitted": "Dispatch submitted",
                    "dispatch_accepted": "GitHub accepted",
                    "dispatch_failed": "Dispatch failed",
                    "waiting_for_response": "Waiting for API response",
                    "waiting_for_run": "Waiting for worker run",
                    "run_detected": "Daily run already exists",
                    "secret_missing": "GitHub token missing",
                }
                st.dataframe(
                    [{
                        "Checked (UTC)": _short_timestamp(item.get("created_at")),
                        "Outcome": status_labels.get(item.get("status"), _pretty_status(item.get("status"))),
                        "HTTP": item.get("http_status_code") or "",
                        "Details": item.get("detail") or "",
                    } for item in watchdog_events],
                    use_container_width=True,
                    hide_index=True,
                )
    
        latest = runs[0] if runs else None
        if not latest:
            st.info(
                "No strategist runs have been recorded yet. The scheduled GitHub Actions jobs "
                "will populate this overview after their first run."
            )
        else:
            if latest.get("status") == "running":
                _render_live_gemini_progress(store)
            metrics_period = latest.get("metrics_period") or {}
            result = latest.get("result") or {}
            st.markdown("### Latest channel scan")
            top_cols = st.columns(4)
            top_cols[0].metric("Run status", _pretty_status(latest.get("status")))
            top_cols[1].metric("Proposals", int(result.get("proposals") or 0))
            top_cols[2].metric("Shadow-tested", int(result.get("shadow_published") or 0))
            if live_pending_count is None:
                top_cols[3].metric("Pending now", "Unavailable")
                warning = st.session_state.get("_strategy_pending_count_warning")
                if warning:
                    st.caption(warning)
            else:
                top_cols[3].metric("Pending now", int(live_pending_count))
            st.caption(
                f"Review candidates recorded when this scan ran: {int(result.get('pending_review') or 0)}. "
                + (
                    "The Pending now metric above is read from the live approval tables."
                    if live_pending_count is not None
                    else "The live approval-table count could not be read during this refresh."
                )
            )

            model_used = str(latest.get("model_name") or "Not recorded")
            st.caption(
                f"{str(latest.get('cadence') or 'daily').title()} cycle · "
                f"{_short_timestamp(latest.get('started_at'))} · "
                f"Analytics: {metrics_period.get('current_start', '?')} to "
                f"{metrics_period.get('current_end', '?')} · Model: {model_used}"
            )

            if latest.get("error"):
                st.warning(_friendly_gemini_error(latest.get("error")))
                with st.expander("Technical error details"):
                    st.code(str(latest.get("error"))[:4000])

            snapshot = latest.get("metrics_snapshot") or {}
            channel_metrics = snapshot.get("channel_metrics") or {}
            deltas = snapshot.get("period_deltas_percent") or {}
            st.markdown("### Channel performance")
            previous_start = metrics_period.get("previous_start")
            previous_end = metrics_period.get("previous_end")
            comparison_note = (
                f"compared with {previous_start} to {previous_end}"
                if previous_start and previous_end else "compared with the previous equivalent reporting period"
            )
            st.caption(
                "Source: YouTube Analytics API metrics_snapshot saved by this strategist run. "
                f"Current reporting window: {metrics_period.get('current_start', '?')} to "
                f"{metrics_period.get('current_end', '?')}; {comparison_note}. "
                "This is the latest saved scan snapshot, not a live real-time counter or lifetime total."
            )
            metric_cols = st.columns(4)
            metric_items = [
                ("Period views", channel_metrics.get("views"), deltas.get("views") if is_derived_metrics_allowed() else None),
                ("Watch time (min)", channel_metrics.get("estimatedMinutesWatched"), deltas.get("estimatedMinutesWatched") if is_derived_metrics_allowed() else None),
                ("Subscribers gained", channel_metrics.get("subscribersGained"), deltas.get("subscribersGained") if is_derived_metrics_allowed() else None),
                ("Subscribers lost", channel_metrics.get("subscribersLost"), None),
            ]
            for col, (label, value, delta) in zip(metric_cols, metric_items):
                number = f"{value:,.0f}" if isinstance(value, (int, float)) else "Unavailable"
                delta_text = f"{delta:+.1f}% vs prior period" if isinstance(delta, (int, float)) else None
                col.metric(label, number, delta=delta_text)

            intelligence = snapshot.get("channel_intelligence") or {}
            if intelligence:
                st.markdown("### Channel intelligence")
                daily_status = str(intelligence.get("daily_activity_status") or "unknown").replace("_", " ").title()
                intel_cols = st.columns(3)
                intel_cols[0].metric("Daily rows collected", int(intelligence.get("daily_rows_collected") or 0))
                intel_cols[1].metric("Scheduled uploads", int(intelligence.get("scheduled_upload_count") or 0))
                intel_cols[2].metric("Daily history", daily_status)
                history_period = intelligence.get("history_period") or {}
                st.caption(
                    f"Local upload-time timezone: {intelligence.get('timezone') or 'Asia/Kolkata'} · "
                    f"Daily activity period: {history_period.get('start', '?')} to {history_period.get('end', '?')} · "
                    "Daily performance is not hourly attribution."
                )
                if intelligence.get("daily_activity_error"):
                    st.warning(f"Daily activity history unavailable: {intelligence.get('daily_activity_error')}")
                intel_patterns = intelligence.get("patterns") or {}
                timing_rows = [
                    item for item in (intel_patterns.get("timing_by_time_window") or [])
                    if int(item.get("sample_size") or 0) >= 5
                ]
                weekday_rows = [
                    item for item in (intel_patterns.get("timing_by_weekday") or [])
                    if int(item.get("sample_size") or 0) >= 5
                ]
                joint_rows = [
                    item for item in (intel_patterns.get("timing_by_weekday_and_window") or [])
                    if int(item.get("sample_size") or 0) >= 5
                ]
                metadata_rows = [
                    item for item in (intel_patterns.get("metadata_title_features") or [])
                    if int(item.get("sample_size") or 0) >= 5
                ]
                if intelligence.get("derived_metrics_status") == "disabled_pending_youtube_approval":
                    st.warning(
                        "Pattern analysis and adaptive schedule recommendations are disabled until YouTube "
                        "approves this API client's additional Analytics & Reporting derived-metrics use case. "
                        "Raw authorized daily statistics and scheduled-upload inventory can still be collected."
                    )
                    st.markdown(
                        "[Review YouTube's additional policies for derived metrics and data storage](https://developers.google.com/youtube/terms/derived-metrics-policy)"
                    )
                elif timing_rows:
                    st.markdown("**Early performance by publishing window**")
                    st.dataframe([{
                        "Format": item.get("format_group"),
                        "Window (IST)": str(item.get("group") or "").replace("_", " ").title(),
                        "Videos": item.get("sample_size"),
                        "Median first-7d views": item.get("median_first_7d_views"),
                        "Evidence": item.get("evidence_strength"),
                    } for item in timing_rows], use_container_width=True, hide_index=True)
                if weekday_rows:
                    st.markdown("**Early performance by publishing weekday**")
                    st.dataframe([{
                        "Format": item.get("format_group"),
                        "Weekday": item.get("group"),
                        "Videos": item.get("sample_size"),
                        "Median first-7d views": item.get("median_first_7d_views"),
                        "Evidence": item.get("evidence_strength"),
                    } for item in weekday_rows], use_container_width=True, hide_index=True)
                if joint_rows:
                    st.markdown("**Combined publishing slots used by the schedule optimizer**")
                    st.dataframe([{
                        "Format": item.get("format_group"),
                        "Weekday": item.get("weekday"),
                        "Window (IST)": str(item.get("time_window") or "").replace("_", " ").title(),
                        "Videos": item.get("sample_size"),
                        "Median first-7d views": item.get("median_first_7d_views"),
                        "Typical publish hour (IST)": item.get("median_publish_hour_local"),
                        "Evidence": item.get("evidence_strength"),
                    } for item in joint_rows], use_container_width=True, hide_index=True)
                if metadata_rows:
                    st.markdown("**Title-structure cohorts**")
                    st.dataframe([{
                        "Format": item.get("format_group"),
                        "Title feature": str(item.get("title_feature") or "").replace("_", " ").title(),
                        "Videos": item.get("sample_size"),
                        "Median first-7d views": item.get("median_first_7d_views"),
                        "Evidence": item.get("evidence_strength"),
                    } for item in metadata_rows], use_container_width=True, hide_index=True)
                if (
                    intelligence.get("derived_metrics_status") != "disabled_pending_youtube_approval"
                    and not (timing_rows or weekday_rows or joint_rows or metadata_rows)
                ):
                    st.info(
                        "Not enough complete first-seven-day observations to identify reliable timing or title patterns yet. "
                        "Cohorts need at least five comparable uploads; smaller groups are intentionally not promoted as recommendations."
                    )
                st.caption(intelligence.get("note") or "Observed patterns are descriptive, not causal.")

            report = latest.get("strategy_report") or {}
            st.markdown("### AI strategy briefing")
            if is_derived_metrics_allowed():
                if report.get("executive_summary"):
                    st.write(report["executive_summary"])
            else:
                st.info(
                    "Performance-derived summaries are hidden until the additional YouTube derived-metrics use case is approved. "
                    "Raw native metrics remain available above."
                )
            if model_used == "deterministic":
                st.info(
                    "This run contains the deterministic analytics summary only. "
                    "No Gemini-generated strategy or metadata proposal was accepted."
                )

            patterns = report.get("patterns") or []
            actions = report.get("growth_actions") or []
            ideas = report.get("content_ideas") or []
            if not is_derived_metrics_allowed():
                if patterns or actions:
                    st.info(
                        "Historical performance-derived patterns and priorities are hidden while "
                        "the YouTube derived-metrics approval switch is disabled."
                    )
                patterns = []
                actions = []
            if patterns:
                with st.expander(f"Patterns detected ({len(patterns)})", expanded=True):
                    for item in patterns:
                        st.markdown(f"**{item.get('pattern', 'Channel pattern')}**")
                        st.write(item.get("evidence") or "No supporting evidence was recorded.")
                        if item.get("implication"):
                            st.caption(
                                f"Implication: {item.get('implication')} · "
                                f"Confidence: {item.get('confidence', 'Not stated')}"
                            )
            if actions:
                with st.expander(f"Prioritized growth actions ({len(actions)})", expanded=True):
                    st.caption(
                        "Priority is assigned from measured video opportunities and verified channel-period trends, "
                        "not from the model's own priority label. Audience and search reports remain descriptive context."
                    )
                    for item in actions:
                        rank = item.get("priority_rank")
                        tier = item.get("priority_tier")
                        heading = (
                            f"P{rank} · {tier} priority"
                            if rank and tier
                            else f"Model-suggested priority: {item.get('priority', 'Not ranked')}"
                        )
                        st.markdown(
                            f"**{heading}: {item.get('action', 'Review channel')}**"
                        )
                        if item.get("growth_area"):
                            st.caption(
                                "Growth area: "
                                + str(item.get("growth_area")).replace("_", " ").title()
                            )
                        st.write(item.get("reason") or "")
                        if item.get("priority_reason"):
                            st.caption(item["priority_reason"])
                        for evidence in item.get("evidence_basis") or []:
                            score = evidence.get("opportunity_score")
                            score_text = (
                                f" · existing opportunity score {score:g}"
                                if isinstance(score, (int, float)) and not isinstance(score, bool)
                                else ""
                            )
                            st.caption(
                                f"Measured {evidence.get('diagnosis', 'video')} evidence — "
                                f"{evidence.get('title', 'Untitled video')}{score_text}. "
                                + " ".join(evidence.get("reasons") or [])
                            )
                        related = item.get("related_video_ids") or []
                        if related:
                            st.caption("Supporting videos: " + ", ".join(str(value) for value in related))
            if ideas:
                with st.expander(f"Content opportunities ({len(ideas)})", expanded=False):
                    for item in ideas:
                        st.markdown(
                            f"**{item.get('topic', 'Topic idea')}** · "
                            f"{item.get('format', 'Format not stated')}"
                        )
                        if item.get("hook"):
                            st.write(f"Suggested hook: {item['hook']}")
                        st.caption(item.get("evidence") or "")

    elif active_section == "Review queue":
        st.markdown("### Metadata proposals")
        st.caption(
            "Review the exact original and proposed metadata. Bulk publishing requires a separate "
            "confirmation that you have reviewed every proposal. Each update is still checked against live YouTube metadata."
        )
        total_pending = len(pending) + len(metadata_editor_pending)
        if total_pending:
            queue_ids = (
                [f"strategy:{item.get('id')}" for item in pending]
                + [f"editor:{item.get('id')}" for item in metadata_editor_pending]
            )
            bulk_queue_fingerprint = hashlib.sha256(
                "|".join(sorted(queue_ids)).encode("utf-8")
            ).hexdigest()[:12]
            bulk_confirmed = st.checkbox(
                f"I reviewed all {total_pending} metadata proposals and approve publishing every item in this batch.",
                key=f"strategy_bulk_publish_confirm_{bulk_queue_fingerprint}",
            )
            if st.button(
                f"Publish all {total_pending} metadata proposals",
                key="strategy_publish_all",
                type="primary",
                disabled=not bulk_confirmed or youtube is None,
                use_container_width=True,
            ):
                # Re-read both queues immediately before publishing so a stale UI
                # snapshot cannot publish a proposal already handled elsewhere.
                try:
                    fresh_pending = store.list_strategy_actions(status="pending_review", limit=100)
                    fresh_metadata = store.list_metadata_editor_audits(
                        status="pending_review", limit=100, include_metadata=True
                    )
                    fresh_strategy_by_id = {str(item.get("id")): item for item in fresh_pending}
                    fresh_metadata_by_id = {str(item.get("id")): item for item in fresh_metadata}
                    eligible_strategy = [
                        fresh_strategy_by_id[str(item.get("id"))]
                        for item in pending
                        if str(item.get("id")) in fresh_strategy_by_id
                    ]
                    eligible_metadata = [
                        fresh_metadata_by_id[str(item.get("id"))]
                        for item in metadata_editor_pending
                        if str(item.get("id")) in fresh_metadata_by_id
                    ]
                    eligible_count = len(eligible_strategy) + len(eligible_metadata)
                    if not eligible_count:
                        st.info("No proposals remain pending. The queue has been refreshed.")
                    else:
                        progress = st.progress(0, text="Publishing approved metadata proposals…")
                        successes = 0
                        failures = []
                        position = 0
                        for item in eligible_strategy:
                            position += 1
                            ok, message = _publish_review_action(store, youtube, item)
                            if ok:
                                successes += 1
                            else:
                                failures.append(f"{item.get('video_title') or item.get('video_id')}: {message}")
                            progress.progress(position / eligible_count, text=f"Processed {position} of {eligible_count}")
                        for item in eligible_metadata:
                            position += 1
                            ok, message = _publish_metadata_editor_audit(store, youtube, item)
                            if ok:
                                successes += 1
                            else:
                                failures.append(f"{item.get('video_title') or item.get('video_id')}: {message}")
                            progress.progress(position / eligible_count, text=f"Processed {position} of {eligible_count}")
                        _invalidate_activity_cache(store)
                        st.success(f"Published and verified {successes} of {eligible_count} proposals.")
                        if failures:
                            st.warning("Some proposals were not published:\n" + "\n".join(failures))
                        st.rerun()
                except Exception as error:
                    _invalidate_activity_cache(store)
                    st.error(f"Bulk publish stopped safely: {error}")
        else:
            if schedule_pending:
                st.info("Only individually approved schedule recommendations are waiting below. They are excluded from Publish all.")
            else:
                st.success("The review queue is clear.")
        for index, action in enumerate(pending, 1):
            action_id = str(action.get("id") or f"pending-{index}")
            title = action.get("video_title") or "Untitled video"
            confidence = action.get("confidence")
            confidence_label = (
                f" · confidence {float(confidence):.2f}" if confidence is not None else ""
            )
            with st.container(border=True):
                st.markdown(f"**{index}. {title}**")
                st.caption(
                    f"{_pretty_status(action.get('classification'))} · "
                    f"{str(action.get('cadence') or 'daily').title()}"
                    f"{confidence_label}"
                )
                video_id = action.get("video_id") or ""
                if video_id:
                    st.markdown(f"[Open video on YouTube](https://www.youtube.com/watch?v={video_id})")
                if is_derived_metrics_allowed():
                    st.write(action.get("reason") or "No rationale was recorded.")
                else:
                    st.caption(derived_metrics_disabled_message())
                st.caption(f"Diagnosis: {action.get('diagnosis') or 'Not recorded'}")

                # Make the reason for a review hold visible instead of making
                # Autonomous mode look as though it failed to activate.
                confidence_value = action.get("confidence")
                try:
                    confidence_numeric = float(confidence_value)
                except (TypeError, ValueError):
                    confidence_numeric = None
                threshold = float(settings.get("min_confidence_auto_publish", 0.60))
                if action.get("diagnosis") == "metadata_quality":
                    st.info("Review-only metadata audit: this proposal is intentionally excluded from autonomous publishing.")
                elif confidence_numeric is not None and confidence_numeric < threshold:
                    st.info(
                        f"Review required: confidence {confidence_numeric:.2f} is below your "
                        f"autonomous publishing threshold of {threshold:.2f}."
                    )
                elif "model requested review" in str(action.get("reason") or "").casefold():
                    st.info("Review required: the strategy model explicitly requested owner review.")
                evidence = action.get("evidence") or {}
                if evidence.get("cooldown_blocked"):
                    st.caption(
                        evidence.get("cooldown_reason")
                        or "The seven-day metadata baseline/cooldown is not satisfied."
                    )
                if is_derived_metrics_allowed():
                    for reason in evidence.get("reasons") or []:
                        st.caption(str(reason))
                elif evidence.get("reasons"):
                    st.caption(derived_metrics_disabled_message())

                before = action.get("before_metadata") or {}
                proposed = action.get("proposed_metadata") or {}
                left, right = st.columns(2)
                with left:
                    st.markdown("**Current metadata**")
                    st.text_area(
                        "Current title",
                        value=str(before.get("title") or ""),
                        disabled=True,
                        key=f"strategy_before_title_{action_id}",
                    )
                    st.text_area(
                        "Current description",
                        value=str(before.get("description") or ""),
                        height=140,
                        disabled=True,
                        key=f"strategy_before_desc_{action_id}",
                    )
                    st.caption("Tags: " + ", ".join(before.get("tags") or []))
                with right:
                    st.markdown("**Proposed metadata**")
                    st.text_area(
                        "Proposed title",
                        value=str(proposed.get("title") or ""),
                        disabled=True,
                        key=f"strategy_after_title_{action_id}",
                    )
                    st.text_area(
                        "Proposed description",
                        value=str(proposed.get("description") or ""),
                        height=140,
                        disabled=True,
                        key=f"strategy_after_desc_{action_id}",
                    )
                    st.caption("Tags: " + ", ".join(proposed.get("tags") or []))

                diff = build_metadata_diff(before, proposed)
                changed_fields = diff["changed_fields"]
                st.caption("Fields changing: " + (", ".join(changed_fields) or "None"))
                with st.expander("Detailed metadata changes", expanded=True):
                    if not changed_fields:
                        st.info("No semantic metadata changes detected. Tag order or casing alone does not count as an optimization.")
                    if "title" in changed_fields:
                        st.markdown("**Title — before**")
                        st.code(diff["title"]["before"] or "(empty)")
                        st.markdown("**Title — proposed**")
                        st.code(diff["title"]["after"] or "(empty)")
                    if "description" in changed_fields:
                        st.markdown("**Description — before**")
                        st.text(diff["description"]["before"] or "(empty)")
                        st.markdown("**Description — proposed**")
                        st.text(diff["description"]["after"] or "(empty)")
                    if "tags" in changed_fields:
                        st.markdown("**Tags added**")
                        st.write(diff["tags"]["added"] or "None")
                        st.markdown("**Tags removed**")
                        st.write(diff["tags"]["removed"] or "None")
                    elif diff["tags"]["reordered_only"]:
                        st.caption("Tags are the same set; only their order or casing differs. No tag optimization is counted.")
                    st.markdown("**Hashtags in description — before**")
                    st.write(diff["hashtags"]["before"] or "None")
                    st.markdown("**Hashtags in description — proposed**")
                    st.write(diff["hashtags"]["after"] or "None")
                    if diff["hashtags"]["added"] or diff["hashtags"]["removed"]:
                        st.caption(
                            "Hashtags added: " + (", ".join(diff["hashtags"]["added"]) or "None")
                            + " | removed: " + (", ".join(diff["hashtags"]["removed"]) or "None")
                        )
                reviewed = st.checkbox(
                    "I reviewed the exact before/after metadata and approve this update.",
                    value=False,
                    key=f"strategy_approve_check_{action_id}",
                )
                approve_col, reject_col = st.columns(2)
                with approve_col:
                    if st.button(
                        "Approve & publish",
                        key=f"strategy_approve_{action_id}",
                        type="primary",
                        disabled=not reviewed or youtube is None,
                        use_container_width=True,
                    ):
                        with st.spinner("Checking live metadata, publishing and verifying…"):
                            success, message = _publish_review_action(store, youtube, action)
                        if success:
                            st.success(message)
                        else:
                            st.error(message)
                        _invalidate_activity_cache(store)
                        st.rerun()
                with reject_col:
                    if st.button(
                        "Skip proposal",
                        key=f"strategy_skip_{action_id}",
                        use_container_width=True,
                    ):
                        try:
                            import datetime as _datetime
                            store.update_strategy_action(action_id, store.owner_key, {
                                "status": "rejected",
                                "updated_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
                            })
                            _invalidate_activity_cache(store)
                            st.toast("Proposal skipped. YouTube metadata was not changed.")
                            st.rerun()
                        except Exception as error:
                            st.error(f"Could not update the action log: {error}")

        if schedule_pending:
            st.divider()
            st.markdown("### Scheduled upload recommendations")
            st.caption(
                "These proposals change when an upcoming private video becomes public. "
                "They are never included in Publish all; each requires its own explicit approval."
            )
            for audit in schedule_pending:
                audit_id = str(audit.get("id") or "")
                video_id = str(audit.get("video_id") or "")
                result_payload = audit.get("result") or {}
                recommendation = result_payload.get("schedule_recommendation") or {}
                before_status = (audit.get("before_metadata") or {}).get("status") or {}
                proposed_status = (audit.get("proposed_metadata") or {}).get("status") or {}
                current_time = str(before_status.get("publishAt") or recommendation.get("current_publish_at") or "Unavailable")
                proposed_time = str(proposed_status.get("publishAt") or recommendation.get("recommended_publish_at") or "Unavailable")
                evidence = recommendation.get("evidence") or {}
                with st.container(border=True):
                    st.markdown(f"**{audit.get('video_title') or recommendation.get('title') or video_id}**")
                    st.caption(f"Video ID: {video_id} · Upcoming private upload")
                    current_col, proposed_col = st.columns(2)
                    with current_col:
                        st.markdown("**Current schedule**")
                        st.code(current_time)
                    with proposed_col:
                        st.markdown("**Recommended schedule**")
                        st.code(proposed_time)
                    st.write(recommendation.get("rationale") or "A schedule adjustment was suggested from the channel's historical upload patterns.")
                    ev_cols = st.columns(3)
                    ev_cols[0].metric("Current-slot videos", int(evidence.get("current_slot_videos") or 0))
                    ev_cols[1].metric("Recommended-slot videos", int(evidence.get("recommended_slot_videos") or 0))
                    uplift = evidence.get("observed_median_view_difference_percent")
                    ev_cols[2].metric("Observed first-7d difference", f"{float(uplift):+.1f}%" if isinstance(uplift, (int, float)) else "Unavailable")
                    st.caption(
                        recommendation.get("evidence_note")
                        or "This is an observed association, not a prediction. The scheduled time has not been changed."
                    )
                    reviewed = st.checkbox(
                        "I reviewed this exact schedule change and approve moving this video.",
                        key=f"schedule_review_approve_{audit_id}_{str(audit.get('approval_digest') or '')[:10]}",
                    )
                    approve_col, reject_col = st.columns(2)
                    with approve_col:
                        if st.button(
                            "Approve schedule change",
                            type="primary",
                            disabled=not reviewed or youtube is None,
                            key=f"schedule_review_publish_{audit_id}",
                            use_container_width=True,
                        ):
                            success, message = _publish_metadata_editor_audit(store, youtube, audit)
                            if success:
                                st.success("Schedule updated and verified in YouTube.")
                            else:
                                st.error(message)
                            _invalidate_activity_cache(store)
                            st.rerun()
                    with reject_col:
                        if st.button(
                            "Reject schedule suggestion",
                            key=f"schedule_review_reject_{audit_id}",
                            use_container_width=True,
                        ):
                            store.update_metadata_editor_audit(audit_id, {
                                "status": "rejected",
                                "error": "Schedule suggestion rejected by channel owner. YouTube schedule was not changed.",
                            })
                            _invalidate_activity_cache(store)
                            st.toast("Schedule suggestion rejected. YouTube was not changed.")
                            st.rerun()

        if metadata_editor_pending:
            st.divider()
            st.markdown("### Full metadata editor proposals")
            st.caption("These drafts were created in Metadata Editor. They are now reviewed and published from this central queue.")
            for audit in metadata_editor_pending:
                audit_id = str(audit.get("id") or "")
                video_id = str(audit.get("video_id") or "")
                parts = audit.get("updated_parts") or []
                before_resource = audit.get("before_metadata") or {}
                proposed_resource = audit.get("proposed_metadata") or {}
                title = audit.get("video_title") or video_id or "Untitled video"
                with st.expander(f"{title} · {', '.join(parts) or 'Metadata'}", expanded=False):
                    st.caption(f"Video ID: {video_id}")
                    for part in parts:
                        st.markdown(f"**Changed resource: {part}**")
                        old_value = before_resource.get(part, {})
                        new_value = proposed_resource.get(part, {})
                        old_col, new_col = st.columns(2)
                        with old_col:
                            st.caption("Currently published")
                            st.json(old_value)
                        with new_col:
                            st.caption("Proposed")
                            st.json(new_value)
                    open_col, status_col = st.columns([1, 2])
                    with open_col:
                        if st.button("Edit in Metadata Editor", key=f"metadata_review_edit_{audit_id}"):
                            st.session_state["_metadata_editor_reference"] = (
                                f"https://www.youtube.com/watch?v={video_id}"
                            )
                            st.session_state["_metadata_editor_autoload"] = True
                            st.session_state["active_workspace"] = "Metadata Editor"
                            st.rerun()
                    with status_col:
                        st.caption("No metadata is changed until you approve publishing.")
                    reviewed = st.checkbox(
                        "I reviewed this exact before/after metadata and approve publishing.",
                        key=f"metadata_review_approve_{audit_id}_{str(audit.get('approval_digest') or '')[:10]}",
                    )
                    publish_col, reject_col = st.columns(2)
                    with publish_col:
                        if st.button(
                            "Approve & publish metadata",
                            type="primary",
                            disabled=not reviewed or youtube is None,
                            key=f"metadata_review_publish_{audit_id}",
                            use_container_width=True,
                        ):
                            success, message = _publish_metadata_editor_audit(
                                store, youtube, audit
                            )
                            if success:
                                st.success(message)
                            else:
                                st.error(message)
                            _invalidate_activity_cache(store)
                            st.rerun()
                    with reject_col:
                        if st.button(
                            "Reject draft",
                            key=f"metadata_review_reject_{audit_id}",
                            use_container_width=True,
                        ):
                            store.update_metadata_editor_audit(audit_id, {
                                "status": "rejected",
                                "error": "Rejected by channel owner in Review & Publishing.",
                            })
                            _invalidate_activity_cache(store)
                            st.toast("Metadata draft rejected. YouTube was not changed.")
                            st.rerun()
        elif not pending and not schedule_pending:
            st.caption("No full metadata editor drafts are waiting for review.")

    elif active_section == "Run & action history":
        st.markdown("### Monitoring run history")
        if not runs:
            st.caption("No strategy runs recorded yet.")
        else:
            run_rows = []
            for run in runs:
                run_result = run.get("result") or {}
                run_rows.append({
                    "Cadence": str(run.get("cadence") or "daily").title(),
                    "Status": _pretty_status(run.get("status")),
                    "Started": _short_timestamp(run.get("started_at")),
                    "Model": run.get("model_name") or "Not recorded",
                    "Proposals": int(run_result.get("proposals") or 0),
                    "Shadow": int(run_result.get("shadow_published") or 0),
                    "Review": int(run_result.get("pending_review") or 0),
                    "Issues": int(run_result.get("failed") or 0) + int(run_result.get("verification_unavailable") or 0),
                })
            st.dataframe(run_rows, use_container_width=True, hide_index=True)

        st.markdown("### Recent metadata actions")
        if not recent_actions:
            st.caption("No metadata actions recorded yet.")
        for action in recent_actions:
            action_id = action.get("id")
            title = action.get("video_title") or "Untitled video"
            status_raw = action.get("status")
            with st.expander(
                f"{title} · {_pretty_status(status_raw)} · "
                f"{str(action.get('cadence') or 'daily').title()}"
            ):
                action_caption = (
                    f"{_short_timestamp(action.get('created_at'))} · "
                    f"{action.get('classification') or 'unknown'}"
                )
                if is_derived_metrics_allowed() and action.get("reason"):
                    action_caption += " · " + str(action.get("reason"))
                st.caption(action_caption)
                if action.get("error"):
                    st.error(_friendly_gemini_error(action.get("error")))
                    st.code(str(action.get("error"))[:2500])
                audit = action.get("audit_log") or {}
                if audit:
                    st.json({
                        "result": audit.get("result"),
                        "timestamp": audit.get("timestamp"),
                        "before": audit.get("before"),
                        "after": audit.get("after"),
                    }, expanded=False)
                if status_raw in {"auto_published", "approved_published"} and youtube is not None:
                    if st.button(
                        "Rollback to original",
                        key=f"strategy_rollback_{action_id}",
                    ):
                        with st.spinner("Rolling back metadata…"):
                            success, message = rollback_strategy_action(
                                store, youtube, store.owner_key, action_id
                            )
                        if success:
                            st.success(message)
                        else:
                            st.error(message)
                        st.rerun()

    elif active_section == "Learning":
        st.markdown("### Audience & discovery evidence coverage")
        coverage_run = next(
            (
                run for run in runs
                if isinstance((run.get("metrics_snapshot") or {}).get("growth_evidence_coverage"), dict)
            ),
            None,
        )
        coverage = (
            (coverage_run.get("metrics_snapshot") or {}).get("growth_evidence_coverage") or {}
            if coverage_run else {}
        )
        if not coverage:
            st.info(
                "No coverage summary has been recorded yet. The next strategist run will record "
                "report availability without saving raw Analytics rows or making extra API calls."
            )
        else:
            st.caption(
                f"Latest recorded coverage · {_short_timestamp(coverage_run.get('started_at') or coverage_run.get('created_at'))} · "
                f"{coverage.get('scope') or 'bounded report scope'}"
            )
            evidence_cols = st.columns(4)
            evidence_cols[0].metric("Reports available", int(coverage.get("available") or 0))
            evidence_cols[1].metric("No rows", int(coverage.get("no_rows") or 0))
            evidence_cols[2].metric("Unavailable", int(coverage.get("unavailable") or 0))
            evidence_cols[3].metric("Unknown / missing", int(coverage.get("unknown") or 0))
            st.caption(
                f"{int(coverage.get('report_count') or 0)} report checks across "
                f"{int(coverage.get('shortlisted_video_count') or 0)} shortlisted videos plus channel reports. "
                "No rows are not zero; unavailable reports are not negative performance."
            )
            report_rows = [
                {
                    "Scope": item.get("scope", "").title(),
                    "Video": item.get("video_title") or "Channel",
                    "Report": item.get("report", "").replace("_", " ").title(),
                    "Availability": item.get("status", "unknown").replace("_", " ").title(),
                }
                for item in (coverage.get("reports") or [])
                if isinstance(item, dict)
            ]
            if report_rows:
                st.dataframe(report_rows, use_container_width=True, hide_index=True)
            st.caption(str(coverage.get("interpretation") or ""))

        if not is_derived_metrics_allowed():
            st.info(derived_metrics_disabled_message() + " Stored historical evaluation rows are not loaded into the UI or learning prompt.")
        else:
            st.divider()
            st.markdown("### Growth experiment measurement")
            st.caption(
                "Each published metadata edit counts once, even when it has 7-, 14- and 28-day "
                "observations. Overlapping windows are not independent experiments."
            )
            summary = summarize_growth_experiments(evaluations, learning_actions)
            coverage_cols = st.columns(4)
            coverage_cols[0].metric("Published actions evaluated", summary["eligible_actions"])
            coverage_cols[1].metric("Improved", summary["outcomes"]["improved"])
            coverage_cols[2].metric("Declined", summary["outcomes"]["declined"])
            coverage_cols[3].metric("Inconclusive", summary["outcomes"]["inconclusive"])
            st.caption(
                f"{summary['observation_rows']} observation rows collapsed into "
                f"{summary['distinct_actions']} distinct actions. "
                f"{summary['excluded_actions']} non-live/rollback actions excluded; "
                f"{summary['unmatched_actions']} evaluations lacked a matching action record."
            )
            if not summary["actions"]:
                st.info(
                    "No eligible published actions with matching evaluation history are available yet. "
                    "New edits need time to reach an observation window and meet minimum sample sizes."
                )
            else:
                action_rows = []
                for item in summary["actions"]:
                    ctr_delta = item.get("ctr_delta_absolute")
                    views_delta = item.get("views_growth_percent")
                    avp_delta = item.get("average_view_percentage_delta")
                    action_rows.append({
                        "Video ID": item["video_id"],
                        "Diagnosis": item["diagnosis"].replace("_", " ").title(),
                        "Changed fields": ", ".join(item["changed_fields"]) or "Not recorded",
                        "Outcome": item["outcome"].replace("_", " ").title(),
                        "Window": f"{item['observation_days']} days" if item["observation_days"] else "N/A",
                        "Windows observed": ", ".join(str(day) for day in item["observation_windows"]),
                        "CTR change": f"{ctr_delta:+.2f} pp" if isinstance(ctr_delta, (int, float)) else "N/A",
                        "Views change": f"{views_delta:+.1f}%" if isinstance(views_delta, (int, float)) else "N/A",
                        "Retention change": f"{avp_delta:+.2f} pp" if isinstance(avp_delta, (int, float)) else "N/A",
                        "Reason": item["reason"],
                        "Evaluated": _short_timestamp(item.get("evaluated_at")),
                    })
                st.dataframe(action_rows, use_container_width=True, hide_index=True)

            if summary["formats"]:
                st.markdown("#### Outcomes by confirmed video format")
                format_labels = {
                    "SHORTS": "Shorts",
                    "VIDEO_ON_DEMAND": "Long-form",
                    "LIVE_STREAM": "Live stream",
                    "STORY": "Story",
                    "UNCONFIRMED": "Unconfirmed",
                }
                format_rows = [
                    {
                        "Format": format_labels.get(item["creator_content_type"], item["creator_content_type"]),
                        "Distinct actions": item["actions"],
                        "Improved": item["improved"],
                        "Declined": item["declined"],
                        "Stable": item["no_change"],
                        "Inconclusive": item["inconclusive"],
                        "Learning signal": _pretty_status(item["learning_signal"]),
                    }
                    for item in summary["formats"]
                ]
                st.dataframe(format_rows, use_container_width=True, hide_index=True)

            if summary["families"]:
                st.markdown("#### Learning signals by format and strategy family")
                family_rows = []
                for item in summary["families"]:
                    family_rows.append({
                        "Format": format_labels.get(item["creator_content_type"], item["creator_content_type"]),
                        "Diagnosis": item["diagnosis"].replace("_", " ").title(),
                        "Changed fields": ", ".join(item["changed_fields"]) or "Not recorded",
                        "Distinct actions": item["actions"],
                        "Improved": item["improved"],
                        "Declined": item["declined"],
                        "No change": item["no_change"],
                        "Inconclusive": item["inconclusive"],
                        "Learning signal": _pretty_status(item["learning_signal"]),
                    })
                st.dataframe(family_rows, use_container_width=True, hide_index=True)
                st.caption(
                    "Format cohorts are kept separate using YouTube Analytics creatorContentType. "
                    "A directional signal requires at least 5 distinct published actions, at least "
                    "3 conclusive outcomes, and a 75% outcome share. Older actions without a trusted "
                    "format remain Unconfirmed and are never guessed from duration. These patterns "
                    "are learning hints, not proof that a metadata change caused the result."
                )

    elif active_section == "Settings":
        st.markdown("### Automation policy")
        st.caption(
            "These controls govern future scheduled runs. Shadow mode records what Gemini would "
            "change without writing to YouTube."
        )
        emergency_pause = st.toggle(
            "Global emergency pause",
            value=is_emergency_paused,
            key="strategy_emergency_pause_toggle",
            help="Blocks automated publishing across daily, weekly and monthly cycles.",
        )
        current_mode = str(settings.get("automation_mode", "shadow")).strip().lower()
        mode_options = ["Paused", "Shadow mode", "Autonomous mode"]
        mode_lookup = {"paused": "Paused", "shadow": "Shadow mode", "autonomous": "Autonomous mode"}
        selected_mode_label = st.radio(
            "Automation mode",
            options=mode_options,
            index=mode_options.index(mode_lookup.get(current_mode, "Shadow mode")),
            horizontal=True,
            key="strategy_automation_mode_radio",
            help=(
                "Paused: analysis only. Shadow: proposals are logged without YouTube writes. "
                "Autonomous: only measured packaging candidates that the model explicitly marks autonomous, "
            "meet the confidence threshold, pass cooldown and quota checks, and satisfy every safety gate can publish. "
            "Metadata-quality audits and model-requested reviews always stay in this queue."
            ),
        )
        selected_mode = {
            "Paused": "paused",
            "Shadow mode": "shadow",
            "Autonomous mode": "autonomous",
        }[selected_mode_label]

        min_confidence = st.slider(
            "Minimum confidence for autonomous publishing",
            min_value=0.60,
            max_value=0.95,
            value=max(0.60, min(float(settings.get("min_confidence_auto_publish", 0.60)), 0.95)),
            step=0.01,
            key="strategy_min_confidence_slider",
        )
        cap_cols = st.columns(4)
        with cap_cols[0]:
            max_daily = st.number_input(
                "Max daily updates", min_value=0, max_value=10,
                value=int(settings.get("max_daily_minor_publishes", 3)),
                key="strategy_daily_cap",
            )
        with cap_cols[1]:
            max_weekly = st.number_input(
                "Max weekly updates", min_value=0, max_value=20,
                value=int(settings.get("max_weekly_publishes", 5)),
                key="strategy_weekly_cap",
            )
        with cap_cols[2]:
            max_monthly = st.number_input(
                "Max monthly updates", min_value=0, max_value=50,
                value=int(settings.get("max_monthly_publishes", 10)),
                key="strategy_monthly_cap",
            )
        with cap_cols[3]:
            max_review = st.number_input(
                "Max review candidates/run", min_value=0, max_value=10,
                value=int(settings.get("max_metadata_reviews_per_run", 3)),
                key="strategy_review_cap",
            )

        st.divider()
        st.markdown("### Channel Strategist AI routing")
        st.markdown("**Primary:** Gemini 3.8 Flash (medium reasoning daily; high reasoning weekly/monthly)")
        st.markdown(
            "**Gemini fallbacks:** Gemini 3.7 Flash → Gemini 3.5 Flash-Lite"
        )
        st.markdown(
            "**Final provider fallback:** Groq GPT-OSS 120B → GPT-OSS 20B (daily budget applies)"
        )
        st.caption(
            "Gemini remains primary. Recoverable model/service/quota failures advance through the "
            "configured Gemini chain and then the Groq chain, within the shared daily provider budgets. "
            "The Groq stage requires the GROQ_API_KEY GitHub Actions secret. "
            "Responses stream into the run record; the worker waits for a terminal stop marker and valid "
            "JSON before any strategy decision can proceed. Partial output is discarded on retries. "
            "Other app tasks keep their own provider-routing settings."
        )

        if st.button("Save strategist settings", key="strategy_save_settings", type="primary"):
            try:
                store.set_strategy_settings({
                    "emergency_pause": emergency_pause,
                    "automation_mode": selected_mode,
                    "min_confidence_auto_publish": min_confidence,
                    "max_daily_minor_publishes": max_daily,
                    "max_weekly_publishes": max_weekly,
                    "max_monthly_publishes": max_monthly,
                    "max_metadata_reviews_per_run": max_review,
                })
                _invalidate_activity_cache(store)
                st.success("Strategist settings saved.")
                st.rerun()
            except Exception as error:
                st.error(f"Could not save strategist settings: {error}")
