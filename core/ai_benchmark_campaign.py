"""Scheduled, privacy-safe campaign runner for cross-provider model evaluations."""

from __future__ import annotations

import hashlib
import os
import statistics
import time
from datetime import datetime, timezone
from typing import Any, Mapping

import requests

from core.ai_benchmark import (
    build_benchmark_prompt,
    load_synthetic_benchmark_cases,
    run_synthetic_benchmark,
    judge_synthetic_response,
    score_human_review,
)
from core.ai_model_registry import REGISTRY_VERSION, get_all_free_benchmark_models, get_model_record

CAMPAIGN_TABLE = "ai_model_benchmark_campaigns"
SESSION_TABLE = "ai_model_benchmark_sessions"
RESULT_TABLE = "ai_model_benchmark_batch_results"
PROVIDERS = ("gemini", "groq")
CORE_TASKS = ("metadata_editor", "channel_strategy", "playlist", "retention", "comments")
MAX_SESSIONS = 30
# Per-task budgets avoid truncating longer strategy and retention contracts.
TASK_OUTPUT_TOKEN_BUDGETS = {
    "metadata_editor": 1400,
    "channel_strategy": 3200,
    "playlist": 1800,
    "retention": 3200,
    "comments": 700,
}
DEFAULT_OUTPUT_TOKEN_BUDGET = 1800
# The benchmark is synthetic-only, so longer waits do not expose owner data.
# Strategy and Retention need more reasoning time; the other JSON contracts
# receive a moderate allowance above the former hard-coded 30-second limit.
TASK_TIMEOUT_SECONDS = {
    "metadata_editor": 45,
    "channel_strategy": 60,
    "playlist": 45,
    "retention": 60,
    "comments": 45,
}
DEFAULT_TIMEOUT_SECONDS = 30


def config_from_environment() -> dict[str, Any]:
    """Build the Gemini/Groq-only benchmark configuration and shared budget."""
    return {
        "gemini": {"api_key": os.getenv("GEMINI_API_KEY", "").strip()},
        "groq": {"api_key": os.getenv("GROQ_API_KEY", "").strip()},
        "SUPABASE_URL": os.getenv("SUPABASE_URL", "").strip(),
        "SUPABASE_SERVICE_ROLE_KEY": os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip(),
        "AI_USAGE_BUDGET_ENABLED": os.getenv("AI_USAGE_BUDGET_ENABLED", "true"),
        "AI_USAGE_BUDGET_FAIL_CLOSED": os.getenv("AI_USAGE_BUDGET_FAIL_CLOSED", "true"),
        "AI_USAGE_BUDGET_TIMEZONE": os.getenv("AI_USAGE_BUDGET_TIMEZONE", "Asia/Kolkata"),
    }


def _supabase_context(config: Mapping[str, Any]) -> tuple[str, str]:
    root = dict(config or {})
    supabase = root.get("supabase") if isinstance(root.get("supabase"), Mapping) else {}
    url = str(root.get("SUPABASE_URL") or supabase.get("url") or "").strip().rstrip("/")
    key = str(
        root.get("SUPABASE_SERVICE_ROLE_KEY")
        or supabase.get("service_role_key")
        or supabase.get("service_role")
        or ""
    ).strip()
    if not url or not key:
        raise RuntimeError("Supabase service-role credentials are required for benchmark campaign tracking.")
    return url, key


