"""Task-aware LLM provider clients with explicit, fail-closed routing policy."""

import json
import logging
import math
import re
import time
from collections.abc import Mapping
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple

import requests

from core.ai_usage import AIUsageBudget, AIUsageBudgetError
from core.ai_model_registry import (
    TASK_PROVIDER_PRIORITY,
    get_free_model_ids,
    get_model_record,
    get_task_ranked_model_candidates,
    is_model_eligible,
)
from core.prompts import REPAIR_PROMPT

GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_FREE_MODEL_ALLOWLIST = get_free_model_ids("openrouter")
DEFAULT_OPENROUTER_MODEL = "google/gemma-4-31b-it:free"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
DEFAULT_GROQ_STRATEGY_MODEL = "openai/gpt-oss-120b"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_FALLBACKS = ["gemini-3.7-flash", "gemini-3.5-flash-lite"]
TASK_OPTIONS = {
    "batch_metadata": {"max_output_tokens": 4096, "thinking_level": "LOW", "temperature": 0.2, "reasoning_effort": "low", "response_mime_type": "application/json", "json_mode": True},
    "batch_parser": {"max_output_tokens": 3500, "thinking_level": "MINIMAL", "temperature": 0.1, "reasoning_effort": "low", "response_mime_type": "application/json", "json_mode": True},
    "comments": {"max_output_tokens": 700, "thinking_level": "MINIMAL", "temperature": 0.2, "reasoning_effort": "low", "response_mime_type": "application/json", "json_mode": True},
    "daily_briefing": {"max_output_tokens": 500, "thinking_level": "MINIMAL", "temperature": 0.2, "reasoning_effort": "low", "response_mime_type": "text/plain", "json_mode": False},
    "metadata_editor": {"max_output_tokens": 4096, "thinking_level": "MEDIUM", "temperature": 0.2, "reasoning_effort": "medium", "response_mime_type": "application/json", "json_mode": True},
    "metadata_gatekeeper": {"max_output_tokens": 1200, "thinking_level": "MEDIUM", "temperature": 0.1, "reasoning_effort": "medium", "response_mime_type": "application/json", "json_mode": True},
    "channel_strategy": {"max_output_tokens": 8000, "thinking_level": "HIGH", "temperature": 0.2, "reasoning_effort": "high", "response_mime_type": "application/json", "json_mode": True},
    "retention": {"max_output_tokens": 5000, "thinking_level": "HIGH", "temperature": 0.2, "reasoning_effort": "high", "response_mime_type": "application/json", "json_mode": True},
    "playlist": {"max_output_tokens": 4500, "thinking_level": "MEDIUM", "temperature": 0.2, "reasoning_effort": "medium", "response_mime_type": "application/json", "json_mode": True},
    "default": {"max_output_tokens": 2000, "thinking_level": "LOW", "temperature": 0.2, "reasoning_effort": "low", "response_mime_type": "text/plain", "json_mode": False},
}
DEFAULT_TIMEOUT_SECONDS = 30

logger = logging.getLogger("youtube-strategist.ai")


def _mapping(value: Any) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _estimate_conservative_tokens(text: str) -> int:
    """Match the usage ledger's conservative character-based prompt estimate."""
    value = str(text or "")
    ascii_chars = sum(1 for char in value if ord(char) < 128)
    non_ascii_chars = len(value) - ascii_chars
    return max(1, math.ceil(ascii_chars / 3.0 + non_ascii_chars / 1.5))


def _enabled(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in {"1", "true", "yes", "on", "enabled"}


def _model_list(value: Any) -> List[str]:
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple)):
        return []
    result = []
    for candidate in value:
        name = str(candidate or "").strip()
        if name and re.fullmatch(r"[A-Za-z0-9._~/:-]+", name) and name not in result:
            result.append(name)
    return result


