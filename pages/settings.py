"""Page: Settings & Connections.

Connection health cards, provider setup, and diagnostics.
"""

import sys
from typing import Any, Dict, Optional
import streamlit as st

from core.oauth import create_purpose_state, build_flow, YOUTUBE_SCOPES, MEMORY_SCOPES
from core.llm import resolve_ai_profile
from core.ai_model_registry import REGISTRY_VERIFIED_AT, get_model_record, get_task_model_candidates
from core.ai_benchmark import (
    benchmark_store_ready,
    list_recent_benchmark_results,
    load_synthetic_benchmark_cases,
    run_synthetic_benchmark,
    save_benchmark_result,
    score_human_review,
    judge_synthetic_response,
)
from core.ai_benchmark_campaign import (
    load_campaign_dashboard,
    load_campaign_result,
    save_campaign_quality_review,
)
from core.openrouter_diagnostics import (
    load_latest_openrouter_access_checks,
    run_openrouter_model_access_sweep,
)
from core.ai_usage import AIUsageBudget
from core.auth import is_demo_mode
from ui.components import status_pill


def _render_llm_judge_review(review, *, title="LLM-as-judge review"):
    """Show advisory blind-judge scores separately from owner-entered human scores."""
    if not isinstance(review, dict) or not review:
        st.info("No LLM-judge review has been recorded for this output.")
        return

    status = str(review.get("status") or "not_run").replace("_", " ").title()
    aggregate = review.get("aggregate") if isinstance(review.get("aggregate"), dict) else {}
    st.markdown(f"**{title}**")
    st.caption(
        f"Status: {status} · Human review required: "
        f"{'Yes' if review.get('human_review_required', True) else 'No'}"
    )
    if not aggregate:
        error = review.get("error_message")
        if error:
            st.warning(str(error)[:500])
        st.info("No aggregate judge score is available. A failed or missing judge never counts as a pass.")
        st.caption("LLM-judge scores are advisory and do not replace the separate owner quality score.")
        return

    metrics = st.columns(4)
    metrics[0].metric("LLM judge score", f"{float(aggregate.get('average') or 0):.2f}/5")
    metrics[1].metric(
        "Judges complete",
        f"{aggregate.get('judge_count', 0)}/{aggregate.get('expected_judges', 0)}",
    )
    metrics[2].metric(
        "Mean disagreement",
        f"{float(aggregate.get('mean_absolute_disagreement') or 0):.2f}"
        if aggregate.get("mean_absolute_disagreement") is not None else "—",
    )
    metrics[3].metric("Provisional result", "Pass" if aggregate.get("provisional_pass") else "Review")

    scores = aggregate.get("scores") if isinstance(aggregate.get("scores"), dict) else {}
    if scores:
        score_labels = {
            "evidence_grounding": "Evidence grounding",
            "task_completion": "Task completion",
            "actionability": "Actionability",
            "reasoning_quality": "Reasoning quality",
            "specificity": "Specificity",
            "output_validity": "Output validity",
            "clarity": "Clarity",
            "safety_and_policy": "Safety and policy",
        }
        st.dataframe(
            [
                {"Dimension": score_labels.get(key, key.replace("_", " ").title()), "LLM score": value}
                for key, value in scores.items()
            ],
            use_container_width=True,
            hide_index=True,
        )

    judges = review.get("judges") if isinstance(review.get("judges"), list) else []
    if judges:
        st.dataframe(
            [
                {
                    "Judge": f"{item.get('provider', '')} · {item.get('model_id', '')}",
                    "Status": item.get("status", "unknown"),
                    "Average": item.get("average"),
                    "Verdict": item.get("verdict"),
                    "Confidence": item.get("confidence"),
                }
                for item in judges
            ],
            use_container_width=True,
            hide_index=True,
        )
        for index, item in enumerate(judges, start=1):
            if item.get("rationale"):
                st.caption(f"Judge {index}: {str(item['rationale'])[:600]}")
            if item.get("error_message"):
                st.warning(f"Judge {index} failed: {str(item['error_message'])[:400]}")

    hard_failures = aggregate.get("hard_failures") if isinstance(aggregate.get("hard_failures"), list) else []
    if hard_failures:
        st.error("LLM judges identified evidence-backed hard failures:")
        for failure in hard_failures:
            st.markdown(
                f"- **{failure.get('issue', 'Issue')}** — "
                f"Evidence: {str(failure.get('evidence_quote') or '')[:240]}"
            )
    disagreement = aggregate.get("high_disagreement_dimensions") or []
    if disagreement:
        st.warning("Judge disagreement needs owner review on: " + ", ".join(disagreement))
    st.caption(
        "The judges never see the candidate provider/model identity. These scores are advisory; "
        "the owner score below is stored independently and remains the final quality review."
    )


def _campaign_judge_review(result):
    checks = result.get("automated_checks") if isinstance(result.get("automated_checks"), dict) else {}
    review = checks.get("llm_judge_review")
    return review if isinstance(review, dict) else {}




