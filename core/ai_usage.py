"""Shared, privacy-safe application-level AI usage budgets.

Budgets are app guardrails, not a mirror of a provider's external quota dashboard.
Only a SHA-256 API-key fingerprint is persisted; raw keys, prompts and responses
are never sent to Supabase.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
from datetime import datetime
from typing import Any
from collections.abc import Mapping
from zoneinfo import ZoneInfo

import requests

log = logging.getLogger("youtube-strategist.ai-budget")


class AIUsageBudgetError(RuntimeError):
    """Raised when an AI call cannot be reserved within the configured app budget."""


def _mapping(value: Any) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _int_setting(value: Any, default: int, minimum: int = 1, maximum: int = 10_000_000) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(parsed, maximum))


class AIUsageBudget:
    """Atomically reserve and settle daily provider token budgets through Supabase RPC."""

    DEFAULTS = {
        "gemini": {"requests": 60, "tokens": 80_000},
        "groq": {"requests": 30, "tokens": 40_000},
        # OpenRouter free variants are capped at 50 requests/day. Keep five
        # requests in reserve for manual use and never rely on paid credits.
        "openrouter": {"requests": 45, "tokens": 1_000_000},
    }

    def __init__(self, config: dict | None = None):
        config = _mapping(config)
        ai = _mapping(config.get("ai"))
        supabase = _mapping(config.get("supabase"))
        budgets = _mapping(ai.get("budgets"))
        self.timezone = str(
            budgets.get("timezone")
            or config.get("AI_USAGE_BUDGET_TIMEZONE")
            or os.getenv("AI_USAGE_BUDGET_TIMEZONE")
            or "Asia/Kolkata"
        )
        try:
            ZoneInfo(self.timezone)
        except Exception:
            self.timezone = "Asia/Kolkata"

        self.url = str(
            config.get("SUPABASE_URL")
            or supabase.get("url")
            or os.getenv("SUPABASE_URL")
            or ""
        ).rstrip("/")
        self.service_key = str(
            config.get("SUPABASE_SERVICE_ROLE_KEY")
            or supabase.get("service_role_key")
            or supabase.get("service_role")
            or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
            or ""
        )
        # If an owner explicitly enables budgets, keep the guard active even when
        # Supabase credentials are missing. reserve() will then fail closed instead
        # of silently allowing unmetered provider calls. When no explicit setting is
        # supplied, enable automatically only when the ledger credentials exist.
        enabled_setting = budgets.get("enabled", config.get("AI_USAGE_BUDGET_ENABLED"))
        self.enabled = _as_bool(enabled_setting, bool(self.url and self.service_key))
        self.fail_closed = _as_bool(
            budgets.get("fail_closed", config.get("AI_USAGE_BUDGET_FAIL_CLOSED")), True
        )
        self.limits = {}
        for provider in ("gemini", "groq", "openrouter"):
            source = _mapping(budgets.get(provider))
            prefix = f"AI_DAILY_BUDGET_{provider.upper()}"
            default = self.DEFAULTS[provider]
            self.limits[provider] = {
                "requests": _int_setting(
                    source.get("requests", config.get(f"{prefix}_REQUESTS", os.getenv(f"{prefix}_REQUESTS"))),
                    default["requests"],
                ),
                "tokens": _int_setting(
                    source.get("tokens", config.get(f"{prefix}_TOKENS", os.getenv(f"{prefix}_TOKENS"))),
                    default["tokens"],
                    maximum=2_000_000,
                ),
            }

    def reserve(self, provider: str, api_key: str, prompt: str, max_output_tokens: int) -> dict | None:
        """Reserve estimated prompt + maximum output tokens; return an opaque reservation."""
        provider = str(provider or "").strip().lower()
        if provider not in self.limits:
            raise AIUsageBudgetError(f"Unknown AI provider '{provider}'.")
        if not self.enabled:
            return None

        api_key = str(api_key or "").strip()
        if not api_key:
            raise AIUsageBudgetError(f"No {provider} API key is available for usage reservation.")

        # Reserve conservatively: provider-specific tokenizers differ and Unicode-heavy
        # metadata/transcripts often consume more tokens per character than English text.
        prompt_text = str(prompt or "")
        ascii_chars = sum(1 for char in prompt_text if ord(char) < 128)
        non_ascii_chars = len(prompt_text) - ascii_chars
        # Unicode-heavy transcripts/comments can tokenize less compactly than
        # English. Use a stricter estimate for those segments rather than assume
        # a fixed English characters-per-token ratio.
        prompt_tokens = max(
            1,
            math.ceil(ascii_chars / 3.0 + non_ascii_chars / 1.5),
        )
        output_tokens = _int_setting(max_output_tokens, 1024, maximum=32_768)
        reserved_tokens = prompt_tokens + output_tokens
        fingerprint = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        usage_date = datetime.now(ZoneInfo(self.timezone)).date().isoformat()
        limits = self.limits[provider]
        payload = {
            "p_credential_fingerprint": fingerprint,
            "p_provider": provider,
            "p_usage_date": usage_date,
            "p_reserved_tokens": reserved_tokens,
            "p_max_requests": limits["requests"],
            "p_max_tokens": limits["tokens"],
        }
        try:
            response = requests.post(
                f"{self.url}/rest/v1/rpc/reserve_ai_usage",
                headers={
                    "apikey": self.service_key,
                    "Authorization": f"Bearer {self.service_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=10,
            )
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict) or result.get("allowed") is not True:
                reason = result.get("reason", "daily_budget_exhausted") if isinstance(result, dict) else "invalid_budget_response"
                raise AIUsageBudgetError(
                    f"{provider.title()} application daily budget reached ({reason}); "
                    "the router may try another configured provider."
                )
            return {
                "fingerprint": fingerprint,
                "provider": provider,
                "usage_date": usage_date,
                "reserved_tokens": reserved_tokens,
            }
        except AIUsageBudgetError:
            raise
        except Exception as error:
            log.warning("AI usage budget reservation unavailable (%s).", type(error).__name__)
            if self.fail_closed:
                raise AIUsageBudgetError(
                    "The AI usage budget service is unavailable; no provider request was sent."
                ) from error
            return None

    def get_usage(self, provider: str, api_key: str) -> dict | None:
        """Read today's app-wide usage for one provider credential without exposing it."""
        provider = str(provider or "").strip().lower()
        if provider not in self.limits or not self.enabled or not str(api_key or "").strip():
            return None
        fingerprint = hashlib.sha256(str(api_key).strip().encode("utf-8")).hexdigest()
        usage_date = datetime.now(ZoneInfo(self.timezone)).date().isoformat()
        try:
            response = requests.get(
                f"{self.url}/rest/v1/ai_usage_daily",
                headers={
                    "apikey": self.service_key,
                    "Authorization": f"Bearer {self.service_key}",
                    "Accept": "application/json",
                },
                params={
                    "credential_fingerprint": f"eq.{fingerprint}",
                    "provider": f"eq.{provider}",
                    "usage_date": f"eq.{usage_date}",
                    "select": "request_count,reserved_tokens,actual_tokens",
                    "limit": "1",
                },
                timeout=10,
            )
            response.raise_for_status()
            rows = response.json()
            row = rows[0] if isinstance(rows, list) and rows else {}
            requests_used = max(0, int(row.get("request_count") or 0))
            reserved = max(0, int(row.get("reserved_tokens") or 0))
            actual = max(0, int(row.get("actual_tokens") or 0))
            limits = self.limits[provider]
            tokens_used = reserved + actual
            return {
                "provider": provider,
                "usage_date": usage_date,
                "requests_used": requests_used,
                "requests_limit": limits["requests"],
                "requests_remaining": max(0, limits["requests"] - requests_used),
                "tokens_used": tokens_used,
                "reserved_tokens": reserved,
                "actual_tokens": actual,
                "tokens_limit": limits["tokens"],
                "tokens_remaining": max(0, limits["tokens"] - tokens_used),
            }
        except Exception as error:
            log.warning("Could not read AI usage status for %s (%s).", provider, type(error).__name__)
            return None

    def settle(self, reservation: dict | None, actual_tokens: int | None) -> None:
        """Release reserved capacity and account for actual usage when known."""
        if not reservation or not self.enabled:
            return
        reserved = _int_setting(reservation.get("reserved_tokens"), 0, minimum=0, maximum=2_000_000)
        # A timeout or broken stream may happen after the provider has processed
        # the request. When actual usage is unknown, charge the full reservation
        # rather than releasing capacity and accidentally overspending the cap.
        actual = (
            _int_setting(actual_tokens, 0, minimum=0, maximum=2_000_000)
            if actual_tokens is not None else reserved
        )
        payload = {
            "p_credential_fingerprint": reservation["fingerprint"],
            "p_provider": reservation["provider"],
            "p_usage_date": reservation["usage_date"],
            "p_reserved_tokens": reserved,
            "p_actual_tokens": actual,
        }
        try:
            response = requests.post(
                f"{self.url}/rest/v1/rpc/settle_ai_usage",
                headers={
                    "apikey": self.service_key,
                    "Authorization": f"Bearer {self.service_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=10,
            )
            response.raise_for_status()
        except Exception as error:
            # Reservation remains held, which is conservative: it cannot cause
            # the application to overspend the cap if reconciliation is unavailable.
            log.warning("Could not settle AI usage reservation (%s).", type(error).__name__)


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in {"1", "true", "yes", "on", "enabled"}
