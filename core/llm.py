"""Task-aware LLM provider clients with explicit, fail-closed routing policy."""

import json
import logging
import re
import time
from collections.abc import Mapping
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple

import requests

from core.prompts import REPAIR_PROMPT

GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_GEMINI_MODEL = "gemini-3.6-flash"
DEFAULT_GEMINI_FALLBACKS = [
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
]
DEFAULT_TIMEOUT_SECONDS = 30

logger = logging.getLogger("youtube-strategist.ai")


def _mapping(value: Any) -> Mapping:
    return value if isinstance(value, Mapping) else {}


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
        if name and re.fullmatch(r"[A-Za-z0-9._/-]+", name) and name not in result:
            result.append(name)
    return result


def resolve_ai_profile(secrets: Optional[Dict[str, Any]] = None, task: str = "default") -> Dict[str, Any]:
    """Resolve one explicit provider/model profile; fail closed on implicit fallbacks.

    Default policy is Gemini, one configured model, and no cross-provider fallback.
    Alternate models and providers are used only when their corresponding policy
    switches are explicitly enabled in [ai] Streamlit secrets.
    """
    config = _mapping(secrets or {})
    ai = _mapping(config.get("ai"))
    tasks = _mapping(ai.get("tasks"))
    task_cfg = _mapping(tasks.get(task))
    gemini = _mapping(config.get("gemini"))
    groq = _mapping(config.get("groq") or config.get("chatgroq"))

    provider = str(
        task_cfg.get("provider")
        or ai.get("provider")
        or config.get("AI_PROVIDER")
        or "gemini"
    ).strip().lower()
    if provider not in {"gemini", "groq"}:
        raise ValueError("AI provider must be explicitly set to 'gemini' or 'groq'.")

    allow_model_fallbacks = _enabled(
        task_cfg.get("allow_model_fallbacks", ai.get("allow_model_fallbacks")),
        default=_enabled(config.get("AI_ALLOW_MODEL_FALLBACKS"), False),
    )
    allow_cross_provider_fallback = _enabled(
        task_cfg.get("allow_cross_provider_fallback", ai.get("allow_cross_provider_fallback")),
        default=_enabled(config.get("AI_ALLOW_CROSS_PROVIDER_FALLBACK"), False),
    )

    if task in {"batch_metadata", "batch_parser"}:
        gemini_model = (
            task_cfg.get("gemini_model")
            or gemini.get("batch_model")
            or config.get("GEMINI_MODEL")
            or config.get("gemini_model")
            or "gemini-3.5-flash-lite"
        )
        gemini_fallbacks = (
            task_cfg.get("gemini_fallback_models")
            or gemini.get("batch_fallback_models")
            or config.get("GEMINI_FALLBACK_MODELS")
            or []
        )
    elif task == "channel_strategy":
        gemini_model = (
            task_cfg.get("gemini_model")
            or gemini.get("strategy_model")
            or config.get("GEMINI_MODEL")
            or "gemini-3.6-flash"
        )
        gemini_fallbacks = (
            task_cfg.get("gemini_fallback_models")
            or config.get("GEMINI_FALLBACK_MODELS")
            or []
        )
    elif task == "metadata_editor":
        gemini_model = task_cfg.get("gemini_model") or gemini.get("metadata_model") or gemini.get("model") or "gemini-3.6-flash"
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or gemini.get("fallback_models") or []
    elif task == "comments":
        gemini_model = task_cfg.get("gemini_model") or gemini.get("comment_model") or gemini.get("model") or "gemini-3.6-flash"
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or gemini.get("comment_fallback_models") or gemini.get("fallback_models") or []
    elif task == "daily_briefing":
        gemini_model = task_cfg.get("gemini_model") or gemini.get("briefing_model") or gemini.get("model") or "gemini-3.6-flash"
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or gemini.get("briefing_fallback_models") or gemini.get("fallback_models") or []
    elif task == "metadata_gatekeeper":
        gemini_model = task_cfg.get("gemini_model") or gemini.get("gatekeeper_model") or config.get("GEMINI_GATEKEEPER_MODEL") or "gemini-3-flash-preview"
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or []
    else:
        gemini_model = task_cfg.get("gemini_model") or gemini.get("model") or "gemini-3.6-flash"
        gemini_fallbacks = task_cfg.get("gemini_fallback_models") or gemini.get("fallback_models") or []

    groq_model = task_cfg.get("groq_model") or groq.get("model") or config.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL
    groq_fallbacks = task_cfg.get("groq_fallback_models") or groq.get("fallback_models") or []

    gemini_key = (
        gemini.get("api_key")
        or config.get("GEMINI_API_KEY")
        or config.get("gemini_api_key")
        or ""
    )
    groq_key = (
        groq.get("api_key")
        or config.get("GROQ_API_KEY")
        or config.get("groq_api_key")
        or config.get("CHATGROQ_API_KEY")
        or ""
    )

    return {
        "task": task,
        "provider": provider,
        "allow_model_fallbacks": allow_model_fallbacks,
        "allow_cross_provider_fallback": allow_cross_provider_fallback,
        "gemini_key": str(gemini_key or ""),
        "gemini_model": str(gemini_model or "gemini-3.6-flash"),
        "gemini_fallbacks": _model_list(gemini_fallbacks) if allow_model_fallbacks else [],
        "groq_key": str(groq_key or ""),
        "groq_model": str(groq_model or DEFAULT_GROQ_MODEL),
        "groq_fallbacks": _model_list(groq_fallbacks) if allow_model_fallbacks else [],
    }


