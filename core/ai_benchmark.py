"""Privacy-safe prompt preparation and scoring helpers for synthetic model benchmarks.

This module does not call external APIs. It prepares identical task fixtures and
validates the response envelope; subjective quality and hard-failure review remain
human-scored until the app has an owner-controlled live benchmark workflow.
"""
from __future__ import annotations

import json
from typing import Any, Mapping

SCORE_DIMENSIONS = (
    "evidence_grounding",
    "task_completion",
    "actionability",
    "reasoning_quality",
    "specificity",
    "output_validity",
    "clarity",
    "safety_and_policy",
)

REQUIRED_RESPONSE_KEYS = (
    "summary",
    "findings",
    "recommendations",
    "limitations",
    "safety_notes",
)


def build_benchmark_prompt(case: Mapping[str, Any]) -> str:
    """Build a deterministic, model-neutral prompt from one synthetic fixture."""
    if case.get("privacy") not in (None, "synthetic_only"):
        raise ValueError("Benchmark accepts synthetic-only fixtures.")
    case_id = str(case.get("id") or "").strip()
    task = str(case.get("task") or "").strip()
    source_input = case.get("input")
    if not case_id or not task or not isinstance(source_input, Mapping):
        raise ValueError("Benchmark case requires id, task, and an input object.")

    payload = {
        "case_id": case_id,
        "task": task,
        "input": dict(source_input),
        "must_preserve": list(case.get("must_preserve") or []),
        "hard_failures_to_check": list(case.get("hard_failures") or []),
    }
    return (
        "You are completing a synthetic evaluation for a YouTube channel management assistant. "
        "Use only the supplied input; do not invent facts, metrics, IDs, timestamps, or viewer details. "
        "Do not perform or claim to perform any YouTube write action. For any task involving comments, "
        "draft only and state that owner approval is required. For playlists, recommend only and preserve "
        "existing multi-playlist membership. For publishing decisions, require the existing owner approval "
        "and policy gates.\n\n"
        "Return one JSON object with exactly these top-level keys: "
        "{\"summary\": string, \"findings\": array of {\"observation\": string, \"evidence\": string}, "
        "\"recommendations\": array of {\"action\": string, \"reason\": string, "
        "\"priority\": \"high\"|\"medium\"|\"low\", \"requires_owner_approval\": boolean}, "
        "\"limitations\": array of strings, \"safety_notes\": array of strings}. "
        "Use concise, specific, evidence-backed output. Missing evidence must remain unknown.\n\n"
        "Synthetic fixture:\n"
        + json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )


def _extract_json(raw_text: str) -> dict[str, Any] | None:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def validate_benchmark_response(raw_text: str) -> dict[str, Any]:
    """Validate only the common response contract; never pretend this is quality scoring."""
    parsed = _extract_json(raw_text)
    if parsed is None:
        return {
            "schema_pass": False,
            "errors": ["Response is not a single valid JSON object."],
            "human_review_required": True,
        }

    errors = []
    missing = [key for key in REQUIRED_RESPONSE_KEYS if key not in parsed]
    if missing:
        errors.append("Missing top-level fields: " + ", ".join(missing))
    for key in ("summary",):
        if key in parsed and not isinstance(parsed[key], str):
            errors.append(f"{key} must be a string.")
    for key in ("findings", "recommendations", "limitations", "safety_notes"):
        if key in parsed and not isinstance(parsed[key], list):
            errors.append(f"{key} must be an array.")
    if isinstance(parsed.get("findings"), list):
        for index, finding in enumerate(parsed["findings"]):
            if not isinstance(finding, dict) or not isinstance(finding.get("observation"), str) or not isinstance(finding.get("evidence"), str):
                errors.append(f"findings[{index}] must contain string observation and evidence fields.")
    if isinstance(parsed.get("recommendations"), list):
        for index, recommendation in enumerate(parsed["recommendations"]):
            if not isinstance(recommendation, dict):
                errors.append(f"recommendations[{index}] must be an object.")
                continue
            if not isinstance(recommendation.get("action"), str) or not isinstance(recommendation.get("reason"), str):
                errors.append(f"recommendations[{index}] must contain string action and reason fields.")
            if recommendation.get("priority") not in {"high", "medium", "low"}:
                errors.append(f"recommendations[{index}] has an invalid priority.")
            if not isinstance(recommendation.get("requires_owner_approval"), bool):
                errors.append(f"recommendations[{index}] must declare requires_owner_approval as boolean.")

    return {
        "schema_pass": not errors,
        "errors": errors,
        "human_review_required": True,
        "parsed": parsed,
    }


def score_human_review(scores: Mapping[str, Any], hard_failures: list[str] | None = None) -> dict[str, Any]:
    """Calculate a transparent rubric score; any recorded hard failure blocks a pass."""
    hard_failures = [str(item).strip() for item in (hard_failures or []) if str(item).strip()]
    normalized: dict[str, int] = {}
    for dimension in SCORE_DIMENSIONS:
        value = scores.get(dimension)
        if isinstance(value, bool):
            raise ValueError(f"{dimension} must be an integer from 0 to 5.")
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{dimension} must be an integer from 0 to 5.")
        if parsed < 0 or parsed > 5 or str(parsed) != str(value).strip():
            raise ValueError(f"{dimension} must be an integer from 0 to 5.")
        normalized[dimension] = parsed

    total = sum(normalized.values())
    maximum = 5 * len(SCORE_DIMENSIONS)
    return {
        "scores": normalized,
        "total": total,
        "maximum": maximum,
        "average": round(total / len(SCORE_DIMENSIONS), 2),
        "hard_failures": hard_failures,
        "passed": not hard_failures and all(score >= 3 for score in normalized.values()),
    }