def resolve_ai_profile(secrets: Optional[Dict[str, Any]] = None, task: str = "default") -> Dict[str, Any]:
    """Resolve a cost-aware model profile with safe, automatic fallback defaults."""
    config = _mapping(secrets or {})
    ai = _mapping(config.get("ai"))
    tasks = _mapping(ai.get("tasks"))
    task_cfg = _mapping(tasks.get(task))
    gemini = _mapping(config.get("gemini"))
    groq = _mapping(config.get("groq") or config.get("chatgroq"))
    openrouter = _mapping(config.get("openrouter"))

    provider = str(
        task_cfg.get("provider")
        or ai.get("provider")
        or config.get("AI_PROVIDER")
        or "gemini"
    ).strip().lower()
    if provider not in {"gemini", "groq", "openrouter"}:
        raise ValueError("AI provider must be explicitly set to 'gemini', 'groq', or 'openrouter'.")

    gemini_key = (
        gemini.get("api_key") or config.get("GEMINI_API_KEY")
        or config.get("gemini_api_key") or ""
    )
    groq_key = (
        groq.get("api_key") or config.get("GROQ_API_KEY")
        or config.get("groq_api_key") or config.get("CHATGROQ_API_KEY")
        or ""
    )
    openrouter_key = str(openrouter.get("api_key") or config.get("OPENROUTER_API_KEY") or "").strip()
    openrouter_enabled = _enabled(openrouter.get("enabled", config.get("OPENROUTER_ENABLED")), False)
    openrouter_private_data_approved = _enabled(
        openrouter.get("allow_private_data", config.get("OPENROUTER_ALLOW_PRIVATE_DATA")), False
    )
    # These legacy OpenRouter preferences are not authoritative. Production
    # candidates come from TASK_MODEL_ROUTING_ORDER and are revalidated for the
    # current task/JSON contract below. A stale optional preference must never
    # prevent Gemini or Groq from serving an unrelated task.
    configured_openrouter_models = [
        str(openrouter.get("model") or DEFAULT_OPENROUTER_MODEL).strip(),
        *_model_list(openrouter.get("fallback_models", [])),
    ]
    openrouter_available = bool(openrouter_enabled and openrouter_private_data_approved and openrouter_key)
    if provider == "openrouter" and not openrouter_available:
        raise ValueError(
            "OpenRouter is not active. Add its API key, enable it, and explicitly approve private-data use after reviewing provider terms."
        )

    if task in {"batch_metadata", "batch_parser", "comments", "daily_briefing"}:
        default_gemini = "gemini-3.1-flash-lite"
        default_fallbacks = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    else:
        default_gemini = DEFAULT_GEMINI_MODEL
        default_fallbacks = DEFAULT_GEMINI_FALLBACKS

    if task in {"batch_metadata", "batch_parser"}:
        gemini_model = (
            task_cfg.get("gemini_model") or gemini.get("batch_model")
            or config.get("GEMINI_MODEL") or config.get("gemini_model")
            or default_gemini
        )
        gemini_fallbacks = (
            task_cfg.get("gemini_fallback_models") or gemini.get("batch_fallback_models")
            or config.get("GEMINI_FALLBACK_MODELS") or default_fallbacks
        )
    elif task == "channel_strategy":
        gemini_model = (
            task_cfg.get("gemini_model") or gemini.get("strategy_model")
            or config.get("GEMINI_MODEL") or default_gemini
        )
        gemini_fallbacks = (
            task_cfg.get("gemini_fallback_models")
            or config.get("GEMINI_FALLBACK_MODELS") or default_fallbacks
        )
    elif task == "metadata_editor":
        gemini_model = task_cfg.get("gemini_model") or gemini.get("metadata_model") or gemini.get("model") or DEFAULT_GEMINI_MODEL
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or gemini.get("fallback_models") or DEFAULT_GEMINI_FALLBACKS
    elif task == "comments":
        gemini_model = task_cfg.get("gemini_model") or gemini.get("comment_model") or gemini.get("model") or "gemini-3.1-flash-lite"
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or gemini.get("comment_fallback_models") or gemini.get("fallback_models") or ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    elif task == "daily_briefing":
        gemini_model = task_cfg.get("gemini_model") or gemini.get("briefing_model") or gemini.get("model") or "gemini-3.1-flash-lite"
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or gemini.get("briefing_fallback_models") or gemini.get("fallback_models") or ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    elif task == "metadata_gatekeeper":
        gemini_model = task_cfg.get("gemini_model") or gemini.get("gatekeeper_model") or config.get("GEMINI_GATEKEEPER_MODEL") or DEFAULT_GEMINI_MODEL
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or ["gemini-3.7-flash"]
    else:
        gemini_model = task_cfg.get("gemini_model") or gemini.get("model") or config.get("GEMINI_MODEL") or default_gemini
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or gemini.get("fallback_models") or default_fallbacks

    default_groq_model = DEFAULT_GROQ_STRATEGY_MODEL if task == "channel_strategy" else DEFAULT_GROQ_MODEL
    groq_model = task_cfg.get("groq_model") or groq.get("model") or config.get("GROQ_MODEL") or default_groq_model
    groq_fallbacks = task_cfg.get("groq_fallback_models") or groq.get("fallback_models") or (
        ["openai/gpt-oss-20b"] if task == "channel_strategy" else []
    )

    allow_model_fallbacks = _enabled(
        task_cfg.get("allow_model_fallbacks", ai.get("allow_model_fallbacks")),
        default=_enabled(config.get("AI_ALLOW_MODEL_FALLBACKS"), True),
    )
    available_provider_count = sum(bool(value) for value in (gemini_key, groq_key, openrouter_available))
    cross_default = available_provider_count > 1
    allow_cross_provider_fallback = _enabled(
        task_cfg.get("allow_cross_provider_fallback", ai.get("allow_cross_provider_fallback")),
        default=_enabled(config.get("AI_ALLOW_CROSS_PROVIDER_FALLBACK"), cross_default),
    )


    # Production routing follows the task-specific evidence-led sequence from
    # the registry. Saved model settings may reorder models within each provider,
    # but they cannot reorder providers or add a provider excluded for this task.
    require_json = bool(TASK_OPTIONS.get(task, TASK_OPTIONS["default"]).get("json_mode", False))
    ranked_model_order = get_task_ranked_model_candidates(task, require_json=require_json)
    configured_order = task_cfg.get("model_order")
    if isinstance(configured_order, (list, tuple)) and configured_order:
        parsed_order = []
        for item in configured_order:
            if isinstance(item, Mapping):
                candidate_provider = str(item.get("provider") or "").strip().lower()
                candidate_model = str(item.get("model") or item.get("model_id") or "").strip()
            elif isinstance(item, str) and ":" in item:
                candidate_provider, candidate_model = item.split(":", 1)
                candidate_provider = candidate_provider.strip().lower()
                candidate_model = candidate_model.strip()
            else:
                continue
            if candidate_provider not in {"gemini", "groq", "openrouter"}:
                continue
            if is_model_eligible(candidate_provider, candidate_model, task, require_json=require_json):
                pair = (candidate_provider, candidate_model)
                if pair not in parsed_order:
                    parsed_order.append(pair)
        if parsed_order:
            # Keep the provider sequence exactly as selected for this task.
            # Owners may reorder the exact models within each provider, while a
            # saved preference cannot promote a weak provider or re-enable one
            # deliberately omitted from the task's evidence-led candidate list.
            provider_sequence = []
            for ranked_provider, _ranked_model in ranked_model_order:
                if ranked_provider not in provider_sequence:
                    provider_sequence.append(ranked_provider)
            grouped_order = []
            for ranked_provider in provider_sequence:
                provider_models = [
                    pair for pair in parsed_order if pair[0] == ranked_provider
                ]
                provider_models.extend(
                    pair for pair in ranked_model_order
                    if pair[0] == ranked_provider and pair not in provider_models
                )
                grouped_order.extend(provider_models)
            ranked_model_order = grouped_order

    configured_keys = {
        "gemini": bool(gemini_key),
        "groq": bool(groq_key),
        "openrouter": bool(openrouter_available),
    }
    ranked_model_order = [
        (candidate_provider, candidate_model)
        for candidate_provider, candidate_model in ranked_model_order
        if configured_keys.get(candidate_provider, False)
    ]
    if not allow_cross_provider_fallback:
        ranked_model_order = [
            item for item in ranked_model_order if item[0] == provider
        ]
    if not allow_model_fallbacks:
        # Keep only each provider's best-ranked candidate, preserving the
        # global model capability order across providers.
        seen_providers = set()
        ranked_model_order = [
            item for item in ranked_model_order
            if not (item[0] in seen_providers or seen_providers.add(item[0]))
        ]

    # The registry-backed task order is the source of truth for OpenRouter.
    # Ignore stale, paid, unavailable, text-only, or task-ineligible preferences
    # and expose only models that will actually be attempted by this profile.
    require_json = bool(TASK_OPTIONS.get(task, TASK_OPTIONS["default"]).get("json_mode", False))
    eligible_openrouter_models = [
        model_id for candidate_provider, model_id in ranked_model_order
        if candidate_provider == "openrouter"
    ]
    ignored_openrouter_models = [
        model_id for model_id in configured_openrouter_models
        if not is_model_eligible("openrouter", model_id, task, require_json=require_json)
    ]
    if openrouter_available and ignored_openrouter_models:
        logger.warning(
            "Ignoring ineligible OpenRouter preference(s) for task %s: %s",
            task,
            ", ".join(ignored_openrouter_models),
        )
    openrouter_model = eligible_openrouter_models[0] if eligible_openrouter_models else ""
    openrouter_fallbacks = eligible_openrouter_models[1:]

    options = dict(TASK_OPTIONS.get(task, TASK_OPTIONS["default"]))
    options.update(_mapping(ai.get("defaults")))
    options.update(_mapping(task_cfg.get("generation")))
    if "max_output_tokens" in task_cfg:
        options["max_output_tokens"] = task_cfg["max_output_tokens"]
    if "thinking_level" in task_cfg:
        options["thinking_level"] = task_cfg["thinking_level"]

    return {
        "task": task,
        "provider": provider,
        "allow_model_fallbacks": allow_model_fallbacks,
        "allow_cross_provider_fallback": allow_cross_provider_fallback,
        "gemini_key": str(gemini_key or ""),
        "gemini_model": str(gemini_model or default_gemini),
        "gemini_fallbacks": _model_list(gemini_fallbacks) if allow_model_fallbacks else [],
        "groq_key": str(groq_key or ""),
        "groq_model": str(groq_model or default_groq_model),
        "groq_fallbacks": _model_list(groq_fallbacks) if allow_model_fallbacks else [],
        "openrouter_key": openrouter_key,
        "openrouter_enabled": openrouter_enabled,
        "openrouter_private_data_approved": openrouter_private_data_approved,
        "openrouter_available": openrouter_available,
        "openrouter_model": openrouter_model,
        "openrouter_fallbacks": openrouter_fallbacks if allow_model_fallbacks else [],
        "model_order": ranked_model_order,
        "routing_mode": "capability_ranked",
        "generation": options,
    }