def _record_ai_usage(task: str, provider: str, model: str, status: str, started: float, error: str = "") -> None:
    """Emit safe request telemetry without recording prompts, responses, or credentials."""
    fields = {
        "task": task,
        "provider": provider,
        "model": model,
        "status": status,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }
    if error:
        fields["error_type"] = error[:80]
    logger.info("ai_usage %s", json.dumps(fields, separators=(",", ":")))


class LLMError(Exception):
    """Base exception for LLM provider errors."""
    def __init__(self, message: str, provider: str = "", status_code: Optional[int] = None, recoverable: bool = False):
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.recoverable = recoverable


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
) -> str:
    """Execute Groq chat completion request."""
    if not api_key:
        raise LLMError("Groq API key not configured.", provider="groq", recoverable=True)

    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.4,
    }

    try:
        response = requests.post(
            GROQ_ENDPOINT,
            headers=headers,
            json=payload,
            timeout=timeout,
        )
    except requests.Timeout:
        raise LLMError(f"Groq request timed out after {timeout}s.", provider="groq", recoverable=True)
    except requests.RequestException as e:
        raise LLMError(f"Groq network error: {str(e)}", provider="groq", recoverable=True)

    if response.status_code == 200:
        data = response.json()
        choices = data.get("choices", [])
        if choices and "message" in choices[0]:
            return choices[0]["message"].get("content", "")
        raise LLMError("Groq returned empty completion.", provider="groq", recoverable=True)

    recoverable = response.status_code in {404, 408, 429, 500, 502, 503, 504}
    msg = f"Groq HTTP {response.status_code}: {response.text[:200]}"
    raise LLMError(msg, provider="groq", status_code=response.status_code, recoverable=recoverable)


def call_gemini_api(
    api_key: str,
    model: str,
    prompt: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """Execute Gemini generateContent request."""
    if not api_key:
        raise LLMError("Gemini API key not configured.", provider="gemini", recoverable=True)

    url = GEMINI_ENDPOINT.format(model=model)
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key.strip(),
    }
    payload = {
        "contents": [
            {"parts": [{"text": prompt}]}
        ],
        "generationConfig": {
            "temperature": 0.3,
            "thinkingConfig": {"thinkingLevel": "HIGH"},
        }
    }

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
    except requests.Timeout:
        raise LLMError(f"Gemini request timed out after {timeout}s.", provider="gemini", recoverable=True)
    except requests.RequestException as e:
        raise LLMError(f"Gemini network error: {str(e)}", provider="gemini", recoverable=True)

    if response.status_code == 200:
        data = response.json()
        candidates = data.get("candidates", [])
        if candidates and "content" in candidates[0]:
            parts = candidates[0]["content"].get("parts", [])
            if parts and "text" in parts[0]:
                return parts[0]["text"]
        raise LLMError("Gemini returned empty response.", provider="gemini", recoverable=True)

    recoverable = response.status_code in {404, 408, 429, 500, 502, 503, 504}
    msg = f"Gemini HTTP {response.status_code}: {response.text[:200]}"
    raise LLMError(msg, provider="gemini", status_code=response.status_code, recoverable=recoverable)