def _headers(service_key: str, *, prefer: str | None = None) -> dict[str, str]:
    headers = {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    return headers


def _rest_request(
    method: str,
    url: str,
    service_key: str,
    *,
    params: Mapping[str, Any] | None = None,
    payload: Mapping[str, Any] | None = None,
    prefer: str | None = None,
) -> Any:
    response = requests.request(
        method,
        url,
        headers=_headers(service_key, prefer=prefer),
        params=dict(params or {}),
        json=dict(payload) if payload is not None else None,
        timeout=20,
    )
    if response.status_code >= 400:
        detail = (response.text or "")[:500]
        raise RuntimeError(f"Benchmark Supabase request failed (HTTP {response.status_code}): {detail}")
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def _eligible_models_for_task(provider: str, task: str) -> list[str]:
    """Return free models explicitly registered for this task (not every free endpoint)."""
    eligible = []
    for model_id in get_all_free_benchmark_models(provider):
        record = get_model_record(provider, model_id)
        if record and task in (record.get("tasks") or []):
            eligible.append(model_id)
    return eligible


def build_benchmark_plan(dataset: Mapping[str, Any], session_number: int) -> list[dict[str, Any]]:
    """Rotate every free model eligible for each task with a shared fixture."""
    grouped: dict[str, list[dict[str, Any]]] = {task: [] for task in CORE_TASKS}
    for case in dataset.get("cases") or []:
        task = str(case.get("task") or "")
        if task in grouped:
            grouped[task].append(dict(case))

    session_index = max(1, int(session_number)) - 1
    plan: list[dict[str, Any]] = []
    for task in CORE_TASKS:
        cases = sorted(grouped[task], key=lambda item: str(item.get("id") or ""))
        if len(cases) < 5:
            raise ValueError(f"The 30-day benchmark requires five synthetic fixtures for task '{task}'.")
        candidates_by_provider = {
            provider: _eligible_models_for_task(provider, task)
            for provider in PROVIDERS
        }
        max_rotation_length = max((len(items) for items in candidates_by_provider.values()), default=0)
        if max_rotation_length < 1:
            raise ValueError(f"No eligible free JSON model is registered for task '{task}'.")
        # All providers get the same fixture for a given task/session. Change
        # fixtures after one full rotation of the largest provider candidate set.
        variant_index = (session_index // max_rotation_length) % 5
        case = cases[variant_index]
        for provider in PROVIDERS:
            candidates = candidates_by_provider[provider]
            if not candidates:
                raise ValueError(f"No eligible free JSON model is registered for {provider}/{task}.")
            # Stable task/provider offsets avoid privileging a fixed first-choice model.
            offset_seed = hashlib.sha256(f"benchmark-rotation:{task}:{provider}".encode("utf-8")).hexdigest()
            rotation_offset = int(offset_seed[:8], 16) % len(candidates)
            candidate_index = (session_index + rotation_offset) % len(candidates)
            plan.append({
                "task": task,
                "case": case,
                "provider": provider,
                "model_id": candidates[candidate_index],
                "candidate_index": candidate_index,
                "candidate_count": len(candidates),
                "rotation_offset": rotation_offset,
            })
    return plan


def _retry_delay_seconds(error: Exception, attempt_number: int) -> float:
    """Use provider Retry-After when present; otherwise back off without hammering free pools."""
    headers = getattr(error, "response_headers", None)
    if isinstance(headers, Mapping):
        retry_after = headers.get("retry_after") or headers.get("Retry-After")
        try:
            return max(1.0, min(30.0, float(retry_after)))
        except (TypeError, ValueError):
            pass

    message = str(error).casefold()
    if "http 429" in message or "rate-limit" in message or "rate limited" in message:
        return min(20.0, 5.0 * (2 ** attempt_number))
    if any(code in message for code in ("http 500", "http 502", "http 503", "http 504")):
        return min(12.0, 3.0 * (2 ** attempt_number))
    if "empty or invalid completion" in message:
        return 2.0
    return min(8.0, 2.0 * (2 ** attempt_number))


def _run_with_transient_retry(operation, *, max_attempts: int = 3):
    """Retry transient provider/network failures; never retry budget or permanent policy errors.

    Timeouts get one retry because a task-specific provider request can occupy
    30–60 seconds. Rate limits and 5xx responses get up to three attempts with
    bounded backoff.
    """
    attempts = max(1, int(max_attempts))
    for attempt_number in range(attempts):
        try:
            return operation()
        except Exception as error:
            if type(error).__name__ == "AIUsageBudgetError":
                raise
            message = str(error).casefold()
            retryable = any(token in message for token in (
                "http 408", "http 429", "http 500", "http 502", "http 503", "http 504",
                "rate-limited", "rate limited", "temporarily unavailable", "timed out", "timeout",
                "connection reset", "connection aborted", "temporarily overloaded",
                "empty or invalid completion",
            ))
            timeout_error = "timed out" in message or "timeout" in message
            retry_limit = min(attempts, 2) if timeout_error else attempts
            if not retryable or attempt_number + 1 >= retry_limit:
                raise
            time.sleep(_retry_delay_seconds(error, attempt_number))


def _provider_key(config: Mapping[str, Any], provider: str) -> str:
    section = config.get(provider) if isinstance(config.get(provider), Mapping) else {}
    return str(section.get("api_key") or "").strip()


def _redact_error(error: Exception, config: Mapping[str, Any]) -> str:
    message = f"{type(error).__name__}: {str(error)}"
    for provider in PROVIDERS:
        secret = _provider_key(config, provider)
        if secret:
            message = message.replace(secret, "[redacted]")
    return message[:700]


def _record_result(
    url: str,
    service_key: str,
    *,
    campaign_id: str,
    session_id: str,
    case: Mapping[str, Any],
    provider: str,
    model_id: str,
    status: str,
    prompt_sha256: str,
    schema_pass: bool | None = None,
    schema_errors: list[str] | None = None,
    response_text: str = "",
    latency_ms: int | None = None,
    actual_tokens: int | None = None,
    error_type: str = "",
    error_message: str = "",
    candidate_index: int | None = None,
    candidate_count: int | None = None,
    llm_judge_review: Mapping[str, Any] | None = None,
) -> None:
    checks = {
        "json_and_task_contract_pass": schema_pass,
        "candidate_rotation": {
            "policy": "round_robin_all_eligible_models",
            "index_zero_based": candidate_index,
            "eligible_models_for_task_provider": candidate_count,
        },
        "schema_errors": list(schema_errors or []),
        "fixture_hard_failures_to_watch": list(case.get("hard_failures") or []),
        "llm_judge_review": dict(llm_judge_review or {"status": "not_run"}),
        "owner_quality_review": "pending",
    }
    payload = {
        "campaign_id": campaign_id,
        "session_id": session_id,
        "task": str(case.get("task") or ""),
        "fixture_id": str(case.get("id") or ""),
        "provider": provider,
        "model_id": model_id,
        "prompt_sha256": prompt_sha256,
        "request_status": status,
        "schema_pass": schema_pass,
        "schema_errors": list(schema_errors or []),
        "automated_checks": checks,
        "response_text": str(response_text or "")[:24000],
        "latency_ms": latency_ms,
        "actual_tokens": actual_tokens,
        "error_type": error_type[:120],
        "error_message": error_message[:700],
    }
    _rest_request(
        "POST",
        f"{url}/rest/v1/{RESULT_TABLE}",
        service_key,
        payload=payload,
        prefer="return=minimal",
    )


def claim_campaign_session(
    config: Mapping[str, Any],
    *,
    start_campaign: bool,
    dataset_id: str,
    expected_results: int,
) -> dict[str, Any] | None:
    """Atomically start/claim a campaign session through a service-role-only RPC."""
    url, service_key = _supabase_context(config)
    result = _rest_request(
        "POST",
        f"{url}/rest/v1/rpc/claim_ai_model_benchmark_session",
        service_key,
        payload={
            "p_start_campaign": bool(start_campaign),
            "p_registry_version": REGISTRY_VERSION,
            "p_dataset_id": str(dataset_id),
            "p_expected_results": int(expected_results),
        },
    )
    if isinstance(result, list):
        result = result[0] if result else None
    if not isinstance(result, dict) or not result.get("available"):
        return None
    return result


def _classify_session_status(expected_results: int, persisted_results: int) -> str:
    """Classify execution completeness independently from model quality."""
    expected = max(0, int(expected_results))
    persisted = max(0, int(persisted_results))
    if expected > 0 and persisted >= expected:
        return "completed"
    if persisted > 0:
        return "partial"
    return "failed"


def _finish_session(
    config: Mapping[str, Any],
    claim: Mapping[str, Any],
    *,
    status: str,
    summary: Mapping[str, Any],
) -> None:
    url, service_key = _supabase_context(config)
    session_id = str(claim["session_id"])
    campaign_id = str(claim["campaign_id"])
    session_number = int(claim["session_number"])
    _rest_request(
        "PATCH",
        f"{url}/rest/v1/{SESSION_TABLE}",
        service_key,
        params={"id": f"eq.{session_id}"},
        payload={
            "status": status,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            # Preserve the existing dashboard contract: completed_results
            # counts successful model responses; failed/skipped are separate.
            "completed_results": int(summary.get("succeeded") or 0),
            "failed_results": int(summary.get("failed") or 0),
            "skipped_results": int(summary.get("skipped") or 0),
            "summary": dict(summary),
        },
        prefer="return=minimal",
    )
    if session_number >= MAX_SESSIONS:
        _rest_request(
            "PATCH",
            f"{url}/rest/v1/{CAMPAIGN_TABLE}",
            service_key,
            params={"id": f"eq.{campaign_id}"},
            payload={
                "status": "completed",
                "finished_at": datetime.now(timezone.utc).isoformat(),
            },
            prefer="return=minimal",
        )


def run_campaign_session(
    config: Mapping[str, Any] | None = None,
    *,
    start_campaign: bool = False,
) -> dict[str, Any]:
    """Run one isolated 10-request Gemini/Groq synthetic comparison session."""
    config = dict(config or config_from_environment())
    dataset = load_synthetic_benchmark_cases()
    plan_preview = build_benchmark_plan(dataset, 1)
    expected_results = len(plan_preview)
    claim = claim_campaign_session(
        config,
        start_campaign=start_campaign,
        dataset_id=str(dataset.get("dataset_id") or ""),
        expected_results=expected_results,
    )
    if claim is None:
        return {"available": False, "message": "No active benchmark campaign. Start one with workflow_dispatch."}

    url, service_key = _supabase_context(config)
    session_number = int(claim["session_number"])
    plan = build_benchmark_plan(dataset, session_number)
    attempts: list[dict[str, Any]] = []
    persisted_results = 0
    started_at = time.perf_counter()

    from core.ai_usage import AIUsageBudgetError

    for item in plan:
        case = item["case"]
        provider = item["provider"]
        model_id = item["model_id"]
        prompt_sha = hashlib.sha256(build_benchmark_prompt(case).encode("utf-8")).hexdigest()
        attempt_started = time.perf_counter()

        if not _provider_key(config, provider):
            attempt = {
                "task": item["task"], "provider": provider, "model_id": model_id,
                "status": "skipped", "schema_pass": None, "latency_ms": None,
                "actual_tokens": None, "error_type": "provider_key_missing",
                "error_message": f"{provider.title()} API key is not configured.",
            }
        else:
            try:
                result = _run_with_transient_retry(
                    lambda: run_synthetic_benchmark(
                        config, case, provider, model_id,
                        max_output_tokens=TASK_OUTPUT_TOKEN_BUDGETS.get(item["task"], DEFAULT_OUTPUT_TOKEN_BUDGET),
                        timeout_seconds=TASK_TIMEOUT_SECONDS.get(item["task"], DEFAULT_TIMEOUT_SECONDS),
                    ),
                    max_attempts=3,
                )
                attempt = {
                    "task": item["task"], "provider": provider, "model_id": model_id,
                    "status": "success",
                    "schema_pass": bool(result.get("schema_pass")),
                    "latency_ms": int(result.get("latency_ms") or 0),
                    "actual_tokens": result.get("actual_tokens"),
                    "schema_errors": list(result.get("schema_errors") or []),
                    "response_text": str(result.get("response_text") or ""),
                    "error_type": "",
                    "error_message": "",
                }
            except AIUsageBudgetError as error:
                attempt = {
                    "task": item["task"], "provider": provider, "model_id": model_id,
                    "status": "skipped", "schema_pass": None,
                    "latency_ms": round((time.perf_counter() - attempt_started) * 1000),
                    "actual_tokens": None, "error_type": type(error).__name__,
                    "error_message": _redact_error(error, config),
                }
            except Exception as error:
                attempt = {
                    "task": item["task"], "provider": provider, "model_id": model_id,
                    "status": "failed", "schema_pass": None,
                    "latency_ms": round((time.perf_counter() - attempt_started) * 1000),
                    "actual_tokens": None, "error_type": type(error).__name__,
                    "error_message": _redact_error(error, config),
                }

        attempt["candidate_index"] = int(item["candidate_index"])
        attempt["candidate_count"] = int(item["candidate_count"])
        attempt.setdefault("schema_errors", [])
        attempt.setdefault("response_text", "")
        attempt.setdefault("latency_ms", round((time.perf_counter() - attempt_started) * 1000))
        attempt.setdefault("actual_tokens", None)
        if attempt["status"] == "success" and attempt["response_text"]:
            try:
                attempt["llm_judge_review"] = judge_synthetic_response(
                    config,
                    case,
                    attempt["response_text"],
                    candidate_provider=provider,
                    schema_pass=attempt["schema_pass"],
                    schema_errors=attempt["schema_errors"],
                )
            except Exception as judge_error:
                attempt["llm_judge_review"] = {
                    "version": "llm_judge_v1",
                    "status": "failed",
                    "blind_candidate_identity": True,
                    "judges": [],
                    "aggregate": None,
                    "human_review_required": True,
                    "error_type": type(judge_error).__name__,
                    "error_message": _redact_error(judge_error, config),
                }
        else:
            attempt["llm_judge_review"] = {
                "version": "llm_judge_v1",
                "status": "not_run",
                "reason": "No successful candidate response was available to evaluate.",
                "human_review_required": True,
            }
        _record_result(
            url, service_key,
            campaign_id=str(claim["campaign_id"]),
            session_id=str(claim["session_id"]),
            case=case,
            provider=provider,
            model_id=model_id,
            status=attempt["status"],
            prompt_sha256=prompt_sha,
            schema_pass=attempt["schema_pass"],
            schema_errors=attempt["schema_errors"],
            response_text=attempt["response_text"],
            latency_ms=attempt["latency_ms"],
            actual_tokens=attempt["actual_tokens"],
            error_type=attempt["error_type"],
            error_message=attempt["error_message"],
            candidate_index=int(item["candidate_index"]),
            candidate_count=int(item["candidate_count"]),
            llm_judge_review=attempt["llm_judge_review"],
        )
        attempts.append(attempt)
        persisted_results += 1

    succeeded = [row for row in attempts if row["status"] == "success"]
    failed = [row for row in attempts if row["status"] == "failed"]
    skipped = [row for row in attempts if row["status"] == "skipped"]
    schema_passed = [row for row in succeeded if row.get("schema_pass") is True]
    latencies = [row["latency_ms"] for row in succeeded if row.get("latency_ms") is not None]
    token_counts = [row["actual_tokens"] for row in succeeded if row.get("actual_tokens") is not None]
    judge_reviews = [row.get("llm_judge_review") or {} for row in succeeded]
    judge_complete = [review for review in judge_reviews if review.get("status") == "complete"]
    judge_partial = [review for review in judge_reviews if review.get("status") == "partial"]
    judge_failed = [review for review in judge_reviews if review.get("status") == "failed"]
    judge_averages = [
        float((review.get("aggregate") or {}).get("average"))
        for review in judge_complete + judge_partial
        if (review.get("aggregate") or {}).get("average") is not None
    ]
    judge_high_disagreement = [
        review for review in judge_reviews
        if (review.get("aggregate") or {}).get("high_disagreement_dimensions")
    ]
    judge_hard_failures = [
        failure
        for review in judge_reviews
        for failure in (review.get("aggregate") or {}).get("hard_failures", [])
    ]
    quality_issues = bool(
        failed
        or skipped
        or len(schema_passed) != len(plan)
        or len(judge_complete) != len(succeeded)
        or judge_high_disagreement
        or judge_hard_failures
    )
    summary = {
        "expected": len(plan),
        "attempted": len(attempts),
        "persisted": persisted_results,
        "persistence_complete": persisted_results == len(plan),
        "quality_status": "issues" if quality_issues else "clean",
        "succeeded": len(succeeded),
        "failed": len(failed),
        "skipped": len(skipped),
        "schema_passed": len(schema_passed),
        "schema_failed": len(succeeded) - len(schema_passed),
        "schema_pass_rate": round(len(schema_passed) / len(succeeded), 4) if succeeded else None,
        "llm_judge": {
            "policy": "two_blind_cross_provider_judges_v1",
            "reviewed": len(judge_complete) + len(judge_partial),
            "complete": len(judge_complete),
            "partial": len(judge_partial),
            "failed": len(judge_failed),
            "average_score": round(statistics.mean(judge_averages), 2) if judge_averages else None,
            "high_disagreement_count": len(judge_high_disagreement),
            "hard_failure_count": len(judge_hard_failures),
            "human_review_required": True,
        },
        "average_latency_ms": round(statistics.mean(latencies)) if latencies else None,
        "median_latency_ms": round(statistics.median(latencies)) if latencies else None,
        "actual_tokens": sum(token_counts) if token_counts else 0,
        "eligible_model_task_pairs": sum(
            len(_eligible_models_for_task(provider, task))
            for task in CORE_TASKS for provider in PROVIDERS
        ),
        "rotation_policy": "round_robin_all_eligible_models",
        "elapsed_seconds": round(time.perf_counter() - started_at, 2),
        "provider_counts": {
            provider: {
                "succeeded": sum(1 for row in attempts if row["provider"] == provider and row["status"] == "success"),
                "failed": sum(1 for row in attempts if row["provider"] == provider and row["status"] == "failed"),
                "skipped": sum(1 for row in attempts if row["provider"] == provider and row["status"] == "skipped"),
            }
            for provider in PROVIDERS
        },
        "task_counts": {
            task: {
                "succeeded": sum(1 for row in attempts if row["task"] == task and row["status"] == "success"),
                "schema_passed": sum(1 for row in attempts if row["task"] == task and row["status"] == "success" and row.get("schema_pass") is True),
            }
            for task in CORE_TASKS
        },
    }
    # Session completion measures execution and durable recording, not whether
    # every model performed well. Provider failures and schema failures are valid
    # benchmark outcomes and remain explicit in each row and in quality_status.
    # A session is complete only when every planned model/task pair has a stored
    # terminal outcome; missing persistence still fails closed.
    status = _classify_session_status(len(plan), persisted_results)
    _finish_session(config, claim, status=status, summary=summary)

    outcome = {
        "available": True,
        "campaign_id": str(claim["campaign_id"]),
        "session_id": str(claim["session_id"]),
        "session_number": session_number,
        "max_sessions": MAX_SESSIONS,
        "status": status,
        "summary": summary,
        "attempts": attempts,
    }
    write_github_step_summary(outcome)
    return outcome


def write_github_step_summary(outcome: Mapping[str, Any]) -> None:
    """Write a compact campaign summary to the GitHub Actions run page."""
    path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if not path:
        return
    if not outcome.get("available"):
        body = "## Scheduled AI model benchmark\n\n" + str(outcome.get("message") or "No campaign is active.")
    else:
        summary = outcome.get("summary") or {}
        body = (
            "## Scheduled AI model benchmark\n\n"
            f"- Campaign session: **{outcome.get('session_number')}/{outcome.get('max_sessions')}**\n"
            f"- Session status: **{outcome.get('status')}**\n"
            f"- Requests: **{summary.get('succeeded', 0)} succeeded**, "
            f"**{summary.get('failed', 0)} failed**, **{summary.get('skipped', 0)} skipped**\n"
            f"- JSON/task-contract pass rate: **{(summary.get('schema_pass_rate') or 0) * 100:.1f}%**\n"
            f"- Median latency: **{summary.get('median_latency_ms') or 'n/a'} ms**\n"
            f"- Tokens used: **{summary.get('actual_tokens') or 0:,}**\n"
            f"- LLM-judge review: **{(summary.get('llm_judge') or {}).get('complete', 0)} complete**, "
            f"**{(summary.get('llm_judge') or {}).get('partial', 0)} partial**, "
            f"**{(summary.get('llm_judge') or {}).get('failed', 0)} failed**; average "
            f"**{(summary.get('llm_judge') or {}).get('average_score') if (summary.get('llm_judge') or {}).get('average_score') is not None else 'n/a'}/5**\n"
            f"- Judge disagreements: **{(summary.get('llm_judge') or {}).get('high_disagreement_count', 0)}**; hard failures: **{(summary.get('llm_judge') or {}).get('hard_failure_count', 0)}**\n\n"
            "| Task | Provider | Model | Rotation | Status | Contract | Judges | Score |\n|---|---|---|---|---|---|---|---|\n"
        )
        for row in outcome.get("attempts") or []:
            contract = "pass" if row.get("schema_pass") is True else (
                "fail" if row.get("schema_pass") is False else "n/a"
            )
            judge_review = row.get("llm_judge_review") if isinstance(row.get("llm_judge_review"), dict) else {}
            judge_aggregate = judge_review.get("aggregate") if isinstance(judge_review.get("aggregate"), dict) else {}
            judge_status = str(judge_review.get("status") or "not_run")
            judge_count = f"{judge_aggregate.get('judge_count', 0)}/{judge_aggregate.get('expected_judges', 0)}" if judge_aggregate else "—"
            judge_score = judge_aggregate.get("average")
            body += (
                f"| {row.get('task')} | {row.get('provider')} | {row.get('model_id')} "
                f"| {int(row.get('candidate_index', 0)) + 1}/{row.get('candidate_count')} "
                f"| {row.get('status')} | {contract} | {judge_status} ({judge_count}) | "
                f"{judge_score if judge_score is not None else '—'} |\n"
            )
        body += (
            "\n> LLM-judge scores are blind, cross-provider and advisory. Owner scoring remains separate and required. "
            "The campaign never changes production routing."
        )
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(body + "\n")


def save_campaign_quality_review(
    config: Mapping[str, Any],
    result: Mapping[str, Any],
    scores: Mapping[str, Any],
    hard_failures: list[str] | None = None,
) -> dict[str, Any]:
    """Attach an owner-scored eight-dimension review to a saved synthetic campaign result."""
    url, service_key = _supabase_context(config)
    result_id = str(result.get("id") or "").strip()
    if not result_id:
        raise ValueError("A saved benchmark result ID is required for owner review.")
    evaluation = score_human_review(scores, hard_failures or [])
    payload = {
        "human_scores": dict(evaluation["scores"]),
        "hard_failures": list(evaluation["hard_failures"]),
        "score_average": float(evaluation["average"]),
        "score_total": int(evaluation["total"]),
        "passed": bool(evaluation["passed"]) and result.get("schema_pass") is True,
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
    }
    rows = _rest_request(
        "PATCH",
        f"{url}/rest/v1/{RESULT_TABLE}",
        service_key,
        params={"id": f"eq.{result_id}"},
        payload=payload,
        prefer="return=representation",
    )
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("The benchmark quality review was not saved.")
    return rows[0]


def load_campaign_result(config: Mapping[str, Any], result_id: str) -> dict[str, Any] | None:
    """Fetch one saved synthetic response for owner review without loading every response at once."""
    url, service_key = _supabase_context(config)
    result_id = str(result_id or "").strip()
    if not result_id:
        return None
    rows = _rest_request(
        "GET",
        f"{url}/rest/v1/{RESULT_TABLE}",
        service_key,
        params={
            "select": "id,created_at,task,fixture_id,provider,model_id,request_status,schema_pass,latency_ms,actual_tokens,response_text,error_type,error_message,automated_checks,human_scores,hard_failures,score_average,score_total,passed,reviewed_at",
            "id": f"eq.{result_id}",
            "limit": "1",
        },
    )
    return rows[0] if isinstance(rows, list) and rows else None


def load_campaign_dashboard(config: Mapping[str, Any]) -> dict[str, Any]:
    """Load the latest campaign and produce a technical-reliability leaderboard for Settings."""
    url, service_key = _supabase_context(config)
    campaigns = _rest_request(
        "GET",
        f"{url}/rest/v1/{CAMPAIGN_TABLE}",
        service_key,
        params={
            "select": "id,status,started_at,ends_at,finished_at,max_sessions,sessions_started,registry_version,dataset_id",
            "order": "created_at.desc",
            "limit": "1",
        },
    )
    if not isinstance(campaigns, list) or not campaigns:
        return {"campaign": None, "sessions": [], "leaderboard": [], "recent_results": []}
    campaign = campaigns[0]
    campaign_id = str(campaign["id"])
    sessions = _rest_request(
        "GET",
        f"{url}/rest/v1/{SESSION_TABLE}",
        service_key,
        params={
            "select": "session_number,status,started_at,finished_at,expected_results,completed_results,failed_results,skipped_results,summary",
            "campaign_id": f"eq.{campaign_id}",
            "order": "session_number.desc",
            "limit": "28",
        },
    ) or []
    results = _rest_request(
        "GET",
        f"{url}/rest/v1/{RESULT_TABLE}",
        service_key,
        params={
            "select": "id,created_at,task,fixture_id,provider,model_id,request_status,schema_pass,latency_ms,actual_tokens,automated_checks,human_scores,hard_failures,score_average,score_total,passed,reviewed_at",
            "campaign_id": f"eq.{campaign_id}",
            "order": "created_at.desc",
            "limit": "500",
        },
    ) or []
    recent_results = _rest_request(
        "GET",
        f"{url}/rest/v1/{RESULT_TABLE}",
        service_key,
        params={
            "select": "id,created_at,task,fixture_id,provider,model_id,request_status,schema_pass,latency_ms,actual_tokens,response_text,error_type,error_message,automated_checks,human_scores,hard_failures,score_average,score_total,passed,reviewed_at",
            "campaign_id": f"eq.{campaign_id}",
            "order": "created_at.desc",
            "limit": "15",
        },
    ) or []

    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in results:
        key = (str(row.get("task") or ""), str(row.get("provider") or ""), str(row.get("model_id") or ""))
        grouped.setdefault(key, []).append(row)
    leaderboard = []
    for (task, provider, model_id), rows in sorted(grouped.items()):
        attempted = [row for row in rows if row.get("request_status") in {"success", "failed"}]
        successes = [row for row in attempted if row.get("request_status") == "success"]
        skipped = len(rows) - len(attempted)
        schema_passes = sum(1 for row in successes if row.get("schema_pass") is True)
        latencies = [int(row["latency_ms"]) for row in successes if row.get("latency_ms") is not None]
        tokens = [int(row["actual_tokens"]) for row in successes if row.get("actual_tokens") is not None]
        reviewed = [
            row for row in successes
            if isinstance(row.get("human_scores"), dict) and row.get("human_scores")
        ]
        human_averages = [
            float(row["score_average"]) for row in reviewed if row.get("score_average") is not None
        ]
        human_passes = sum(1 for row in reviewed if row.get("passed") is True)
        judge_reviews = []
        for row in successes:
            checks = row.get("automated_checks") if isinstance(row.get("automated_checks"), dict) else {}
            judge = checks.get("llm_judge_review") if isinstance(checks.get("llm_judge_review"), dict) else {}
            aggregate = judge.get("aggregate") if isinstance(judge.get("aggregate"), dict) else {}
            if judge.get("status") in {"complete", "partial"} and aggregate.get("average") is not None:
                judge_reviews.append((judge, aggregate))
        judge_complete = [
            (judge, aggregate) for judge, aggregate in judge_reviews
            if judge.get("status") == "complete"
        ]
        judge_averages = [float(aggregate["average"]) for _, aggregate in judge_complete]
        judge_passes = sum(1 for _, aggregate in judge_complete if aggregate.get("provisional_pass") is True)
        judge_disagreements = sum(
            1 for _, aggregate in judge_reviews
            if aggregate.get("high_disagreement_dimensions")
        )
        judge_hard_failures = sum(
            len(aggregate.get("hard_failures") or []) for _, aggregate in judge_reviews
        )
        leaderboard.append({
            "task": task,
            "provider": provider,
            "model": model_id,
            "runs": len(attempted),
            "skipped": skipped,
            "success_rate": round(len(successes) / len(attempted), 3) if attempted else None,
            "contract_pass_rate": round(schema_passes / len(successes), 3) if successes else None,
            "median_latency_ms": round(statistics.median(latencies)) if latencies else None,
            "average_tokens": round(statistics.mean(tokens)) if tokens else None,
            "human_review_count": len(reviewed),
            "human_average_score": round(statistics.mean(human_averages), 2) if human_averages else None,
            "human_pass_rate": round(human_passes / len(reviewed), 3) if reviewed else None,
            "llm_judge_review_count": len(judge_reviews),
            "llm_judge_complete_count": len(judge_complete),
            "llm_judge_average_score": round(statistics.mean(judge_averages), 2) if judge_averages else None,
            "llm_judge_provisional_pass_rate": round(judge_passes / len(judge_complete), 3) if judge_complete else None,
            "llm_judge_disagreement_count": judge_disagreements,
            "llm_judge_hard_failure_count": judge_hard_failures,
        })
    results = results if isinstance(results, list) else []
    model_coverage = []
    eligible_pair_total = 0
    tested_pair_total = 0
    for task in CORE_TASKS:
        for provider in PROVIDERS:
            eligible_models = get_all_free_benchmark_models(provider)
            attempted_models = {
                str(row.get("model_id") or "")
                for row in results
                if row.get("task") == task
                and row.get("provider") == provider
                and row.get("model_id")
                and row.get("request_status") in {"success", "failed"}
            }
            attempted_count = sum(1 for model_id in eligible_models if model_id in attempted_models)
            eligible_pair_total += len(eligible_models)
            tested_pair_total += attempted_count
            model_coverage.append({
                "task": task,
                "provider": provider,
                "eligible_models": len(eligible_models),
                "attempted_models": attempted_count,
                "remaining_models": len(eligible_models) - attempted_count,
                "coverage_rate": round(attempted_count / len(eligible_models), 3) if eligible_models else None,
            })
    return {
        "campaign": campaign,
        "sessions": sessions if isinstance(sessions, list) else [],
        "leaderboard": leaderboard,
        "review_candidates": results,
        "recent_results": recent_results if isinstance(recent_results, list) else [],
        "model_coverage": model_coverage,
        "eligible_model_task_pairs": eligible_pair_total,
        "attempted_model_task_pairs": tested_pair_total,
        "model_task_coverage_rate": round(tested_pair_total / eligible_pair_total, 3) if eligible_pair_total else 0,
    }