def _record_ai_usage(
    task: str, provider: str, model: str, status: str, started: float,
    error: str = "", actual_tokens: int | None = None,
    status_code: int | None = None, error_code: str = "",
    recoverable: bool | None = None,
) -> None:
    """Emit safe provider telemetry; never persist prompts, responses, or credentials."""
    fields = {
        "task": task,
        "provider": provider,
        "model": model,
        "status": status,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }
    if error:
        fields["error_type"] = error[:80]
    if status_code is not None:
        fields["status_code"] = int(status_code)
    if error_code:
        fields["error_code"] = str(error_code)[:80]
    if recoverable is not None:
        fields["recoverable"] = bool(recoverable)
    if actual_tokens is not None:
        fields["actual_tokens"] = int(actual_tokens)
    logger.info("ai_usage %s", json.dumps(fields, separators=(",", ":")))


class LLMCompletion(str):
    """String-compatible completion carrying provider-reported usage metadata."""
    def __new__(cls, value: str, usage: dict | None = None):
        instance = super().__new__(cls, value)
        instance.usage = usage if isinstance(usage, dict) else {}
        return instance


def _actual_token_count(usage: Any) -> int | None:
    if not isinstance(usage, dict):
        return None
    for key in ("totalTokenCount", "total_tokens", "totalTokens"):
        value = usage.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return max(0, int(value))
    input_tokens = usage.get("promptTokenCount", usage.get("prompt_tokens"))
    output_tokens = usage.get("candidatesTokenCount", usage.get("completion_tokens"))
    thinking_tokens = usage.get("thoughtsTokenCount", usage.get("reasoning_tokens", 0))
    if isinstance(input_tokens, (int, float)) and isinstance(output_tokens, (int, float)):
        return max(0, int(input_tokens) + int(output_tokens) + int(thinking_tokens or 0))
    return None


