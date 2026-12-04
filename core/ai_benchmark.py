"""Privacy-safe helpers and owner-triggered runner for synthetic model benchmarks.

Prompt preparation, schema validation and scoring are offline. Provider requests
occur only when the explicit live benchmark function is invoked with a committed
synthetic fixture and an active shared usage ledger. Human quality review is required.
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
    "task_output",
)

TASK_OUTPUT_INSTRUCTIONS = {
    "metadata_editor": (
        "task_output must contain title_angles (exactly three objects with distinct angle and title strings), "
        "description_hook (string), hashtags (array of strings), and tags (array of strings). "
        "The three angles must be curiosity, direct_value, and search_first."
    ),
    "channel_strategy": (
        "task_output must contain diagnosis (string), metrics_compared (array of evidence-backed metric comparisons), "
        "and next_action (one practical prioritized action). Use only supplied metrics and do not claim causation."
    ),
    "playlist": (
        "task_output must contain suggested_playlists (array of objects with name, video_ids and rationale). "
        "Use only supplied video IDs, account for every supplied video, preserve the possibility that one video "
        "belongs to multiple playlists, and recommend only; do not execute changes."
    ),
    "retention": (
        "task_output must contain observed_drops (array of objects with from_seconds, to_seconds and "
        "percentage_point_change) and recommendations (array of strings). Use only supplied timestamps, keep "
        "them within video duration, and distinguish observed changes from possible explanations."
    ),
    "comments": (
        "task_output must contain intent (string), reply_draft (string), and requires_owner_approval (boolean true). "
        "Never publish, claim to have sent a reply, or invent a video link."
    ),
}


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


# The live benchmark is deliberately opt-in and executes exactly one request
# for one synthetic fixture/model at a time. It never uses channel data.
def load_synthetic_benchmark_cases() -> dict[str, Any]:
    """Load the committed synthetic-only benchmark dataset used by CI and the UI."""
    from pathlib import Path

    fixture_path = (
        Path(__file__).resolve().parents[1]
        / "tests"
        / "fixtures"
        / "ai_quality_benchmark_v1.json"
    )
    with fixture_path.open("r", encoding="utf-8") as handle:
        dataset = json.load(handle)
    if dataset.get("privacy") != "synthetic_only" or not isinstance(dataset.get("cases"), list):
        raise ValueError("Benchmark dataset must be explicitly marked synthetic_only.")
    cases = []
    for source in dataset["cases"]:
        if not isinstance(source, dict):
            continue
        case = dict(source)
        case["privacy"] = "synthetic_only"
        cases.append(case)
    if not cases:
        raise ValueError("No synthetic benchmark cases are available.")
    return {
        "dataset_id": str(dataset.get("dataset_id") or "synthetic"),
        "schema_version": int(dataset.get("schema_version") or 1),
        "cases": cases,
    }


def _config_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _provider_api_key(config: Mapping[str, Any], provider: str) -> str:
    root = _config_mapping(config)
    section = _config_mapping(root.get(provider))
    if provider == "groq" and not section:
        section = _config_mapping(root.get("chatgroq"))
    aliases = {
        "gemini": ("GEMINI_API_KEY", "gemini_api_key"),
        "groq": ("GROQ_API_KEY", "groq_api_key", "CHATGROQ_API_KEY"),
        "openrouter": ("OPENROUTER_API_KEY",),
    }
    key = section.get("api_key") or next((root.get(name) for name in aliases[provider] if root.get(name)), "")
    return str(key or "").strip()


def _supabase_credentials(config: Mapping[str, Any]) -> tuple[str, str]:
    root = _config_mapping(config)
    section = _config_mapping(root.get("supabase"))
    url = str(root.get("SUPABASE_URL") or section.get("url") or "").strip().rstrip("/")
    service_key = str(
        root.get("SUPABASE_SERVICE_ROLE_KEY")
        or section.get("service_role_key")
        or section.get("service_role")
        or ""
    ).strip()
    return url, service_key


def run_synthetic_benchmark(
    config: Mapping[str, Any],
    case: Mapping[str, Any],
    provider: str,
    model_id: str,
    *,
    max_output_tokens: int = 1200,
) -> dict[str, Any]:
    """Run one explicitly selected free model against one synthetic case, budgeted."""
    import hashlib
    import time
    from datetime import datetime, timezone

    from core.ai_model_registry import REGISTRY_VERSION, is_model_eligible
    from core.ai_usage import AIUsageBudget, AIUsageBudgetError
    from core.llm import (
        LLMError,
        _actual_token_count,
        call_gemini_api,
        call_groq_api,
        call_openrouter_api,
    )

    provider_key = str(provider or "").strip().lower()
    model_name = str(model_id or "").strip()
    if provider_key not in {"gemini", "groq", "openrouter"}:
        raise ValueError("Unsupported benchmark provider.")
    task = str(case.get("task") or "").strip()
    dataset = load_synthetic_benchmark_cases()
    canonical_case = next(
        (candidate for candidate in dataset["cases"] if candidate.get("id") == case.get("id")),
        None,
    )
    if (
        case.get("privacy") != "synthetic_only"
        or canonical_case is None
        or dict(case) != canonical_case
    ):
        raise ValueError("Only unchanged, committed synthetic benchmark fixtures may be sent.")
    if not is_model_eligible(provider_key, model_name, task, require_json=True):
        raise ValueError("Selected model is not allowlisted for this task and JSON response format.")

    prompt = build_benchmark_prompt(case)
    if len(prompt) > 24_000:
        raise ValueError("Synthetic benchmark prompt exceeds the safety limit.")
    api_key = _provider_api_key(config, provider_key)
    if not api_key:
        raise ValueError(f"{provider_key.title()} API key is not configured in Streamlit Secrets.")

    budget = AIUsageBudget(dict(config))
    if not budget.enabled:
        raise AIUsageBudgetError(
            "The shared AI usage ledger in Supabase is not enabled. Apply its migration and configure service credentials first."
        )

    reservation = budget.reserve(provider_key, api_key, prompt, max_output_tokens)
    if reservation is None:
        raise AIUsageBudgetError("The shared AI usage budget did not create a reservation.")
    started = time.perf_counter()
    try:
        if provider_key == "gemini":
            completion = call_gemini_api(
                api_key,
                model_name,
                prompt,
                thinking_level="MEDIUM" if task in {"channel_strategy", "retention"} else "LOW",
                max_output_tokens=max_output_tokens,
                temperature=0.15,
                response_mime_type="application/json",
            )
        elif provider_key == "groq":
            completion = call_groq_api(
                api_key,
                model_name,
                prompt,
                max_completion_tokens=max_output_tokens,
                temperature=0.15,
                reasoning_effort="medium" if task in {"channel_strategy", "retention"} else "low",
                json_mode=True,
            )
        else:
            # Synthetic-only benchmarking does not send private channel data.
            # It therefore does not require the production OpenRouter private-data opt-in.
            completion = call_openrouter_api(
                api_key,
                model_name,
                prompt,
                max_completion_tokens=max_output_tokens,
                temperature=0.15,
                json_mode=True,
            )
        usage = getattr(completion, "usage", {})
        actual_tokens = _actual_token_count(usage)
        budget.settle(reservation, actual_tokens)
        reservation = None
        latency_ms = round((time.perf_counter() - started) * 1000)
        response_text = str(completion)
        validation = validate_benchmark_response(response_text)
        return {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "registry_version": REGISTRY_VERSION,
            "fixture_id": str(case.get("id") or ""),
            "task": task,
            "provider": provider_key,
            "model_id": model_name,
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "latency_ms": latency_ms,
            "actual_tokens": actual_tokens,
            "schema_pass": bool(validation["schema_pass"]),
            "schema_errors": list(validation.get("errors") or []),
            "response_text": response_text[:24000],
            "human_scores": {},
            "hard_failures": [],
            "score_average": None,
            "passed": None,
        }
    except LLMError as error:
        if reservation is not None:
            reported_usage = _actual_token_count(getattr(error, "usage", None))
            if reported_usage is None and error.status_code in {400, 401, 402, 403, 404, 413, 429}:
                reported_usage = 0
            budget.settle(reservation, reported_usage)
        raise
    except Exception:
        if reservation is not None:
            budget.settle(reservation, None)
        raise


def benchmark_store_ready(config: Mapping[str, Any]) -> tuple[bool, str]:
    """Check the private benchmark-history table without exposing Supabase errors."""
    import requests

    url, service_key = _supabase_credentials(config)
    if not url or not service_key:
        return False, "Supabase service-role credentials are not configured."
    try:
        response = requests.get(
            f"{url}/rest/v1/ai_model_benchmark_results",
            headers={
                "apikey": service_key,
                "Authorization": f"Bearer {service_key}",
                "Accept": "application/json",
            },
            params={"select": "id", "limit": "1"},
            timeout=10,
        )
        if response.status_code == 200:
            return True, "Benchmark history is ready."
        if response.status_code == 404:
            return False, "Apply the AI model benchmark history migration in Supabase first."
        return False, f"Benchmark history is unavailable (HTTP {response.status_code})."
    except requests.RequestException:
        return False, "Could not reach the benchmark history store."


def save_benchmark_result(
    config: Mapping[str, Any],
    result: Mapping[str, Any],
    score: Mapping[str, Any],
) -> dict[str, Any]:
    """Persist synthetic benchmark output and owner scores using service-role access only."""
    import requests

    url, service_key = _supabase_credentials(config)
    if not url or not service_key:
        raise RuntimeError("Supabase service-role credentials are required to save benchmark results.")

    payload = {
        "registry_version": str(result.get("registry_version") or ""),
        "fixture_id": str(result.get("fixture_id") or ""),
        "task": str(result.get("task") or ""),
        "provider": str(result.get("provider") or ""),
        "model_id": str(result.get("model_id") or ""),
        "prompt_sha256": str(result.get("prompt_sha256") or ""),
        "latency_ms": int(result.get("latency_ms") or 0),
        "actual_tokens": result.get("actual_tokens"),
        "schema_pass": bool(result.get("schema_pass")),
        "schema_errors": list(result.get("schema_errors") or []),
        "response_text": str(result.get("response_text") or "")[:24000],
        "human_scores": dict(score.get("scores") or {}),
        "hard_failures": list(score.get("hard_failures") or []),
        "score_average": float(score.get("average")),
        "score_total": int(score.get("total")),
        "passed": bool(score.get("passed")) and bool(result.get("schema_pass")),
    }
    response = requests.post(
        f"{url}/rest/v1/ai_model_benchmark_results",
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        },
        json=payload,
        timeout=15,
    )
    if response.status_code not in {200, 201}:
        raise RuntimeError(f"Could not save benchmark result (HTTP {response.status_code}).")
    rows = response.json()
    return rows[0] if isinstance(rows, list) and rows else payload


def list_recent_benchmark_results(
    config: Mapping[str, Any], *, limit: int = 12
) -> list[dict[str, Any]]:
    """Read a small private history of manually scored synthetic benchmark runs."""
    import requests

    url, service_key = _supabase_credentials(config)
    if not url or not service_key:
        return []
    try:
        response = requests.get(
            f"{url}/rest/v1/ai_model_benchmark_results",
            headers={
                "apikey": service_key,
                "Authorization": f"Bearer {service_key}",
                "Accept": "application/json",
            },
            params={
                "select": "created_at,fixture_id,task,provider,model_id,latency_ms,actual_tokens,schema_pass,score_average,score_total,passed",
                "order": "created_at.desc",
                "limit": str(max(1, min(int(limit), 50))),
            },
            timeout=10,
        )
        response.raise_for_status()
        rows = response.json()
        return rows if isinstance(rows, list) else []
    except (requests.RequestException, ValueError):
        return []