class LLMRouter:
    """Task-aware gateway with explicit provider and model fallback policy."""

    def __init__(self, secrets: Dict[str, Any], task: str = "default"):
        self.profile = resolve_ai_profile(secrets or {}, task=task)
        self.task = task
        self.primary_provider = self.profile["provider"]
        self.allow_cross_provider_fallback = self.profile["allow_cross_provider_fallback"]
        self.groq_key = self.profile["groq_key"]
        self.groq_model = self.profile["groq_model"]
        self.groq_fallbacks = list(self.profile["groq_fallbacks"])
        self.gemini_key = self.profile["gemini_key"]
        self.gemini_model = self.profile["gemini_model"]
        self.gemini_fallbacks = list(self.profile["gemini_fallbacks"])

    def generate(self, prompt: str) -> Tuple[str, str, str]:
        """Generate via the configured provider; fallbacks require explicit policy flags.

        Returns (generated_text, provider_name, model_used).
        """
        providers = {
            "groq": ("Groq", self.groq_key, self.groq_model, self.groq_fallbacks, call_groq_api),
            "gemini": ("Gemini", self.gemini_key, self.gemini_model, self.gemini_fallbacks, call_gemini_api),
        }
        order = [self.primary_provider]
        if self.allow_cross_provider_fallback:
            other = "groq" if self.primary_provider == "gemini" else "gemini"
            order.append(other)

        errors = []
        attempted = 0
        for provider_key in order:
            provider_name, api_key, primary_model, fallbacks, call = providers[provider_key]
            if not api_key:
                errors.append(f"{provider_name}: No API key configured.")
                continue
            for model in [primary_model, *[item for item in fallbacks if item != primary_model]]:
                attempted += 1
                started = time.monotonic()
                try:
                    response = call(api_key, model, prompt)
                    _record_ai_usage(self.task, provider_name, model, "success", started)
                    return response, provider_name, model
                except LLMError as error:
                    _record_ai_usage(self.task, provider_name, model, "error", started, type(error).__name__)
                    errors.append(f"{provider_name} ({model}): {error}")
                    if not error.recoverable:
                        break

        policy = (
            f"provider={self.primary_provider}, "
            f"cross_provider_fallback={self.allow_cross_provider_fallback}, "
            f"model_fallbacks={self.profile['allow_model_fallbacks']}"
        )
        raise LLMError(
            f"AI request failed under explicit routing policy ({policy}). "
            + ("; ".join(errors) if errors else "No API key configured for the selected provider.")
        )

    def generate_structured_proposal(self, prompt: str) -> Tuple[Dict[str, Any], str, str]:
        """Generate proposal and ensure structured output, with 1 repair retry on malformed JSON."""
        raw_text, provider, model = self.generate(prompt)
        parsed = parse_proposal_json(raw_text)

        if not parsed:
            # Attempt one repair round
            repair_prompt = f"{prompt}\n\n{REPAIR_PROMPT}\nRaw output to repair:\n{raw_text[:2000]}"
            raw_text, provider, model = self.generate(repair_prompt)
            parsed = parse_proposal_json(raw_text)

        if not parsed:
            raise LLMError(
                "AI returned unstructured output that could not be parsed into valid metadata fields. "
                "Please refine your instruction in chat.",
                provider=provider,
                recoverable=True,
            )

        return parsed, provider, model