class LLMError(Exception):
    """Base exception for LLM provider errors with safe structured diagnostics."""
    def __init__(
        self,
        message: str,
        provider: str = "",
        status_code: Optional[int] = None,
        recoverable: bool = False,
        error_code: Optional[str] = None,
        metadata: Optional[Mapping[str, Any]] = None,
        response_headers: Optional[Mapping[str, Any]] = None,
    ):
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.recoverable = recoverable
        self.error_code = str(error_code or "").strip()
        self.metadata = dict(metadata or {})
        self.response_headers = dict(response_headers or {})


def _clean_json_text(text: str) -> str:
    """Extract raw JSON text from markdown fences or mixed output."""
    t = text.strip()
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", t, re.DOTALL)
    if match:
        return match.group(1).strip()
    first_brace = t.find("{")
    last_brace = t.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        return t[first_brace : last_brace + 1].strip()
    return t


def parse_proposal_json(raw_text: str) -> Optional[Dict[str, Any]]:
    """Parse and validate structured proposal fields."""
    try:
        clean = _clean_json_text(raw_text)
        data = json.loads(clean)
        if not isinstance(data, dict):
            return None
        title = str(data.get("title", "")).strip()
        description = str(data.get("description", "")).strip()
        tags = data.get("tags", [])
        if not isinstance(tags, list):
            tags = [t.strip() for t in str(tags).split(",") if t.strip()]
        tags = [str(t).strip() for t in tags if str(t).strip()]
        rationale = str(data.get("rationale", "")).strip()
        variants = data.get("variants", [])

        if not title:
            return None

        return {
            "title": title,
            "description": description,
            "tags": tags,
            "rationale": rationale or "Grounded in video metadata and evidence.",
            "variants": variants if isinstance(variants, list) else [],
        }
    except Exception:
        return None


