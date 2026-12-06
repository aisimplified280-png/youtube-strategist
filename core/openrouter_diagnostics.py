"""Owner-triggered OpenRouter free-model catalogue and access diagnostics.

All models receive one identical synthetic probe. This verifies catalogue listing,
zero-price metadata, API-key acceptance and current upstream availability without
sending YouTube channel data or attempting any paid model.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping

import requests

from core.ai_model_registry import get_free_model_ids, get_model_record
from core.ai_usage import AIUsageBudget, AIUsageBudgetError
from core.llm import LLMError, _actual_token_count, call_openrouter_api

log = logging.getLogger("youtube-strategist.openrouter-diagnostics")

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models?output_modalities=text"
ACCESS_CHECK_TABLE = "openrouter_model_access_checks"
ACCESS_CHECK_PROMPT = (
    "This is a synthetic API availability check. Return exactly this text and nothing else: "
    "OPENROUTER_ACCESS_OK"
)
MAX_OUTPUT_TOKENS = 64
CATALOG_TIMEOUT_SECONDS = 15
MODEL_TIMEOUT_SECONDS = 25
MIN_SECONDS_BETWEEN_MODEL_REQUESTS = 4.0


def _openrouter_key(config: Mapping[str, Any]) -> str:
    section = config.get("openrouter") if isinstance(config.get("openrouter"), Mapping) else {}
    return str(
        section.get("api_key")
        or config.get("OPENROUTER_API_KEY")
        or ""
    ).strip()


def _supabase_credentials(config: Mapping[str, Any]) -> tuple[str, str]:
    section = config.get("supabase") if isinstance(config.get("supabase"), Mapping) else {}
    url = str(config.get("SUPABASE_URL") or section.get("url") or "").strip().rstrip("/")
    key = str(
        config.get("SUPABASE_SERVICE_ROLE_KEY")
        or section.get("service_role_key")
        or section.get("service_role")
        or ""
    ).strip()
    return url, key


def _is_zero_price(value: Any) -> bool:
    try:
        return float(value) == 0.0
    except (TypeError, ValueError):
        return False


def _catalogue_models(session: Any = requests) -> dict[str, dict[str, Any]]:
    """Fetch the current public OpenRouter chat-model catalogue once."""
    response = session.get(OPENROUTER_MODELS_URL, timeout=CATALOG_TIMEOUT_SECONDS)
    response.raise_for_status()
    payload = response.json()
    models = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise RuntimeError("OpenRouter returned an invalid model catalogue.")
    result = {}
    for model in models:
        if isinstance(model, dict) and model.get("id"):
            result[str(model["id"])] = model
    return result


def _classify_error(error: LLMError) -> str:
    source = str((error.metadata or {}).get("limit_source") or "").casefold()
    if source == "upstream_provider_shared_pool":
        return "upstream_rate_limited"
    if source == "openrouter_free_tier_per_minute":
        return "account_minute_limited"
    if source == "openrouter_free_tier_daily":
        return "account_daily_limited"
    if error.status_code == 401:
        return "key_rejected"
    if error.status_code == 402:
        return "free_access_or_credits_required"
    if error.status_code == 403:
        return "forbidden"
    if error.status_code == 404:
        return "model_unavailable"
    if error.status_code == 429:
        return "rate_limited_source_unknown"
    if error.status_code in {408, 500, 502, 503, 504}:
        return "temporary_provider_failure"
    return "request_failed"


def _result_row(
    *,
    model_id: str,
    record: Mapping[str, Any],
    catalog_model: Mapping[str, Any] | None,
    status: str,
    batch_id: str,
    latency_ms: int | None = None,
    actual_tokens: int | None = None,
    http_status: int | None = None,
    limit_source: str = "",
    provider_name: str = "",
    error_code: str = "",
    error_message: str = "",
    response_excerpt: str = "",
) -> dict[str, Any]:
    pricing = catalog_model.get("pricing") if isinstance(catalog_model, Mapping) else {}
    pricing = pricing if isinstance(pricing, Mapping) else {}
    return {
        "batch_id": batch_id,
        "model_id": model_id,
        "model_name": str(record.get("name") or model_id),
        "catalog_listed": catalog_model is not None,
        "free_price": (
            _is_zero_price(pricing.get("prompt")) and _is_zero_price(pricing.get("completion"))
            if catalog_model is not None else False
        ),
        "supports_json": bool(record.get("supports_json", False)),
        "status": status,
        "http_status": http_status,
        "limit_source": limit_source[:120],
        "provider_name": provider_name[:160],
        "error_code": error_code[:120],
        "latency_ms": latency_ms,
        "actual_tokens": actual_tokens,
        "error_message": error_message[:700],
        "response_excerpt": response_excerpt[:180],
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def run_openrouter_model_access_sweep(
    config: Mapping[str, Any],
    *,
    catalogue_loader=None,
    completion_fn=None,
    budget_factory=AIUsageBudget,
    sleep_fn=time.sleep,
) -> dict[str, Any]:
    """Check every exact registry-allowlisted free model sequentially against one probe.

    The public catalogue is fetched once. Generation calls are serialized to avoid
    burst traffic against OpenRouter's shared free-tier limiter.
    """
    config = dict(config or {})
    batch_id = str(uuid.uuid4())
    api_key = _openrouter_key(config)
    if not api_key:
        raise ValueError("OPENROUTER_API_KEY is not configured.")

    loader = catalogue_loader or _catalogue_models
    complete = completion_fn or call_openrouter_api
    catalogue = loader()
    if not isinstance(catalogue, dict):
        raise RuntimeError("OpenRouter model catalogue did not return a model mapping.")

    model_ids = sorted(get_free_model_ids("openrouter"))
    budget = budget_factory(config)
    rows: list[dict[str, Any]] = []
    started = time.perf_counter()
    stopped_for_budget = False

    last_request_finished_at = 0.0
    for model_id in model_ids:
        record = get_model_record("openrouter", model_id) or {"id": model_id}
        catalog_model = catalogue.get(model_id)
        pricing = catalog_model.get("pricing") if isinstance(catalog_model, Mapping) else {}
        pricing = pricing if isinstance(pricing, Mapping) else {}

        if catalog_model is None:
            rows.append(_result_row(
                model_id=model_id, record=record, catalog_model=None,
                status="not_in_live_catalog", batch_id=batch_id,
                error_message="This exact model ID is absent from the current OpenRouter text-model catalogue.",
            ))
            continue

        if not (_is_zero_price(pricing.get("prompt")) and _is_zero_price(pricing.get("completion"))):
            rows.append(_result_row(
                model_id=model_id, record=record, catalog_model=catalog_model,
                status="not_confirmed_free", batch_id=batch_id,
                error_message="Current catalogue pricing is not zero for both prompt and completion.",
            ))
            continue

        if last_request_finished_at:
            elapsed_since_previous = time.monotonic() - last_request_finished_at
            remaining_spacing = MIN_SECONDS_BETWEEN_MODEL_REQUESTS - elapsed_since_previous
            if remaining_spacing > 0:
                sleep_fn(remaining_spacing)

        try:
            reservation = budget.reserve(
                "openrouter", api_key, ACCESS_CHECK_PROMPT, MAX_OUTPUT_TOKENS
            )
        except AIUsageBudgetError as error:
            stopped_for_budget = True
            rows.append(_result_row(
                model_id=model_id, record=record, catalog_model=catalog_model,
                status="budget_skipped", batch_id=batch_id,
                error_message=str(error),
            ))
            break

        if reservation is None:
            stopped_for_budget = True
            rows.append(_result_row(
                model_id=model_id, record=record, catalog_model=catalog_model,
                status="budget_unavailable", batch_id=batch_id,
                error_message="The shared AI usage budget did not create a reservation; no model request was sent.",
            ))
            break

        call_started = time.perf_counter()
        actual_tokens = None
        try:
            completion = complete(
                api_key,
                model_id,
                ACCESS_CHECK_PROMPT,
                timeout=MODEL_TIMEOUT_SECONDS,
                max_completion_tokens=MAX_OUTPUT_TOKENS,
                temperature=0,
                json_mode=False,
            )
            response_text = str(completion or "").strip()
            usage = getattr(completion, "usage", {})
            actual_tokens = _actual_token_count(usage)
            if not response_text:
                rows.append(_result_row(
                    model_id=model_id, record=record, catalog_model=catalog_model,
                    status="empty_response", batch_id=batch_id,
                    latency_ms=round((time.perf_counter() - call_started) * 1000),
                    actual_tokens=actual_tokens,
                    error_message="OpenRouter accepted the request but returned an empty completion.",
                ))
            else:
                rows.append(_result_row(
                    model_id=model_id, record=record, catalog_model=catalog_model,
                    status="working", batch_id=batch_id,
                    latency_ms=round((time.perf_counter() - call_started) * 1000),
                    actual_tokens=actual_tokens,
                    response_excerpt=response_text,
                ))
        except LLMError as error:
            if error.status_code in {400, 401, 402, 403, 404, 413, 429}:
                actual_tokens = 0
            metadata = error.metadata or {}
            headers = error.response_headers or {}
            rows.append(_result_row(
                model_id=model_id, record=record, catalog_model=catalog_model,
                status=_classify_error(error), batch_id=batch_id,
                latency_ms=round((time.perf_counter() - call_started) * 1000),
                actual_tokens=actual_tokens,
                http_status=error.status_code,
                limit_source=str(metadata.get("limit_source") or ""),
                provider_name=str(metadata.get("provider_name") or ""),
                error_code=error.error_code,
                error_message=str(error),
            ))
            if metadata.get("limit_source") in {
                "openrouter_free_tier_per_minute",
                "openrouter_free_tier_daily",
            }:
                # Free-variant limits are shared across models. Do not fan out more
                # requests after OpenRouter tells us that the account-wide cap is hit.
                stopped_for_budget = True
        except Exception as error:
            rows.append(_result_row(
                model_id=model_id, record=record, catalog_model=catalog_model,
                status="request_failed", batch_id=batch_id,
                latency_ms=round((time.perf_counter() - call_started) * 1000),
                error_message=f"{type(error).__name__}: {str(error)[:500]}",
            ))
        finally:
            budget.settle(reservation, actual_tokens)
            last_request_finished_at = time.monotonic()

        if stopped_for_budget:
            break

    # Models after an account-wide limiter is hit are not sent. Record that distinction.
    if stopped_for_budget:
        seen = {row["model_id"] for row in rows}
        for model_id in model_ids:
            if model_id in seen:
                continue
            record = get_model_record("openrouter", model_id) or {"id": model_id}
            catalog_model = catalogue.get(model_id)
            rows.append(_result_row(
                model_id=model_id, record=record, catalog_model=catalog_model,
                status="not_tested_budget_stopped", batch_id=batch_id,
                error_message="Not called because the OpenRouter app/shared free-tier budget stopped the sweep.",
            ))

    summary = {
        "batch_id": batch_id,
        "models_registered": len(model_ids),
        "catalog_listed": sum(1 for row in rows if row["catalog_listed"]),
        "working": sum(1 for row in rows if row["status"] == "working"),
        "upstream_rate_limited": sum(1 for row in rows if row["status"] == "upstream_rate_limited"),
        "account_limited": sum(1 for row in rows if row["status"] in {"account_minute_limited", "account_daily_limited"}),
        "not_tested": sum(1 for row in rows if row["status"] in {"not_tested_budget_stopped", "budget_skipped", "budget_unavailable"}),
        "elapsed_seconds": round(time.perf_counter() - started, 2),
        "results": rows,
    }
    persist_openrouter_access_checks(config, rows)
    return summary


def persist_openrouter_access_checks(
    config: Mapping[str, Any],
    rows: list[Mapping[str, Any]],
) -> bool:
    """Save access results with service-role access; never fail the test over history storage."""
    url, service_key = _supabase_credentials(config)
    if not url or not service_key or not rows:
        return False
    try:
        response = requests.post(
            f"{url}/rest/v1/{ACCESS_CHECK_TABLE}",
            headers={
                "apikey": service_key,
                "Authorization": f"Bearer {service_key}",
                "Content-Type": "application/json",
                "Prefer": "return=minimal",
            },
            json=[dict(row) for row in rows],
            timeout=15,
        )
        response.raise_for_status()
        return True
    except Exception as error:
        log.warning("Could not persist OpenRouter access diagnostics (%s).", type(error).__name__)
        return False


def load_latest_openrouter_access_checks(
    config: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Load the most recent owner-triggered OpenRouter model access sweep."""
    url, service_key = _supabase_credentials(config)
    if not url or not service_key:
        return []
    headers = {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Accept": "application/json",
    }
    try:
        latest = requests.get(
            f"{url}/rest/v1/{ACCESS_CHECK_TABLE}",
            headers=headers,
            params={
                "select": "batch_id,checked_at",
                "order": "checked_at.desc",
                "limit": "1",
            },
            timeout=10,
        )
        latest.raise_for_status()
        latest_rows = latest.json()
        if not isinstance(latest_rows, list) or not latest_rows:
            return []
        batch_id = str(latest_rows[0].get("batch_id") or "")
        if not batch_id:
            return []
        response = requests.get(
            f"{url}/rest/v1/{ACCESS_CHECK_TABLE}",
            headers=headers,
            params={
                "select": "batch_id,model_id,model_name,catalog_listed,free_price,supports_json,status,http_status,limit_source,provider_name,latency_ms,actual_tokens,error_code,error_message,response_excerpt,checked_at",
                "batch_id": f"eq.{batch_id}",
                "order": "model_id.asc",
                "limit": "50",
            },
            timeout=10,
        )
        response.raise_for_status()
        results = response.json()
        return results if isinstance(results, list) else []
    except (requests.RequestException, ValueError, TypeError):
        return []
