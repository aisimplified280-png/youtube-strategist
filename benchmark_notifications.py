"""Discord summaries for the scheduled free-model benchmark."""

from __future__ import annotations

from typing import Any


DEFAULT_APP_URL = "https://youtube-strategist-gvysp46objgfmgmdemckwe.streamlit.app/"


def _count(value: Any) -> str:
    return str(value) if isinstance(value, (int, float)) else "unavailable"


def build_benchmark_notification(
    outcome: dict | None,
    *,
    workflow_url: str = "",
    app_url: str = DEFAULT_APP_URL,
) -> dict | None:
    """Build a low-noise success summary or actionable failure/quality alert."""
    if not isinstance(outcome, dict) or not outcome.get("available"):
        # No active campaign is an intentional no-op, not an owner-attention event.
        return None

    summary = outcome.get("summary") if isinstance(outcome.get("summary"), dict) else {}
    status = str(outcome.get("status") or "unknown").lower()
    quality = str(summary.get("quality_status") or "unknown").lower()
    clean = status == "completed" and quality == "clean"

    session = _count(outcome.get("session_number"))
    maximum = _count(outcome.get("max_sessions") or 30)
    persisted = _count(summary.get("persisted"))
    expected = _count(summary.get("expected"))
    succeeded = _count(summary.get("succeeded"))
    failed = _count(summary.get("failed"))
    skipped = _count(summary.get("skipped"))
    schema_passed = _count(summary.get("schema_passed"))
    tokens = _count(summary.get("actual_tokens"))

    lines = [
        f"Campaign session: {session}/{maximum}",
        f"Execution status: {status}",
        f"Quality status: {quality}",
        f"Persisted outcomes: {persisted}/{expected}",
        f"Responses: {succeeded} succeeded, {failed} failed, {skipped} skipped",
        f"Schema-valid responses: {schema_passed}/{succeeded}",
        f"Actual tokens: {tokens}",
    ]

    attempts = outcome.get("attempts") if isinstance(outcome.get("attempts"), list) else []
    attention_attempts = [
        item for item in attempts
        if isinstance(item, dict)
        and (
            str(item.get("status") or "").lower() not in {"completed", "succeeded", "success"}
            or item.get("schema_pass") is False
        )
    ]
    for item in attention_attempts[:4]:
        task = str(item.get("task") or "task")[:60]
        provider = str(item.get("provider") or "provider")[:40]
        model = str(item.get("model_id") or "model")[:80]
        attempt_status = str(item.get("status") or "unknown")[:30]
        error_type = str(item.get("error_type") or "").strip()[:60]
        detail = f"• {task} — {provider}/{model}: {attempt_status}"
        if item.get("schema_pass") is False:
            detail += ", schema validation failed"
        if error_type:
            detail += f" ({error_type})"
        lines.append(detail)
    if len(attention_attempts) > 4:
        lines.append(f"• Plus {len(attention_attempts) - 4} additional failed/skipped attempt(s).")

    if clean:
        title = f"Model benchmark session {session}/{maximum} completed"
        lines.append("All planned outcomes were persisted and the session quality gates passed.")
        priority = "3"
        tags = "white_check_mark,chart_with_upwards_trend"
    else:
        title = f"Model benchmark needs attention — session {session}/{maximum}"
        lines.append(
            "Inspect the benchmark run and per-model outcomes before using this session "
            "to compare or change model routing. Production routing was not changed by the benchmark."
        )
        priority = "5"
        tags = "rotating_light,bar_chart"

    return {
        "title": title,
        "message": "\n".join(lines),
        "priority": priority,
        "tags": tags,
        "click": workflow_url if str(workflow_url).startswith("https://") else app_url,
    }


def build_benchmark_exception_notification(
    error_type: str,
    *,
    workflow_url: str = "",
    app_url: str = DEFAULT_APP_URL,
) -> dict:
    """Build a safe alert when the benchmark fails before returning a session result."""
    safe_type = str(error_type or "UnexpectedError")[:80]
    return {
        "title": "Model benchmark worker crashed",
        "message": (
            "The benchmark worker stopped before it could report a session result. "
            f"Failure type: {safe_type}. Check the linked workflow logs for details. "
            "No production model routing was changed."
        ),
        "priority": "5",
        "tags": "rotating_light,bar_chart",
        "click": workflow_url if str(workflow_url).startswith("https://") else app_url,
    }