def call_groq_api(
    api_key: str,
    model: str,
    prompt: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    *,
    max_completion_tokens: int = 2048,
    temperature: float = 0.2,
    reasoning_effort: str = "low",
    json_mode: bool = False,
) -> LLMCompletion:
    """Execute a bounded Groq chat completion request."""
    if not api_key:
        raise LLMError("Groq API key not configured.", provider="groq", recoverable=True)

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_completion_tokens": max_completion_tokens,
    }
    if reasoning_effort in {"low", "medium", "high"}:
        payload["reasoning_effort"] = reasoning_effort
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        response = requests.post(
            GROQ_ENDPOINT,
            headers={
                "Authorization": f"Bearer {api_key.strip()}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
    except requests.Timeout:
        raise LLMError(f"Groq request timed out after {timeout}s.", provider="groq", recoverable=True)
    except requests.RequestException as error:
        raise LLMError(f"Groq network error: {type(error).__name__}", provider="groq", recoverable=True)

    if response.status_code == 200:
        try:
            data = response.json()
            choices = data.get("choices", [])
            if choices and isinstance(choices[0].get("message"), dict):
                content = choices[0]["message"].get("content", "")
                if content:
                    return LLMCompletion(str(content), data.get("usage"))
        except (ValueError, TypeError, KeyError, IndexError):
            pass
        raise LLMError("Groq returned an empty or invalid completion.", provider="groq", recoverable=True)

    error_code = ""
    try:
        error_payload = response.json()
        provider_error = error_payload.get("error") if isinstance(error_payload, dict) else None
        if isinstance(provider_error, dict):
            error_code = str(provider_error.get("code") or provider_error.get("status") or "").strip()
    except (TypeError, ValueError):
        pass

    # Groq can return HTTP 400 when a model's constrained JSON generation fails.
    # That is a model-output failure, not a bad caller configuration: continue
    # through the remaining task-ranked candidates rather than terminating early.
    recoverable = (
        response.status_code in {404, 408, 413, 429, 500, 502, 503, 504}
        or (response.status_code == 400 and error_code == "json_validate_failed")
    )
    msg = f"Groq HTTP {response.status_code}: {response.text[:200]}"
    raise LLMError(
        msg, provider="groq", status_code=response.status_code,
        recoverable=recoverable, error_code=error_code,
    )

def call_gemini_api(
    api_key: str,
    model: str,
    prompt: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    *,
    thinking_level: str = "LOW",
    max_output_tokens: int = 2048,
    temperature: float = 0.2,
    response_mime_type: str = "",
) -> LLMCompletion:
    """Execute a Gemini generateContent request with task-specific reasoning limits."""
    if not api_key:
        raise LLMError("Gemini API key not configured.", provider="gemini", recoverable=True)

    allowed_levels = {"MINIMAL", "LOW", "MEDIUM", "HIGH"}
    level = str(thinking_level or "LOW").upper()
    if level not in allowed_levels:
        level = "LOW"
    url = GEMINI_ENDPOINT.format(model=model)
    generation_config = {
        "temperature": float(temperature),
        "maxOutputTokens": max(256, min(int(max_output_tokens), 16_384)),
        "thinkingConfig": {"thinkingLevel": level},
    }
    if response_mime_type in {"application/json", "text/plain"}:
        generation_config["responseMimeType"] = response_mime_type
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": generation_config,
    }
    try:
        response = None
        # One bounded retry for transient Google service overload. Do not retry
        # quota/auth/client failures; the task router will move to the next
        # eligible model/provider instead.
        for attempt in range(2):
            response = requests.post(
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key.strip()},
                json=payload,
                timeout=timeout,
            )
            if response.status_code not in {502, 503, 504} or attempt == 1:
                break
            time.sleep(1)
    except requests.Timeout:
        raise LLMError(f"Gemini request timed out after {timeout}s.", provider="gemini", recoverable=True)
    except requests.RequestException as error:
        raise LLMError(f"Gemini network error: {type(error).__name__}", provider="gemini", recoverable=True)

    if response.status_code == 200:
        try:
            data = response.json()
            candidates = data.get("candidates", [])
            if candidates and isinstance(candidates[0].get("content"), dict):
                parts = candidates[0]["content"].get("parts", [])
                content = "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
                finish_reason = str(candidates[0].get("finishReason") or "")
                if content and finish_reason != "MAX_TOKENS":
                    return LLMCompletion(content, data.get("usageMetadata"))
                if finish_reason == "MAX_TOKENS":
                    raise LLMError(
                        "Gemini output reached maxOutputTokens and may be incomplete.",
                        provider="gemini", recoverable=True,
                    )
        except LLMError:
            raise
        except (ValueError, TypeError, KeyError, IndexError):
            pass
        raise LLMError("Gemini returned an empty or invalid completion.", provider="gemini", recoverable=True)

    error_code = ""
    try:
        error_payload = response.json()
        provider_error = error_payload.get("error") if isinstance(error_payload, dict) else None
        if isinstance(provider_error, dict):
            error_code = str(provider_error.get("status") or provider_error.get("code") or "").strip()
    except (TypeError, ValueError):
        pass
    recoverable = response.status_code in {404, 408, 429, 500, 502, 503, 504}
    msg = f"Gemini HTTP {response.status_code}: {response.text[:200]}"
    raise LLMError(
        msg, provider="gemini", status_code=response.status_code,
        recoverable=recoverable, error_code=error_code,
    )