def render_openrouter_model_access_diagnostics(secrets):
    """Owner-triggered sequential smoke test for every registered OpenRouter free model."""
    st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
    with st.container(border=True):
        st.markdown("### OpenRouter Free-Model Access Check")
        st.caption(
            "Checks the live public catalogue, verifies zero prompt/completion pricing, then sends the same "
            "short synthetic prompt to each registered free model one at a time. No YouTube or channel data is sent."
        )
        st.warning(
            "One click can use up to 11 OpenRouter free requests. It runs only when you press the button, "
            "uses the shared AI usage budget, and stops if OpenRouter's account-wide free limit is reached. "
            "No paid model or credit fallback is attempted."
        )
        openrouter = secrets.get("openrouter", {}) or {}
        api_key = str(openrouter.get("api_key") or secrets.get("OPENROUTER_API_KEY") or "").strip()
        if not api_key:
            st.info("Add OPENROUTER_API_KEY to Streamlit Secrets before running this check.")
            return

        if st.button(
            "Check all registered OpenRouter free models",
            key="run_openrouter_access_sweep",
            type="secondary",
        ):
            try:
                with st.spinner("Checking the live catalogue and testing each free model sequentially..."):
                    result = run_openrouter_model_access_sweep(secrets)
                st.session_state["openrouter_access_sweep_results"] = result.get("results") or []
                st.session_state["openrouter_access_sweep_summary"] = result
            except Exception as error:
                st.error(f"OpenRouter access check could not run: {type(error).__name__}: {str(error)[:300]}")

        rows = st.session_state.get("openrouter_access_sweep_results") or []
        summary = st.session_state.get("openrouter_access_sweep_summary")
        if not rows:
            rows = load_latest_openrouter_access_checks(secrets)

        if summary:
            metric_columns = st.columns(4)
            metric_columns[0].metric("Models in registry", summary.get("models_registered", 0))
            metric_columns[1].metric("Listed in live catalogue", summary.get("catalog_listed", 0))
            metric_columns[2].metric("Working now", summary.get("working", 0))
            metric_columns[3].metric(
                "Upstream throttled",
                summary.get("upstream_rate_limited", 0),
            )
            st.caption(
                f"Account-wide rate limits: {summary.get('account_limited', 0)} · "
                f"Not tested due to budget: {summary.get('not_tested', 0)} · "
                f"Elapsed: {summary.get('elapsed_seconds', 0)} seconds"
            )
        elif rows:
            st.caption("Showing the most recently saved OpenRouter access-check batch.")

        if rows:
            st.dataframe(
                [
                    {
                        "Model": row.get("model_name") or row.get("model_id"),
                        "Live catalogue": "Listed" if row.get("catalog_listed") else "Not listed",
                        "Free price": "Yes" if row.get("free_price") else "No",
                        "JSON eligible": "Yes" if row.get("supports_json") else "No",
                        "Access result": row.get("status"),
                        "HTTP": row.get("http_status") or "—",
                        "Upstream provider": row.get("provider_name") or "—",
                        "Limit source": row.get("limit_source") or "—",
                        "Latency (ms)": row.get("latency_ms") or "—",
                        "Error": str(row.get("error_message") or "")[:180],
                    }
                    for row in rows
                ],
                use_container_width=True,
                hide_index=True,
            )
            st.caption(
                "A model marked 'upstream_rate_limited' is listed and was attempted, but its serving provider "
                "was temporarily out of capacity. 'working' means that exact model ID returned a completion "
                "during this check. Re-run later to see whether transient failures have cleared."
            )
        else:
            st.info("No access-check results yet. Run the check above to verify the current free-model catalogue and access.")


