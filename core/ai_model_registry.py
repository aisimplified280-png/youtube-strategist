"""Curated, exact-ID registry of free API models verified on 2026-12-04.

This is a candidate catalog, not a claim that every model has been quality-tested.
Provider quotas and catalog availability can change; re-verify before promotion.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

REGISTRY_VERSION = "2026-12-05.1"
REGISTRY_VERIFIED_AT = "2026-12-04"

REGISTRY_SOURCES = {
    "gemini": "https://ai.google.dev/gemini-api/docs/pricing",
    "groq": "https://console.groq.com/docs/rate-limits",
    "groq_billing": "https://console.groq.com/docs/billing-faqs",
    "openrouter": "https://openrouter.ai/collections/free-models/",
    "openrouter_pricing": "https://openrouter.ai/pricing",
}

# Task tags express eligibility and task-fit capability hypotheses, not measured
# human-reviewed quality. Production ranking is intentionally cross-provider;
# benchmark scores can later validate or revise these initial rankings.
# supports_json is based on the provider/model interface capability snapshot.
MODEL_REGISTRY: dict[str, list[dict[str, Any]]] = {
    "gemini": [
        {"id": "gemini-3.8-flash", "name": "Gemini 3.8 Flash", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "general_reasoning"},
        {"id": "gemini-3.7-flash", "name": "Gemini 3.7 Flash", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "general_reasoning"},
        {"id": "gemini-3.6-flash", "name": "Gemini 3.6 Flash", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "general_reasoning"},
        {"id": "gemini-3.5-flash", "name": "Gemini 3.5 Flash", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "general_reasoning"},
        {"id": "gemini-3.5-flash-lite", "name": "Gemini 3.5 Flash-Lite", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "comments", "daily_briefing", "playlist", "default"], "role": "fast_structured"},
        {"id": "gemini-3.1-flash-lite", "name": "Gemini 3.1 Flash-Lite", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "comments", "daily_briefing", "playlist", "default"], "role": "fast_structured"},
        {"id": "gemini-2.5-pro", "name": "Gemini 2.5 Pro", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["channel_strategy", "retention", "playlist", "default"], "role": "deep_reasoning"},
        {"id": "gemini-2.5-flash", "name": "Gemini 2.5 Flash", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "general_reasoning"},
        {"id": "gemini-2.5-flash-lite", "name": "Gemini 2.5 Flash-Lite", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "comments", "daily_briefing", "playlist", "default"], "role": "fast_structured"},
    ],
    "groq": [
        {"id": "openai/gpt-oss-120b", "name": "GPT-OSS 120B", "tier": "free", "supports_json": True, "context_tokens": 131072, "limits": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000}, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "deep_reasoning"},
        {"id": "qwen/qwen3.8-27b", "name": "Qwen 3.8 27B", "tier": "free", "supports_json": True, "context_tokens": 131072, "limits": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000}, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "balanced_reasoning"},
        {"id": "openai/gpt-oss-20b", "name": "GPT-OSS 20B", "tier": "free", "supports_json": True, "context_tokens": 131072, "limits": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000}, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "fast_reasoning"},
        {"id": "openai/gpt-oss-safeguard-20b", "name": "GPT-OSS Safeguard 20B", "tier": "free", "supports_json": False, "context_tokens": 131072, "limits": {"rpm": 3, "rpd": 1000, "tpm": 2000, "tpd": 200000}, "tasks": ["safety_review"], "role": "safety_specialist", "router_eligible": False},
    ],
    "openrouter": [
        {"id": "baidu/ernie-5.5-flash-preview:free", "name": "ERNIE 5.5 Flash Preview", "tier": "free", "supports_json": True, "context_tokens": 1024000, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "structured_reasoning"},
        {"id": "google/gemma-4-31b-it:free", "name": "Gemma 4 31B IT", "tier": "free", "supports_json": True, "context_tokens": 262144, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "structured_reasoning"},
        {"id": "google/gemma-4-26b-a4b-it:free", "name": "Gemma 4 26B A4B IT", "tier": "free", "supports_json": True, "context_tokens": 262144, "tasks": ["batch_metadata", "batch_parser", "metadata_editor", "metadata_gatekeeper", "comments", "daily_briefing", "channel_strategy", "retention", "playlist", "default"], "role": "efficient_structured"},
        {"id": "nvidia/nemotron-3.5-super-vl:free", "name": "Nemotron 3.5 Super VL", "tier": "free", "supports_json": True, "context_tokens": 1000000, "tasks": ["metadata_editor", "channel_strategy", "retention", "playlist", "daily_briefing", "default"], "role": "reasoning_structured"},
        {"id": "particle-ai/particle-1:free", "name": "Particle-1", "tier": "free", "supports_json": True, "context_tokens": 1048576, "tasks": ["batch_metadata", "metadata_editor", "comments", "channel_strategy", "retention", "playlist", "daily_briefing", "default"], "role": "general_structured"},
        {"id": "~recursive/flint-latest:free", "name": "Recursive Flint Latest", "tier": "free", "supports_json": True, "context_tokens": 262144, "tasks": ["batch_metadata", "metadata_editor", "comments", "playlist", "daily_briefing", "default"], "role": "structured_general"},
        {"id": "recursive/flint-v1.1:free", "name": "Recursive Flint 1.1", "tier": "free", "supports_json": True, "context_tokens": 262144, "tasks": ["batch_metadata", "metadata_editor", "comments", "playlist", "daily_briefing", "default"], "role": "structured_general"},
        {"id": "liquid/lfm-3-1.7b:free", "name": "Liquid LFM3 1.7B", "tier": "free", "supports_json": True, "context_tokens": 262144, "tasks": ["batch_parser", "comments", "daily_briefing", "default"], "role": "small_fast"},
        {"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "name": "Nemotron 3 Ultra", "tier": "free", "supports_json": False, "context_tokens": 1000000, "tasks": ["daily_briefing", "default"], "role": "deep_reasoning_text"},
        {"id": "nvidia/nemotron-3.5-lightning:free", "name": "Nemotron 3.5 Lightning", "tier": "free", "supports_json": False, "context_tokens": 1000000, "tasks": ["daily_briefing", "default"], "role": "fast_text"},
        {"id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free", "name": "Nemotron 3 Nano Omni Reasoning", "tier": "free", "supports_json": False, "context_tokens": 256000, "tasks": ["daily_briefing", "default"], "role": "reasoning_text"},
    ],
}

# Within-provider benchmark shortlists. Cross-provider production routing uses
# TASK_MODEL_ROUTING_ORDER below; both are filtered through exact eligibility.
TASK_MODEL_PREFERENCES: dict[str, dict[str, tuple[str, ...]]] = {
    "batch_metadata": {
        "gemini": ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash"),
        "groq": ("qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"),
        "openrouter": ("baidu/ernie-5.5-flash-preview:free", "google/gemma-4-31b-it:free", "particle-ai/particle-1:free", "~recursive/flint-latest:free"),
    },
    "batch_parser": {
        "gemini": ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"),
        "groq": ("openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"),
        "openrouter": ("google/gemma-4-26b-a4b-it:free", "baidu/ernie-5.5-flash-preview:free", "liquid/lfm-3-1.7b:free"),
    },
    "metadata_editor": {
        "gemini": ("gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-2.5-flash"),
        "groq": ("qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"),
        "openrouter": ("baidu/ernie-5.5-flash-preview:free", "google/gemma-4-31b-it:free", "particle-ai/particle-1:free", "google/gemma-4-26b-a4b-it:free"),
    },
    "metadata_gatekeeper": {
        "gemini": ("gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"),
        "groq": ("openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"),
        "openrouter": ("baidu/ernie-5.5-flash-preview:free", "google/gemma-4-31b-it:free"),
    },
    "comments": {
        "gemini": ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"),
        "groq": ("openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"),
        "openrouter": ("google/gemma-4-26b-a4b-it:free", "baidu/ernie-5.5-flash-preview:free", "liquid/lfm-3-1.7b:free"),
    },
    "daily_briefing": {
        "gemini": ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.8-flash"),
        "groq": ("openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"),
        "openrouter": ("nvidia/nemotron-3.5-lightning:free", "nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free", "baidu/ernie-5.5-flash-preview:free"),
    },
    "channel_strategy": {
        "gemini": ("gemini-3.8-flash", "gemini-2.5-pro", "gemini-3.7-flash", "gemini-3.6-flash"),
        "groq": ("openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"),
        "openrouter": ("nvidia/nemotron-3.5-super-vl:free", "baidu/ernie-5.5-flash-preview:free", "google/gemma-4-31b-it:free", "particle-ai/particle-1:free"),
    },
    "retention": {
        "gemini": ("gemini-3.8-flash", "gemini-2.5-pro", "gemini-3.7-flash", "gemini-2.5-flash"),
        "groq": ("openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"),
        "openrouter": ("nvidia/nemotron-3.5-super-vl:free", "baidu/ernie-5.5-flash-preview:free", "google/gemma-4-31b-it:free"),
    },
    "playlist": {
        "gemini": ("gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.8-flash", "gemini-2.5-flash"),
        "groq": ("qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"),
        "openrouter": ("google/gemma-4-31b-it:free", "baidu/ernie-5.5-flash-preview:free", "google/gemma-4-26b-a4b-it:free", "particle-ai/particle-1:free"),
    },
    "default": {
        "gemini": ("gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"),
        "groq": ("openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"),
        "openrouter": ("baidu/ernie-5.5-flash-preview:free", "nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3.5-lightning:free"),
    },
}


def get_model_record(provider: str, model_id: str) -> dict[str, Any] | None:
    """Return a defensive copy of a model record by exact provider/model ID."""
    provider_key = str(provider or "").strip().lower()
    for record in MODEL_REGISTRY.get(provider_key, []):
        if record["id"] == str(model_id or "").strip():
            return deepcopy(record)
    return None


def get_free_model_ids(provider: str, *, router_eligible_only: bool = True) -> set[str]:
    """Return exact IDs verified as free; optionally omit specialist/non-chat endpoints."""
    provider_key = str(provider or "").strip().lower()
    return {
        record["id"]
        for record in MODEL_REGISTRY.get(provider_key, [])
        if record.get("tier") == "free"
        and (not router_eligible_only or record.get("router_eligible", True))
    }


def is_model_eligible(
    provider: str,
    model_id: str,
    task: str,
    *,
    require_json: bool = True,
) -> bool:
    """Fail closed unless an exact verified-free model supports the task/interface."""
    record = get_model_record(provider, model_id)
    if not record or record.get("tier") != "free" or not record.get("router_eligible", True):
        return False
    if task not in record.get("tasks", []):
        return False
    if require_json and not record.get("supports_json", False):
        return False
    return True



# Production candidate order is capability/task-fit based, not provider based.
# These are provisional task rankings until synthetic benchmarks have enough
# owner-reviewed scores to support empirical ranking. Each entry is
# (provider, exact_model_id); unsupported JSON/task combinations are filtered.
TASK_MODEL_ROUTING_ORDER: dict[str, tuple[tuple[str, str], ...]] = {
    "metadata_editor": (
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("gemini", "gemini-3.8-flash"),
        ("groq", "qwen/qwen3.8-27b"),
        ("openrouter", "google/gemma-4-31b-it:free"),
        ("groq", "openai/gpt-oss-120b"),
        ("openrouter", "particle-ai/particle-1:free"),
        ("gemini", "gemini-3.7-flash"),
        ("gemini", "gemini-3.6-flash"),
        ("groq", "openai/gpt-oss-20b"),
        ("openrouter", "google/gemma-4-26b-a4b-it:free"),
    ),
    "batch_metadata": (
        ("gemini", "gemini-3.8-flash"),
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("groq", "qwen/qwen3.8-27b"),
        ("openrouter", "google/gemma-4-31b-it:free"),
        ("groq", "openai/gpt-oss-120b"),
        ("openrouter", "particle-ai/particle-1:free"),
        ("gemini", "gemini-3.5-flash-lite"),
        ("groq", "openai/gpt-oss-20b"),
    ),
    "batch_parser": (
        ("gemini", "gemini-3.1-flash-lite"),
        ("openrouter", "google/gemma-4-26b-a4b-it:free"),
        ("groq", "openai/gpt-oss-20b"),
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("groq", "qwen/qwen3.8-27b"),
        ("gemini", "gemini-3.5-flash-lite"),
        ("openrouter", "liquid/lfm-3-1.7b:free"),
    ),
    "metadata_gatekeeper": (
        ("gemini", "gemini-3.8-flash"),
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("groq", "openai/gpt-oss-20b"),
        ("openrouter", "google/gemma-4-31b-it:free"),
        ("groq", "qwen/qwen3.8-27b"),
        ("gemini", "gemini-3.7-flash"),
    ),
    "comments": (
        ("gemini", "gemini-3.1-flash-lite"),
        ("openrouter", "google/gemma-4-26b-a4b-it:free"),
        ("groq", "openai/gpt-oss-20b"),
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("groq", "qwen/qwen3.8-27b"),
        ("gemini", "gemini-3.5-flash-lite"),
        ("openrouter", "liquid/lfm-3-1.7b:free"),
    ),
    "daily_briefing": (
        ("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free"),
        ("openrouter", "nvidia/nemotron-3.5-lightning:free"),
        ("gemini", "gemini-3.1-flash-lite"),
        ("groq", "openai/gpt-oss-120b"),
        ("openrouter", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"),
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("groq", "qwen/qwen3.8-27b"),
        ("gemini", "gemini-3.8-flash"),
    ),
    "channel_strategy": (
        ("openrouter", "nvidia/nemotron-3.5-super-vl:free"),
        ("groq", "openai/gpt-oss-120b"),
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("gemini", "gemini-3.8-flash"),
        ("groq", "qwen/qwen3.8-27b"),
        ("openrouter", "google/gemma-4-31b-it:free"),
        ("gemini", "gemini-2.5-pro"),
        ("groq", "openai/gpt-oss-20b"),
        ("openrouter", "particle-ai/particle-1:free"),
    ),
    "retention": (
        ("openrouter", "nvidia/nemotron-3.5-super-vl:free"),
        ("groq", "openai/gpt-oss-120b"),
        ("gemini", "gemini-3.8-flash"),
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("groq", "qwen/qwen3.8-27b"),
        ("openrouter", "google/gemma-4-31b-it:free"),
        ("gemini", "gemini-2.5-pro"),
        ("groq", "openai/gpt-oss-20b"),
    ),
    "playlist": (
        ("openrouter", "google/gemma-4-31b-it:free"),
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("gemini", "gemini-3.8-flash"),
        ("groq", "qwen/qwen3.8-27b"),
        ("openrouter", "particle-ai/particle-1:free"),
        ("groq", "openai/gpt-oss-120b"),
        ("gemini", "gemini-3.7-flash"),
        ("openrouter", "google/gemma-4-26b-a4b-it:free"),
    ),
    "default": (
        ("openrouter", "baidu/ernie-5.5-flash-preview:free"),
        ("gemini", "gemini-3.8-flash"),
        ("groq", "qwen/qwen3.8-27b"),
        ("openrouter", "google/gemma-4-31b-it:free"),
        ("groq", "openai/gpt-oss-120b"),
        ("openrouter", "particle-ai/particle-1:free"),
        ("gemini", "gemini-3.7-flash"),
        ("groq", "openai/gpt-oss-20b"),
    ),
}


def get_task_ranked_model_candidates(
    task: str,
    *,
    require_json: bool = True,
) -> list[tuple[str, str]]:
    """Return one capability-ranked sequence interleaving providers for a task."""
    task_key = str(task or "default").strip().lower()
    if task_key not in TASK_MODEL_ROUTING_ORDER:
        task_key = "default"
    preferred = TASK_MODEL_ROUTING_ORDER[task_key]
    result: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for provider, model_id in preferred:
        candidate = (provider, model_id)
        if candidate in seen:
            continue
        if is_model_eligible(
            provider, model_id, task_key, require_json=require_json
        ):
            result.append(candidate)
            seen.add(candidate)
    return result


def get_task_model_candidates(
    task: str,
    provider: str,
    *,
    require_json: bool = True,
) -> list[str]:
    """Return the ranked benchmark shortlist for one task/provider combination."""
    provider_key = str(provider or "").strip().lower()
    preferred = TASK_MODEL_PREFERENCES.get(task, {}).get(provider_key, ())
    return [
        model_id for model_id in preferred
        if is_model_eligible(provider_key, model_id, task, require_json=require_json)
    ]


def get_all_task_model_candidates(
    task: str,
    provider: str,
    *,
    require_json: bool = True,
) -> list[str]:
    """Return every registered free model eligible for a task, without ranking.

    This exhaustive list is for coverage-oriented benchmarking only. Production
    routing and preference-based candidate ordering remain unchanged.
    """
    provider_key = str(provider or "").strip().lower()
    task_key = str(task or "default").strip().lower()
    return sorted({
        str(record.get("id") or "").strip()
        for record in MODEL_REGISTRY.get(provider_key, [])
        if record.get("id")
        and is_model_eligible(
            provider_key,
            str(record.get("id") or ""),
            task_key,
            require_json=require_json,
        )
    })


def get_model_registry_snapshot() -> dict[str, Any]:
    """Return a serializable copy suitable for diagnostics or UI display."""
    return {
        "version": REGISTRY_VERSION,
        "verified_at": REGISTRY_VERIFIED_AT,
        "sources": dict(REGISTRY_SOURCES),
        "providers": deepcopy(MODEL_REGISTRY),
    }