def call_openrouter_api(
    api_key: str,
    model: str,
    prompt: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    *,
    max_completion_tokens: int = 2048,
    temperature: float = 0.2,
    json_mode: bool = False,
) -> LLMCompletion:
    """Call one explicitly allowlisted OpenRouter free model; never auto-route."""
    if not api_key:
        raise LLMError("OpenRouter API key not configured.", provider="openrouter", recoverable=True)
    if model not in OPENROUTER_FREE_MODEL_ALLOWLIST or not model.endswith(":free"):
        raise LLMError(
            "OpenRouter model rejected: only exact allowlisted free model IDs are permitted.",
            provider="openrouter", recoverable=False,
        )

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max(256, min(int(max_completion_tokens), 16_384)),
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        response = requests.post(
            OPENROUTER_ENDPOINT,
            headers={
                "Authorization": f"Bearer {api_key.strip()}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://youtube-strategist-gvysp46objgfmgmdemckwe.streamlit.app",
                "X-Title": "AI Simplified Lab YouTube Strategist",
            },
            json=payload,
            timeout=timeout,
        )
    except requests.Timeout:
        raise LLMError(
            f"OpenRouter request timed out after {timeout}s.",
            provider="openrouter", recoverable=True,
        )
    except requests.RequestException as error:
        raise LLMError(
            f"OpenRouter network error: {type(error).__name__}",
            provider="openrouter", recoverable=True,
        )

    if response.status_code == 200:
        try:
            data = response.json()
            choices = data.get("choices", [])
            if choices and isinstance(choices[0].get("message"), dict):
                content = choices[0]["message"].get("content", "")
                if isinstance(content, list):
                    content = "".join(
                        str(part.get("text") or "")
                        for part in content if isinstance(part, dict)
                    )
                if content:
                    return LLMCompletion(str(content), data.get("usage"))
        except (ValueError, TypeError, KeyError, IndexError):
            pass
        raise LLMError(
            "OpenRouter returned an empty or invalid completion.",
            provider="openrouter", recoverable=True,
        )

    # A 402 can mean free inference is unavailable for this account. It is
    # recoverable only by trying another already-configured free provider.
    # The router never changes this model ID or enables paid routing.
    recoverable = response.status_code in {402, 404, 408, 413, 429, 500, 502, 503, 504}
    error_code = ""
    diagnostic_metadata: dict[str, Any] = {}
    response_headers: dict[str, Any] = {}
    provider_message = ""
    try:
        error_payload = response.json()
        provider_error = error_payload.get("error") if isinstance(error_payload, dict) else None
        if isinstance(provider_error, dict):
            error_code = str(provider_error.get("code") or provider_error.get("status") or "").strip()
            provider_message = str(provider_error.get("message") or "").strip()
            raw_metadata = provider_error.get("metadata")
            if isinstance(raw_metadata, dict):
                for key in ("limit_source", "provider_name", "remedy_hint", "reason"):
                    value = raw_metadata.get(key)
                    if value is not None:
                        diagnostic_metadata[key] = str(value)[:300]
                raw_provider_error = str(raw_metadata.get("raw") or "").strip()
                if raw_provider_error:
                    diagnostic_metadata["raw_provider_error"] = raw_provider_error[:300]
                    raw_lower = raw_provider_error.casefold()
                    if (
                        not diagnostic_metadata.get("limit_source")
                        and "upstream" in raw_lower
                        and ("rate limit" in raw_lower or "rate-limited" in raw_lower or "at capacity" in raw_lower)
                    ):
                        diagnostic_metadata["limit_source"] = "upstream_provider_shared_pool"
                nested_headers = raw_metadata.get("headers")
                if isinstance(nested_headers, dict):
                    for key in ("X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset"):
                        if nested_headers.get(key) is not None:
                            diagnostic_metadata[key.lower().replace("-", "_")] = str(nested_headers[key])[:80]
    except (TypeError, ValueError):
        provider_message = str(response.text or "").strip()

    for header_name in ("Retry-After", "X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset"):
        value = response.headers.get(header_name)
        if value is not None:
            response_headers[header_name.lower().replace("-", "_")] = str(value)[:80]

    detail = (
        diagnostic_metadata.get("raw_provider_error")
        or provider_message
        or f"request rejected (HTTP {response.status_code})"
    )
    message = f"OpenRouter HTTP {response.status_code}: {detail[:260]}"
    limit_source = diagnostic_metadata.get("limit_source")
    provider_name = diagnostic_metadata.get("provider_name")
    if limit_source:
        message += f" [limit_source={limit_source}]"
    if provider_name:
        message += f" [upstream_provider={provider_name}]"
    if response.status_code == 402:
        message += " (free inference unavailable; no paid model or credit purchase will be attempted)"
    raise LLMError(
        message,
        provider="openrouter",
        status_code=response.status_code,
        recoverable=recoverable,
        error_code=error_code,
        metadata=diagnostic_metadata,
        response_headers=response_headers,
    )