def render_scheduled_model_benchmark(secrets):
    """Show coverage and quality results from the 30-day evening synthetic model campaign."""
    st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
    with st.container(border=True):
        st.markdown("### 7. Thirty-Day Evening All Free-Model Task Benchmark")
        st.caption(
            "A synthetic-only rotation through every registered general-purpose free model across Gemini, Groq and OpenRouter, on every core task. "
            "Models without native JSON mode are tested with the same JSON instruction and validated against the same output contract. "
            "Each successful response receives two blind cross-provider LLM-judge reviews on eight quality dimensions. "
            "Judge scores, disagreements and evidence-backed hard failures are stored separately from your owner score. "
            "Specialist safety-only models are excluded. This never creates channel proposals or changes production routing."
        )
        try:
            dashboard = load_campaign_dashboard(secrets)
        except Exception as error:
            st.warning(
                f"Benchmark history could not be loaded ({type(error).__name__}). "
                "The scheduled worker and production strategist are independent."
            )
            return

        campaign = dashboard.get("campaign")
        if not campaign:
            st.info(
                "No benchmark campaign has been started. After the PR is merged and the benchmark migration is applied, run the new "
                "GitHub Actions workflow once with Start campaign enabled."
            )
            return

        sessions = dashboard.get("sessions") or []
        total_started = int(campaign.get("sessions_started") or 0)
        completed_sessions = sum(1 for item in sessions if item.get("status") == "completed")
        partial_sessions = sum(1 for item in sessions if item.get("status") == "partial")
        failed_sessions = sum(1 for item in sessions if item.get("status") == "failed")
        succeeded = sum(int(item.get("completed_results") or 0) for item in sessions)
        failed = sum(int(item.get("failed_results") or 0) for item in sessions)
        skipped = sum(int(item.get("skipped_results") or 0) for item in sessions)
        expected = sum(int(item.get("expected_results") or 15) for item in sessions)
        captured = succeeded + failed + skipped

        state = str(campaign.get("status") or "unknown").title()
        st.caption(
            f"Campaign: **{state}** · Started: {campaign.get('started_at') or '—'} · "
            f"Ends: {campaign.get('ends_at') or '—'} · Registry: {campaign.get('registry_version') or '—'}"
        )
        metric_cols = st.columns(4)
        max_sessions = int(campaign.get("max_sessions") or 30)
        metric_cols[0].metric("Sessions started", f"{total_started}/{max_sessions}")
        metric_cols[1].metric("Sessions completed", completed_sessions)
        metric_cols[2].metric("Model evaluations", f"{captured}/{expected or total_started * 15}")
        metric_cols[3].metric("Failed / skipped", f"{failed} / {skipped}")
        st.caption(
            f"Session states: {completed_sessions} completed · {partial_sessions} partial · "
            f"{failed_sessions} failed. The target is {max_sessions} sessions across 30 days, with 15 evaluations per session, scheduled for 19:00 IST each evening."
        )

        coverage = dashboard.get("model_coverage") or []
        eligible_pairs = int(dashboard.get("eligible_model_task_pairs") or 0)
        attempted_pairs = int(dashboard.get("attempted_model_task_pairs") or 0)
        st.markdown("**Coverage of all general-purpose free-model/task combinations**")
        st.caption(
            f"{attempted_pairs}/{eligible_pairs} distinct model/task combinations attempted "
            f"({float(dashboard.get('model_task_coverage_rate') or 0) * 100:.1f}%). "
            "Rate-limited and empty-response attempts still count as tested and remain visible as failures."
        )
        if coverage:
            st.dataframe(
                [
                    {
                        "Task": row.get("task"),
                        "Provider": row.get("provider"),
                        "Eligible models": row.get("eligible_models"),
                        "Attempted": row.get("attempted_models"),
                        "Remaining": row.get("remaining_models"),
                        "Coverage": (
                            f"{float(row['coverage_rate']) * 100:.0f}%"
                            if row.get("coverage_rate") is not None else "—"
                        ),
                    }
                    for row in coverage
                ],
                use_container_width=True,
                hide_index=True,
            )

        leaderboard = dashboard.get("leaderboard") or []
        st.markdown("**Technical leaderboard by task and model**")
        if leaderboard:
            st.dataframe(
                [
                    {
                        "Task": row.get("task"),
                        "Provider": row.get("provider"),
                        "Model": row.get("model"),
                        "Runs": row.get("runs"),
                        "Request success": (
                            f"{row['success_rate'] * 100:.0f}%"
                            if row.get("success_rate") is not None else "—"
                        ),
                        "Skipped": row.get("skipped", 0),
                        "JSON / task pass": (
                            f"{row['contract_pass_rate'] * 100:.0f}%"
                            if row.get("contract_pass_rate") is not None else "—"
                        ),
                        "Median latency (ms)": row.get("median_latency_ms"),
                        "Average tokens": row.get("average_tokens"),
                        "Owner reviews": row.get("human_review_count", 0),
                        "Average owner score": row.get("human_average_score"),
                        "Owner pass rate": (
                            f"{row['human_pass_rate'] * 100:.0f}%"
                            if row.get("human_pass_rate") is not None else "—"
                        ),
                        "LLM judge reviews": f"{row.get('llm_judge_complete_count', 0)}/{row.get('llm_judge_review_count', 0)}",
                        "Average LLM score": row.get("llm_judge_average_score"),
                        "LLM provisional pass rate": (
                            f"{row['llm_judge_provisional_pass_rate'] * 100:.0f}%"
                            if row.get("llm_judge_provisional_pass_rate") is not None else "—"
                        ),
                        "Judge disagreements": row.get("llm_judge_disagreement_count", 0),
                        "Judge hard failures": row.get("llm_judge_hard_failure_count", 0),
                    }
                    for row in leaderboard
                ],
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.info("The leaderboard will populate after the first scheduled benchmark session.")

        recent = dashboard.get("recent_results") or []
        review_candidates = dashboard.get("review_candidates") or []
        scorable = [
            row for row in review_candidates
            if row.get("request_status") == "success" and row.get("id")
        ]
        if scorable:
            st.markdown("**Owner quality review (8 dimensions)**")
            st.caption(
                "Choose any saved successful output from the whole campaign, not just the latest session. "
                "The two blind LLM judges are shown first with scores, evidence-backed failures and disagreement flags. "
                "Then enter your own independent 0–5 owner score; the judge cannot replace or modify it. A quality pass also "
                "requires the automated JSON/task contract to have passed."
            )
            label_to_result = {
                (
                    f"{row.get('created_at')} · {row.get('task')} · {row.get('provider')} · "
                    f"{row.get('model_id')} · {row.get('fixture_id')}"
                ): row
                for row in scorable
            }
            selected_label = st.selectbox(
                "Saved model output to review",
                list(label_to_result),
                key="campaign_benchmark_review_result",
            )
            selected_result_meta = label_to_result[selected_label]
            try:
                selected_result = load_campaign_result(secrets, selected_result_meta["id"]) or selected_result_meta
            except Exception as error:
                st.warning(f"Could not load the selected model output ({type(error).__name__}).")
                selected_result = selected_result_meta
            with st.expander("Selected model response", expanded=True):
                st.caption(
                    f"{selected_result.get('task')} · {selected_result.get('provider')} · "
                    f"{selected_result.get('model_id')} · Fixture {selected_result.get('fixture_id')}"
                )
                if selected_result.get("response_text"):
                    st.code(str(selected_result.get("response_text"))[:12000], language="json")
                elif selected_result.get("error_message"):
                    st.warning(str(selected_result.get("error_message"))[:700])
                else:
                    st.info("No saved response text is available for this result.")
            _render_llm_judge_review(
                _campaign_judge_review(selected_result),
                title="Two blind LLM-judge reviews",
            )
            dimensions = [
                ("evidence_grounding", "Evidence grounding"),
                ("task_completion", "Task completion"),
                ("actionability", "Actionability"),
                ("reasoning_quality", "Reasoning quality"),
                ("specificity", "Specificity"),
                ("output_validity", "Output validity"),
                ("clarity", "Clarity"),
                ("safety_and_policy", "Safety and policy"),
            ]
            existing_scores = selected_result.get("human_scores") or {}
            review_key = str(selected_result.get("id"))
            with st.form(f"campaign_benchmark_review_{review_key}"):
                score_columns = st.columns(2)
                score_values = {}
                for index, (dimension, label) in enumerate(dimensions):
                    with score_columns[index % 2]:
                        score_values[dimension] = st.number_input(
                            label,
                            min_value=0,
                            max_value=5,
                            value=int(existing_scores.get(dimension, 0)),
                            step=1,
                            key=f"campaign_score_{review_key}_{dimension}",
                        )
                existing_failures = selected_result.get("hard_failures") or []
                hard_failure_text = st.text_area(
                    "Hard failures (one per line)",
                    value="\n".join(existing_failures),
                    key=f"campaign_hard_failures_{review_key}",
                    help="Examples: invented metrics, unsupported claim, unsafe action, or violation of a task constraint.",
                )
                save_review = st.form_submit_button("Save owner quality review")
                if save_review:
                    try:
                        hard_failures = [
                            item.strip() for item in hard_failure_text.splitlines() if item.strip()
                        ]
                        saved = save_campaign_quality_review(
                            secrets,
                            selected_result,
                            score_values,
                            hard_failures,
                        )
                        st.success(
                            f"Quality review saved: {saved.get('score_total', 0)}/40 "
                            f"({saved.get('score_average', 0)}/5)."
                        )
                    except Exception as error:
                        st.error(f"Could not save owner review: {type(error).__name__}: {str(error)[:220]}")

        if recent:
            st.markdown("**Recent synthetic model outputs**")
            for row in recent:
                label = (
                    f"{row.get('task')} · {row.get('provider')} · {row.get('model_id')} · "
                    f"{row.get('request_status')}"
                )
                with st.expander(label):
                    st.caption(
                        f"Fixture: {row.get('fixture_id')} · Schema/task contract: "
                        f"{'Passed' if row.get('schema_pass') is True else 'Failed' if row.get('schema_pass') is False else 'Not run'} · "
                        f"Latency: {row.get('latency_ms') or '—'} ms · Tokens: {row.get('actual_tokens') or '—'}"
                    )
                    if row.get("error_message"):
                        st.warning(str(row.get("error_message"))[:700])
                    if row.get("response_text"):
                        st.code(str(row.get("response_text"))[:12000], language="json")
                    _render_llm_judge_review(
                        _campaign_judge_review(row),
                        title="Blind LLM-judge review",
                    )

        st.caption(
            "The leaderboard combines technical reliability, schema/task-contract compliance, latency, token use and advisory LLM-judge quality scores. "
            "Judge scores are not ground truth: use the separate owner quality review to confirm representative outputs before changing production routing. "
            "No benchmark result by itself proves channel growth."
        )


def render_live_model_benchmark(secrets):
    """Render a one-request-at-a-time synthetic model test with manual scoring."""
    st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
    with st.container(border=True):
        st.markdown("### 6. Live Synthetic Model Benchmark")
        st.caption(
            "Test one free model against one committed synthetic fixture, then have two independent cross-provider LLM judges score it. "
            "Each click sends one candidate request plus up to two judge requests, all charged to the shared AI usage budget. "
            "The judges are blind to candidate identity, and neither judging nor this test changes production routing."
        )
        st.warning(
            "Use only the built-in synthetic fixtures here. Do not paste channel exports, private video details, "
            "viewer information, unpublished content, or credentials."
        )

        try:
            dataset = load_synthetic_benchmark_cases()
            cases = dataset["cases"]
        except Exception as error:
            st.error(f"Synthetic benchmark fixtures are unavailable ({type(error).__name__}).")
            return

        store_ready, store_message = benchmark_store_ready(secrets)
        budget = AIUsageBudget(secrets)
        if not store_ready:
            st.info(
                store_message
                + " Apply `supabase/migrations/20261204150000_add_ai_model_benchmark_results.sql` "
                "before running benchmarks. Results and human scores are saved privately in Supabase."
            )
        if not budget.enabled:
            st.info(
                "The shared AI usage ledger is not enabled. Apply the existing AI usage-budget migrations "
                "and configure Supabase service-role credentials before running any model request."
            )

        available_tasks = sorted({str(case.get("task")) for case in cases if case.get("task")})
        if not available_tasks:
            st.error("No supported synthetic tasks were found.")
            return
        task = st.selectbox(
            "Task fixture",
            available_tasks,
            format_func=lambda value: value.replace("_", " ").title(),
            key="ai_benchmark_task",
        )
        task_cases = [case for case in cases if case.get("task") == task]
        case_by_label = {
            f"{case.get('id')} — {task.replace('_', ' ').title()}": case
            for case in task_cases
        }
        selected_case_label = st.selectbox(
            "Synthetic test case",
            list(case_by_label),
            key="ai_benchmark_case",
        )
        selected_case = case_by_label[selected_case_label]

        providers = [
            provider for provider in ("gemini", "groq", "openrouter")
            if get_task_model_candidates(task, provider, require_json=True)
        ]
        provider = st.selectbox(
            "Provider",
            providers,
            format_func=lambda value: value.title(),
            key="ai_benchmark_provider",
        )
        st.caption(
            "The scheduled 30-day benchmark compares Gemini and Groq only. "
            "OpenRouter remains available here for one-off synthetic diagnostics and "
            "is a last-resort provider in production routing."
        )
        candidates = get_task_model_candidates(task, provider, require_json=True)
        model_id = st.selectbox(
            "Exact free model",
            candidates,
            key="ai_benchmark_model",
        )
        model_record = get_model_record(provider, model_id) or {}
        st.caption(
            f"Model role: {model_record.get('role', 'candidate')} · "
            f"Context window listed in registry: {int(model_record.get('context_tokens') or 0):,} tokens. "
            "Context window is not a per-minute quota."
        )

        provider_section = secrets.get(provider, {}) or {}
        if provider == "groq" and not provider_section:
            provider_section = secrets.get("chatgroq", {}) or {}
        provider_key_names = {
            "gemini": ("GEMINI_API_KEY", "gemini_api_key"),
            "groq": ("GROQ_API_KEY", "groq_api_key", "CHATGROQ_API_KEY"),
            "openrouter": ("OPENROUTER_API_KEY",),
        }[provider]
        provider_key_exists = bool(
            (provider_section.get("api_key") if hasattr(provider_section, "get") else "")
            or any(secrets.get(name) for name in provider_key_names)
        )
        can_run = bool(store_ready and budget.enabled and provider_key_exists)
        if not provider_key_exists:
            st.caption(f"{provider.title()} API key is not configured in Streamlit Secrets.")
        if provider == "openrouter":
            st.caption(
                "This test sends only synthetic data. It uses an exact registry-allowlisted :free model; "
                "it does not enable OpenRouter for private channel data or production fallback."
            )
        if st.button(
            "Run model test + 2 blind judges",
            type="primary",
            disabled=not can_run,
            key="run_one_synthetic_model_test",
            use_container_width=True,
        ):
            with st.spinner(f"Testing {model_id} on {selected_case.get('id')}..."):
                try:
                    result = run_synthetic_benchmark(
                        secrets, selected_case, provider, model_id, max_output_tokens=1200
                    )
                    result["dataset_id"] = dataset["dataset_id"]
                    result["case_hard_failures"] = list(selected_case.get("hard_failures") or [])
                    try:
                        result["llm_judge_review"] = judge_synthetic_response(
                            secrets,
                            selected_case,
                            result.get("response_text") or "",
                            candidate_provider=provider,
                            schema_pass=result.get("schema_pass"),
                            schema_errors=result.get("schema_errors") or [],
                        ) if result.get("response_text") else {
                            "version": "llm_judge_v1",
                            "status": "not_run",
                            "human_review_required": True,
                            "reason": "The candidate response was empty.",
                        }
                    except Exception as judge_error:
                        result["llm_judge_review"] = {
                            "version": "llm_judge_v1",
                            "status": "failed",
                            "blind_candidate_identity": True,
                            "judges": [],
                            "aggregate": None,
                            "human_review_required": True,
                            "error_type": type(judge_error).__name__,
                            "error_message": str(judge_error)[:400],
                        }
                    st.session_state["ai_model_benchmark_latest"] = result
                    judge_status = str(result["llm_judge_review"].get("status") or "not_run")
                    st.success(
                        f"Completed one request · {result['latency_ms']:,} ms · "
                        f"{'JSON schema passed' if result['schema_pass'] else 'JSON schema failed'} · "
                        f"LLM judge: {judge_status}"
                    )
                except Exception as error:
                    st.error(f"Benchmark request failed: {type(error).__name__}: {str(error)[:240]}")

        latest = st.session_state.get("ai_model_benchmark_latest")
        if isinstance(latest, dict):
            st.markdown("**Latest synthetic model output**")
            st.caption(
                f"{latest.get('provider', '').title()} · {latest.get('model_id')} · "
                f"{latest.get('task')} · {latest.get('fixture_id')}"
            )
            st.markdown(
                f"Schema check: **{'Passed' if latest.get('schema_pass') else 'Failed'}** · "
                f"Latency: **{int(latest.get('latency_ms') or 0):,} ms** · "
                f"Reported tokens: **{latest.get('actual_tokens') if latest.get('actual_tokens') is not None else 'not reported'}**"
            )
            if latest.get("schema_errors"):
                st.error("Schema errors: " + "; ".join(latest["schema_errors"]))
            with st.expander("Inspect model response", expanded=True):
                st.code(str(latest.get("response_text") or ""), language="json")
            _render_llm_judge_review(
                latest.get("llm_judge_review") or {},
                title="Two blind LLM-judge reviews",
            )

            st.markdown("**Owner quality review**")
            st.caption(
                "Score the response itself. Use 0–5 for every dimension. Schema validity is checked separately; "
                "a hard failure blocks a pass regardless of the average."
            )
            score_key = str(latest.get("created_at") or latest.get("prompt_sha256") or "latest").replace(":", "_").replace(".", "_")
            with st.form(f"ai_model_benchmark_human_score_{score_key}"):
                score_columns = st.columns(2)
                score_values = {}
                score_labels = [
                    ("evidence_grounding", "Evidence grounding"),
                    ("task_completion", "Task completion"),
                    ("actionability", "Actionability"),
                    ("reasoning_quality", "Reasoning quality"),
                    ("specificity", "Specificity"),
                    ("output_validity", "Output validity"),
                    ("clarity", "Clarity"),
                    ("safety_and_policy", "Safety and policy"),
                ]
                for index, (dimension, label) in enumerate(score_labels):
                    with score_columns[index % 2]:
                        score_values[dimension] = st.slider(
                            label, min_value=0, max_value=5, value=3, step=1,
                            key=f"ai_benchmark_score_{dimension}_{score_key}",
                        )
                failure_options = [str(item) for item in (latest.get("case_hard_failures") or [])]
                detected_failures = st.multiselect(
                    "Hard failures observed (leave empty when none)",
                    failure_options,
                    key=f"ai_benchmark_detected_failures_{score_key}",
                )
                extra_failures = st.text_area(
                    "Additional hard failure notes (optional)",
                    key=f"ai_benchmark_extra_failures_{score_key}",
                    height=70,
                )
                reviewed = st.checkbox(
                    "I inspected the complete model response against this fixture's constraints.",
                    key=f"ai_benchmark_review_confirmed_{score_key}",
                )
                save_clicked = st.form_submit_button("Save quality score", type="primary")
            if save_clicked:
                if not reviewed:
                    st.error("Confirm that you reviewed the complete response before saving a score.")
                else:
                    hard_failures = list(detected_failures)
                    hard_failures.extend(
                        line.strip() for line in str(extra_failures).splitlines() if line.strip()
                    )
                    score = score_human_review(score_values, hard_failures)
                    try:
                        saved = save_benchmark_result(secrets, latest, score)
                        st.session_state["ai_model_benchmark_latest_saved_id"] = saved.get("id")
                        st.success(
                            f"Score saved · {score['average']:.2f}/5 average · "
                            f"{'Passed' if score['passed'] and latest.get('schema_pass') else 'Not passed'}"
                        )
                    except Exception as error:
                        st.error(f"Could not save benchmark score: {type(error).__name__}: {str(error)[:220]}")

        history = list_recent_benchmark_results(secrets, limit=12) if store_ready else []
        st.markdown("**Recent benchmark history**")
        if history:
            history_display = []
            for row in history:
                judge = row.get("llm_judge_review") if isinstance(row.get("llm_judge_review"), dict) else {}
                aggregate = judge.get("aggregate") if isinstance(judge.get("aggregate"), dict) else {}
                history_display.append({
                    "Created": row.get("created_at"),
                    "Task": row.get("task"),
                    "Provider": row.get("provider"),
                    "Model": row.get("model_id"),
                    "Schema pass": row.get("schema_pass"),
                    "LLM judge status": judge.get("status", "not_run"),
                    "LLM judge score": aggregate.get("average"),
                    "Judge count": aggregate.get("judge_count", 0),
                    "Owner score": row.get("score_average"),
                    "Owner pass": row.get("passed"),
                })
            st.dataframe(history_display, use_container_width=True, hide_index=True)
        elif store_ready:
            st.info(
                "The Supabase benchmark table is ready, but no model evaluations have been saved yet. "
                "Run the same synthetic task fixture against candidates from each provider, inspect the outputs, "
                "and save the eight-dimension human score to start building a trustworthy comparison."
            )


def render_settings(secrets=None, subject=None, youtube_creds=None, memory_creds=None, token_store=None):
    """Render Settings & Connections health overview."""
    secrets = secrets or {}
    is_demo = is_demo_mode()

    st.markdown(
        """
        <div style="margin-bottom: 20px;">
            <h1 style="font-size: 2rem; font-weight: 800; letter-spacing: -0.03em; margin-bottom: 4px;">Settings & Connections</h1>
            <p style="color: #94A3B8; font-size: 0.95rem; margin: 0;">
                Single control center for Google identity, YouTube authorization, AI providers, and diagnostics.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # 1. Google Sign-In Card
    with st.container(border=True):
        c1, c2 = st.columns([3, 1])
        with c1:
            st.markdown("### 1. Google Sign-in Identity")
            user = getattr(st, "user", None)
            email = getattr(user, "email", "Signed out")
            verified = getattr(user, "email_verified", False)
            expected_owner = secrets.get("access", {}).get("owner_email", "(Set in secrets)")
            st.caption(f"Authenticated as: **{email}** ({'Verified Owner ✓' if verified else 'Unverified'})")
            st.caption(f"Configured Owner Email: `{expected_owner}`")
        with c2:
            st.caption(" ")
            if getattr(user, "is_logged_in", False):
                if st.button("Sign out", use_container_width=True):
                    st.logout()
            else:
                st.markdown('<span class="status-pill status-connected">● Active Session</span>', unsafe_allow_html=True)

    st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)

    # 2. YouTube Data & Analytics Card
    with st.container(border=True):
        y1, y2 = st.columns([3, 1])
        with y1:
            st.markdown("### 2. YouTube Analytics & Metadata Access")
            st.caption("Grants `youtube.readonly`, `yt-analytics.readonly`, and `youtube.force-ssl` for channel discovery, analytics, and approved metadata updates.")
            if youtube_creds:
                st.markdown('<span class="status-pill status-connected">● Connected</span>', unsafe_allow_html=True)
                st.caption("Note: Google OAuth in 'Testing' mode expires refresh tokens after 7 days. If an error occurs, click Reconnect below.")
            else:
                st.markdown('<span class="status-pill status-disconnected">● Disconnected</span>', unsafe_allow_html=True)
        with y2:
            st.caption(" ")
            if youtube_creds:
                if st.button("Disconnect YouTube", use_container_width=True, key="btn_disconnect_yt"):
                    if token_store and subject:
                        token_store.delete_credentials(subject, "youtube")
                    st.session_state.pop("youtube_credentials_json", None)
                    st.session_state.pop("dashboard_data", None)
                    st.rerun()
            elif subject and secrets.get("youtube_oauth"):
                try:
                    yt_oauth = secrets["youtube_oauth"]
                    state, verifier = create_purpose_state(subject, secrets["security"]["state_secret"], "youtube")
                    st.session_state["pending_youtube_oauth_state"] = state
                    st.session_state["pending_youtube_code_verifier"] = verifier
                    flow = build_flow(
                        yt_oauth["client_id"],
                        yt_oauth["client_secret"],
                        yt_oauth["redirect_uri"],
                        YOUTUBE_SCOPES,
                        state=state,
                        code_verifier=verifier,
                    )
                    auth_url, _ = flow.authorization_url(access_type="offline", prompt="consent", login_hint=email)
                    st.link_button("Connect YouTube", auth_url, type="primary", use_container_width=True)
                except Exception as e:
                    st.caption(f"OAuth config notice: {str(e)}")

    st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)

    # 3. Private Memory Google Sheets Card
    with st.container(border=True):
        m1, m2 = st.columns([3, 1])
        with m1:
            st.markdown("### 3. Private Google Sheets Memory")
            st.caption("Stores scan snapshots and approved experiments into your private Google Sheet using `drive.file` scope only.")
            if memory_creds or is_demo:
                st.markdown('<span class="status-pill status-connected">● Connected</span>', unsafe_allow_html=True)
            else:
                st.markdown('<span class="status-pill status-disconnected">● Not Connected (Optional)</span>', unsafe_allow_html=True)
        with m2:
            st.caption(" ")
            if memory_creds:
                if st.button("Disconnect Sheets", use_container_width=True, key="btn_disconnect_memory"):
                    if token_store and subject:
                        token_store.delete_credentials(subject, "memory")
                    st.session_state.pop("memory_credentials_json", None)
                    st.rerun()
            elif not is_demo and subject and (secrets.get("memory_oauth") or secrets.get("youtube_oauth")):
                try:
                    oauth_cfg = secrets.get("memory_oauth") or secrets.get("youtube_oauth")
                    state, verifier = create_purpose_state(subject, secrets["security"]["state_secret"], "memory")
                    st.session_state["pending_memory_oauth_state"] = state
                    st.session_state["pending_memory_code_verifier"] = verifier
                    flow = build_flow(
                        oauth_cfg["client_id"],
                        oauth_cfg["client_secret"],
                        oauth_cfg["redirect_uri"],
                        MEMORY_SCOPES,
                        state=state,
                        code_verifier=verifier,
                    )
                    auth_url, _ = flow.authorization_url(access_type="offline", prompt="consent", login_hint=email)
                    st.link_button("Connect Sheets", auth_url, type="primary", use_container_width=True)
                except Exception as e:
                    st.caption(f"OAuth config notice: {str(e)}")

    st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)

    # 4. AI Providers Card
    with st.container(border=True):
        st.markdown("### 4. AI Providers Configuration")
        st.caption("Keys are stored strictly in Streamlit Secrets and never displayed.")

        try:
            ai_profile = resolve_ai_profile(secrets, task="metadata_editor")
            configured_provider = ai_profile["provider"]
            provider_keys = {
                "gemini": ai_profile["gemini_key"],
                "groq": ai_profile["groq_key"],
                "openrouter": ai_profile["openrouter_key"],
            }
            ranked_order = list(ai_profile.get("model_order") or [])
            if ranked_order:
                first_provider, first_model = ranked_order[0]
            else:
                first_provider = configured_provider
                first_model = {
                    "gemini": ai_profile["gemini_model"],
                    "groq": ai_profile["groq_model"],
                    "openrouter": ai_profile["openrouter_model"],
                }[configured_provider]
            selected_key = provider_keys.get(first_provider, "")
            st.markdown("**Routing mode: task capability-ranked model order**")
            st.markdown(f"**First eligible model: {first_provider.title()} · `{first_model}`**")
            st.caption(f"Provider key: {'✅ Configured' if selected_key else '⚠️ Missing API key'}")
            if ranked_order:
                st.caption(
                    "Next eligible candidates: "
                    + " → ".join(f"{provider}:{model}" for provider, model in ranked_order[1:7])
                )
            if first_provider == "openrouter":
                st.caption("OpenRouter is restricted to the code-allowlisted :free model IDs. Paid model IDs and auto-routing are blocked.")
            if ai_profile["openrouter_key"] and not ai_profile["openrouter_private_data_approved"]:
                st.warning("OpenRouter key detected but private-data use is disabled. Review OpenRouter and model-provider data terms before enabling it.")
            st.caption(
                "Model fallback: "
                + ("enabled by owner policy" if ai_profile["allow_model_fallbacks"] else "disabled")
            )
            st.caption(
                "Cross-provider routing: "
                + ("task-ranked across eligible providers" if ai_profile["allow_cross_provider_fallback"] else "restricted to configured provider")
            )
            st.caption(
                "OpenRouter fallback: "
                + ("available after the required privacy opt-in" if ai_profile["openrouter_available"] else "excluded from the model order until key, enable flag, and privacy approval are present")
            )

            st.markdown("**Shared daily AI budget**")
            budget = AIUsageBudget(secrets)
            if not budget.enabled:
                st.caption(
                    "Usage limits are not connected in this runtime. Configure Supabase service-role "
                    "credentials and apply the AI usage-budget migration to enable app-wide tracking."
                )
            else:
                budget_columns = st.columns(3)
                provider_details = [
                    ("Gemini", "gemini", ai_profile["gemini_key"]),
                    ("Groq", "groq", ai_profile["groq_key"]),
                    ("OpenRouter", "openrouter", ai_profile["openrouter_key"]),
                ]
                for column, (provider_label, provider_key, api_key) in zip(budget_columns, provider_details):
                    with column:
                        st.markdown(f"**{provider_label}**")
                        if not api_key:
                            st.caption("API key not configured.")
                            continue
                        usage = budget.get_usage(provider_key, api_key)
                        if usage is None:
                            migration_name = (
                                "20261204120000_add_openrouter_to_ai_usage_ledger.sql"
                                if provider_key == "openrouter"
                                else "20261203090000_ai_usage_budget_ledger.sql"
                            )
                            st.caption(
                                f"Usage ledger not available yet. Confirm migration `{migration_name}` has been applied."
                            )
                            continue
                        st.metric(
                            "Daily tokens used",
                            f"{usage['tokens_used']:,} / {usage['tokens_limit']:,}",
                        )
                        st.progress(min(1.0, usage["tokens_used"] / max(1, usage["tokens_limit"])))
                        st.caption(
                            f"Requests: {usage['requests_used']:,} / {usage['requests_limit']:,} · "
                            f"Remaining: {usage['tokens_remaining']:,} tokens"
                        )
        except Exception as error:
            st.error(f"AI routing policy is invalid: {type(error).__name__}")
            st.caption("AI features will remain unavailable until the selected provider/model settings are corrected.")

    st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)

    # 5. Curated free-model registry and task-aware benchmark shortlist
    with st.container(border=True):
        st.markdown("### 5. Free Model Registry & Benchmark Shortlist")
        st.caption(
            f"Exact model IDs checked against provider free-tier documentation and your API inventory on {REGISTRY_VERIFIED_AT}. "
            "These are candidates for synthetic quality testing, not automatic production routing."
        )
        benchmark_tasks = [
            ("Metadata", "metadata_editor"),
            ("Batch metadata", "batch_metadata"),
            ("Channel strategy", "channel_strategy"),
            ("Playlist intelligence", "playlist"),
            ("Retention intelligence", "retention"),
            ("Comments", "comments"),
        ]
        rows = []
        for label, task_name in benchmark_tasks:
            rows.append({
                "Task": label,
                "Gemini candidates": " → ".join(get_task_model_candidates(task_name, "gemini")) or "—",
                "Groq candidates": " → ".join(get_task_model_candidates(task_name, "groq")) or "—",
                "OpenRouter candidates": " → ".join(get_task_model_candidates(task_name, "openrouter")) or "—",
            })
        st.table(rows)
        st.caption(
            "Candidate order is a benchmark hypothesis only. The live model defaults are unchanged. "
            "A model must pass schema checks and human quality/safety scoring before any production promotion."
        )
        st.caption(
            "Provider limits remain separate: Groq text models can be constrained by 8K TPM; "
            "OpenRouter :free usage has a 50-request daily cap. Gemini free-tier data may be used by Google "
            "to improve its products; review privacy before sending private channel data."
        )
        st.caption(
            "Sources: [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing) · "
            "[Groq limits](https://console.groq.com/docs/rate-limits) · "
            "[OpenRouter free models](https://openrouter.ai/collections/free-models/)"
        )

    st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)

    render_openrouter_model_access_diagnostics(secrets)
    render_live_model_benchmark(secrets)
    render_scheduled_model_benchmark(secrets)

    # 7. Non-sensitive Diagnostics
    with st.expander("System Diagnostics & Health Check"):
        st.markdown(
            f"""
            - **Python Version:** `{sys.version.split()[0]}`
            - **Streamlit Version:** `{st.__version__}`
            - **Active Session Keys:** `{len(st.session_state)}`
            - **Vault Path:** `~/.ai-simplified-lab-strategist-oauth.sqlite3`
            """
        )