class LLMRouter:
    """Task-aware, capability-ranked free-model gateway with budget-aware fallbacks."""

    def __init__(self, secrets: Dict[str, Any], task: str = "default"):
        self.config = dict(secrets or {})
        self.profile = resolve_ai_profile(self.config, task=task)
        self.task = task
        self.primary_provider = self.profile["provider"]
        self.allow_cross_provider_fallback = self.profile["allow_cross_provider_fallback"]
        self.groq_key = self.profile["groq_key"]
        self.groq_model = self.profile["groq_model"]
        self.groq_fallbacks = list(self.profile["groq_fallbacks"])
        self.gemini_key = self.profile["gemini_key"]
        self.gemini_model = self.profile["gemini_model"]
        self.gemini_fallbacks = list(self.profile["gemini_fallbacks"])
        self.openrouter_key = self.profile["openrouter_key"]
        self.openrouter_model = self.profile["openrouter_model"]
        self.openrouter_fallbacks = list(self.profile["openrouter_fallbacks"])
        self.openrouter_available = self.profile["openrouter_available"]
        self.generation = self.profile["generation"]
        self.usage_budget = AIUsageBudget(self.config)
        if self.openrouter_available and not self.usage_budget.enabled:
            raise ValueError(
                "OpenRouter requires the shared Supabase AI usage ledger to enforce its free-tier request cap. "
                "Apply the OpenRouter ledger migration and configure the existing Supabase service credentials first."
            )

    def generate(
        self,
        prompt: str,
        *,
        response_validator: Optional[Callable[[str], Any]] = None,
        progress_callback: Optional[Callable[[dict], None]] = None,
    ) -> Tuple[str, str, str]:
        """Try task-ranked free models across providers, enforcing budgets per model.

        The ordered list is capability/task-fit based. Provider names only select
        the correct API adapter and usage ledger; they do not define fallback order.
        """
        providers = {
            "gemini": ("Gemini", self.gemini_key, "gemini"),
            "groq": ("Groq", self.groq_key, "groq"),
            "openrouter": ("OpenRouter", self.openrouter_key, "openrouter"),
        }
        model_order = list(self.profile.get("model_order") or [])
        if not model_order:
            raise LLMError(
                "No configured free model in the task capability ranking has an available provider key. "
                + "task=" + self.task + ", cross_provider_fallback="
                + str(self.allow_cross_provider_fallback)
            )

        timeout_seconds = max(
            5, min(int(self.generation.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)), 300)
        )
        errors: list[str] = []
        exhausted_providers: set[str] = set()
        for provider_id, model in model_order:
            if provider_id in exhausted_providers:
                continue
            provider_name, api_key, ledger_provider = providers[provider_id]
            if not api_key:
                continue

            model_record = get_model_record(provider_id, model) or {}
            provider_limits = model_record.get("limits") or {}
            tokens_per_minute = int(provider_limits.get("tpm") or 0)
            requested_output = int(self.generation.get("max_output_tokens", 2048))
            estimated_request_tokens = _estimate_conservative_tokens(prompt) + requested_output
            if tokens_per_minute and estimated_request_tokens > tokens_per_minute:
                errors.append(
                    provider_name + " (" + model + "): skipped before request because the "
                    + "estimated prompt plus output (" + f"{estimated_request_tokens:,}"
                    + " tokens) exceeds the model's listed per-minute ceiling ("
                    + f"{tokens_per_minute:,}" + " tokens)."
                )
                continue

            started = time.monotonic()
            reservation = None
            if progress_callback:
                try:
                    progress_callback({
                        "provider": provider_id, "phase": "connecting", "model": model,
                        "attempt": 1, "max_attempts": 1, "preview": "",
                        "chars_received": 0, "elapsed_seconds": 0,
                    })
                except Exception:
                    pass
            try:
                reservation = self.usage_budget.reserve(
                    ledger_provider, api_key, prompt,
                    int(self.generation.get("max_output_tokens", 2048)),
                )
            except AIUsageBudgetError as error:
                errors.append(provider_name + " (" + model + "): " + str(error))
                exhausted_providers.add(provider_id)
                continue

            try:
                if provider_id == "gemini":
                    completion = call_gemini_api(
                        api_key, model, prompt,
                        timeout=timeout_seconds,
                        thinking_level=str(self.generation.get("thinking_level", "LOW")),
                        max_output_tokens=int(self.generation.get("max_output_tokens", 2048)),
                        temperature=float(self.generation.get("temperature", 0.2)),
                        response_mime_type=str(self.generation.get("response_mime_type", "")),
                    )
                elif provider_id == "groq":
                    completion = call_groq_api(
                        api_key, model, prompt,
                        timeout=timeout_seconds,
                        max_completion_tokens=int(self.generation.get("max_output_tokens", 2048)),
                        temperature=float(self.generation.get("temperature", 0.2)),
                        reasoning_effort=str(self.generation.get("reasoning_effort", "low")),
                        json_mode=bool(self.generation.get("json_mode", False)),
                    )
                else:
                    completion = call_openrouter_api(
                        api_key, model, prompt,
                        timeout=timeout_seconds,
                        max_completion_tokens=int(self.generation.get("max_output_tokens", 2048)),
                        temperature=float(self.generation.get("temperature", 0.2)),
                        json_mode=bool(self.generation.get("json_mode", False)),
                    )

                raw_text = str(completion)
                actual_tokens = _actual_token_count(getattr(completion, "usage", None))
                if response_validator is not None:
                    try:
                        response_validator(raw_text)
                    except (ValueError, KeyError, IndexError, TypeError) as validation_error:
                        self.usage_budget.settle(reservation, actual_tokens)
                        reservation = None
                        _record_ai_usage(
                            self.task, provider_name, model, "invalid_response", started,
                            actual_tokens=actual_tokens,
                        )
                        errors.append(
                            provider_name + " (" + model + "): invalid structured response "
                            + "(" + type(validation_error).__name__ + ": "
                            + str(validation_error)[:220] + ")"
                        )
                        if progress_callback:
                            try:
                                progress_callback({
                                    "provider": provider_id, "phase": "invalid_response",
                                    "model": model, "preview": raw_text[-1200:],
                                    "chars_received": len(raw_text),
                                    "elapsed_seconds": round(time.monotonic() - started, 2),
                                })
                            except Exception:
                                pass
                        continue

                # Missing usage metadata is charged at the full reservation; do
                # not infer refunds from visible text because reasoning may be hidden.
                self.usage_budget.settle(reservation, actual_tokens)
                reservation = None
                _record_ai_usage(
                    self.task, provider_name, model, "success", started,
                    actual_tokens=actual_tokens,
                )
                if progress_callback:
                    try:
                        progress_callback({
                            "provider": provider_id, "phase": "validated",
                            "model": model, "preview": raw_text[-2400:],
                            "chars_received": len(raw_text),
                            "elapsed_seconds": round(time.monotonic() - started, 2),
                        })
                    except Exception:
                        pass
                return raw_text, provider_name, model

            except LLMError as error:
                reported_error_usage = _actual_token_count(getattr(error, "usage", None))
                if reported_error_usage is None and error.status_code in {400, 401, 403, 404, 429}:
                    reported_error_usage = 0
                self.usage_budget.settle(reservation, reported_error_usage)
                reservation = None
                _record_ai_usage(
                    self.task, provider_name, model, "error", started,
                    type(error).__name__, status_code=error.status_code,
                    error_code=error.error_code, recoverable=error.recoverable,
                )
                errors.append(provider_name + " (" + model + "): " + str(error))
                if not error.recoverable:
                    raise LLMError(
                        "Provider failed non-recoverably for task '" + self.task + "': " + str(error),
                        provider=provider_id, status_code=error.status_code, recoverable=False,
                    ) from error
            except Exception as error:
                if reservation is not None:
                    self.usage_budget.settle(reservation, None)
                    reservation = None
                _record_ai_usage(self.task, provider_name, model, "error", started, type(error).__name__)
                errors.append(
                    provider_name + " (" + model + "): "
                    + type(error).__name__ + ": " + str(error)[:180]
                )
                raise LLMError(
                    "Provider adapter failed unexpectedly for task '" + self.task + "'.",
                    provider=provider_id, recoverable=False,
                ) from error

        policy = (
            "routing_mode=capability_ranked, task=" + self.task
            + ", cross_provider_fallback=" + str(self.allow_cross_provider_fallback)
            + ", model_fallbacks=" + str(self.profile["allow_model_fallbacks"])
        )
        raise LLMError(
            "AI request failed under budget-aware model routing policy (" + policy + "). "
            + ("; ".join(errors) if errors else "No configured model key was available.")
        )

    def generate_structured_proposal(self, prompt: str) -> Tuple[Dict[str, Any], str, str]:
        """Generate metadata JSON, advancing the model chain on invalid structure."""
        validated_payload: Dict[str, Any] = {}

        def validate_proposal_response(raw_text: str):
            parsed = parse_proposal_json(raw_text)
            if not parsed:
                raise ValueError("The response did not contain valid metadata fields and a non-empty title.")
            validated_payload.clear()
            validated_payload.update(parsed)
            return parsed

        raw_text, provider, model = self.generate(
            prompt, response_validator=validate_proposal_response
        )
        parsed = validated_payload or parse_proposal_json(raw_text)
        if not parsed:
            # Retain the final fail-closed check for compatibility with adapters/mocks
            # that may not execute the response_validator callback.
            raise LLMError(
                "AI returned unstructured output that could not be parsed into valid metadata fields. "
                "Please refine your instruction in chat.",
                provider=provider,
                recoverable=True,
            )
        return parsed, provider, model
