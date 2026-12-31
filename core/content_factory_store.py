"""Owner-scoped persistence helpers for Gemini's research-to-production roadmap.

Records are stored in the existing creator_memory_records table. The MCP service
passes only the authenticated owner's service-role store; no client secrets are
ever exposed to Gemini or the Streamlit browser.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit
from typing import Any


TABLE = "creator_memory_records"
PIPELINE_TYPE = "production_pipeline"
RADAR_TYPE = "research_radar"
AGENT_STAGES = frozenset({"idea", "research", "scripting", "recording", "ready_for_review"})
FORMATS = frozenset({"long", "short"})
TEXT_LIMITS = {
    "title": 140,
    "notes": 12000,
    "hook_text": 3000,
    "script": 50000,
    "visual_direction": 10000,
    "voiceover_language": 40,
    "thumbnail_brief": 8000,
    "planned_publish_date": 40,
}
PLAN_TEXT_FIELDS = tuple(TEXT_LIMITS)
PLAN_URL_FIELDS = (
    "drive_folder_url",
    "drive_script_url",
    "drive_assets_url",
    "drive_video_url",
)
PLAN_JSON_FIELDS = {
    "concepts": (list, 20),
    "storyboard": (list, 100),
    "metadata_package": (dict, 1),
    "research_sources": (list, 40),
}


class ContentFactoryValidationError(ValueError):
    """Invalid plan data must fail before it reaches persistent storage."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _text(value: Any, field: str, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise ContentFactoryValidationError(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise ContentFactoryValidationError(f"{field} must be text.")
    result = value.strip()
    if required and not result:
        raise ContentFactoryValidationError(f"{field} is required.")
    limit = TEXT_LIMITS.get(field, 12000)
    if len(result) > limit:
        raise ContentFactoryValidationError(f"{field} exceeds the {limit}-character limit.")
    return result


def _https_url(value: Any, field: str) -> str | None:
    if value is None or value == "":
        raise ContentFactoryValidationError(f"{field} is required.")
    if not isinstance(value, str) or len(value) > 2048:
        raise ContentFactoryValidationError(f"{field} must be an HTTPS URL under 2048 characters.")
    parsed = urlsplit(value.strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ContentFactoryValidationError(f"{field} must be a valid HTTPS URL.")
    return value.strip()


def _bounded_json(value: Any, field: str, expected_type: type, max_items: int) -> Any:
    if value is None:
        return None
    if not isinstance(value, expected_type):
        raise ContentFactoryValidationError(f"{field} must be a {expected_type.__name__}.")
    if expected_type is list and len(value) > max_items:
        raise ContentFactoryValidationError(f"{field} cannot contain more than {max_items} items.")
    if expected_type is list and any(not isinstance(item, dict) for item in value):
        raise ContentFactoryValidationError(f"Every item in {field} must be an object.")
    if expected_type is dict and len(value) > 80:
        raise ContentFactoryValidationError(f"{field} contains too many top-level fields.")
    return value


def normalize_plan_fields(fields: dict[str, Any], *, creating: bool = False) -> dict[str, Any]:
    """Validate a partial content-plan payload; approval and publication fields are immutable here."""
    if not isinstance(fields, dict):
        raise ContentFactoryValidationError("Content plan must be an object.")
    try:
        serialized_size = len(json.dumps(fields, ensure_ascii=False, default=str))
    except (TypeError, ValueError) as exc:
        raise ContentFactoryValidationError("Content plan fields must be JSON-serializable.") from exc
    if serialized_size > 250_000:
        raise ContentFactoryValidationError("A content plan update cannot exceed 250,000 characters.")
    reserved = {
        "owner_key", "owner_review_status", "approved_by", "approved_at",
        "uploaded_at", "published_at", "youtube_video_id", "youtube_write_result",
        "privacy_status", "publish_at",
    }
    forbidden = reserved.intersection(fields)
    if forbidden:
        raise ContentFactoryValidationError(
            "Gemini cannot set owner approval, upload, publishing, or YouTube write fields."
        )

    allowed = set(PLAN_TEXT_FIELDS) | set(PLAN_URL_FIELDS) | set(PLAN_JSON_FIELDS) | {
        "stage", "target_format", "estimated_duration_seconds",
    }
    unexpected = set(fields) - allowed
    if unexpected:
        raise ContentFactoryValidationError(
            "Unsupported content-plan fields: " + ", ".join(sorted(unexpected))
        )

    normalized: dict[str, Any] = {}
    for field in PLAN_TEXT_FIELDS:
        if field in fields:
            normalized[field] = _text(fields[field], field, required=(field == "title"))
    if "title" not in normalized and creating:
        raise ContentFactoryValidationError("title is required.")

    for field in PLAN_URL_FIELDS:
        if field in fields:
            normalized[field] = _https_url(fields[field], field)

    for field, (expected_type, maximum) in PLAN_JSON_FIELDS.items():
        if field in fields:
            normalized[field] = _bounded_json(fields[field], field, expected_type, maximum)

    if "target_format" in fields:
        target_format = str(fields.get("target_format") or "").strip().lower()
        if target_format not in FORMATS:
            raise ContentFactoryValidationError("target_format must be 'long' or 'short'.")
        normalized["target_format"] = target_format
    elif creating:
        normalized["target_format"] = "long"

    if "stage" in fields:
        stage = str(fields.get("stage") or "").strip().lower()
        if stage not in AGENT_STAGES:
            raise ContentFactoryValidationError(
                "Gemini may only use stages: idea, research, scripting, recording, ready_for_review. "
                "Owner-only upload and published stages are unavailable."
            )
        normalized["stage"] = stage
    elif creating:
        normalized["stage"] = "idea"

    if "estimated_duration_seconds" in fields:
        duration = fields["estimated_duration_seconds"]
        if duration is not None and (
            isinstance(duration, bool) or not isinstance(duration, int) or not 1 <= duration <= 7200
        ):
            raise ContentFactoryValidationError("estimated_duration_seconds must be an integer from 1 to 7200.")
        normalized["estimated_duration_seconds"] = duration

    return {key: value for key, value in normalized.items() if value is not None}


def _owner_record(store, record_type: str, record_key: str) -> dict | None:
    rows = store._request(
        "GET",
        TABLE,
        params={
            "owner_key": f"eq.{store.owner_key}",
            "record_type": f"eq.{record_type}",
            "record_key": f"eq.{record_key}",
            "select": "record_key,payload,created_at,updated_at",
            "limit": "1",
        },
    )
    return rows[0] if rows else None


def list_content_plans(store, *, limit: int = 50, stage: str | None = None) -> dict:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ContentFactoryValidationError("limit must be an integer between 1 and 100.")
    if stage and stage not in AGENT_STAGES | {"approved_to_upload", "uploaded", "published"}:
        raise ContentFactoryValidationError("Unknown content-plan stage.")
    params = {
        "owner_key": f"eq.{store.owner_key}",
        "record_type": f"eq.{PIPELINE_TYPE}",
        "select": "record_key,payload,created_at,updated_at",
        "order": "updated_at.desc",
        "limit": str(limit),
    }
    if stage:
        params["payload->>stage"] = f"eq.{stage}"
    rows = store._request("GET", TABLE, params=params)
    return {
        "plans": [
            {
                "id": row.get("record_key"),
                **(row.get("payload") if isinstance(row.get("payload"), dict) else {}),
                "created_at": row.get("created_at"),
                "updated_at": row.get("updated_at"),
            }
            for row in (rows or [])
        ],
        "returned": len(rows or []),
        "limit": limit,
        "stage_filter": stage,
        "note": "Plans are drafts. Owner approval, upload, scheduling and publishing are not performed by this service.",
    }


def save_content_plan(store, fields: dict[str, Any], *, plan_id: str | None = None) -> dict:
    key = str(plan_id or f"gemini-{uuid.uuid4().hex}")
    if len(key) > 100 or not all(ch.isalnum() or ch in "-_." for ch in key):
        raise ContentFactoryValidationError("plan_id must contain only letters, numbers, dots, dashes or underscores.")
    existing = _owner_record(store, PIPELINE_TYPE, key)
    normalized = normalize_plan_fields(fields, creating=not bool(existing))
    prior = existing.get("payload") if existing and isinstance(existing.get("payload"), dict) else {}
    if existing and (
        str(prior.get("owner_review_status") or "not_reviewed") != "not_reviewed"
        or str(prior.get("stage") or "") in {"approved_to_upload", "uploaded", "published"}
    ):
        raise ContentFactoryValidationError(
            "Gemini cannot revise a plan after an owner approval or upload milestone. "
            "The owner must request revisions in Content Factory first."
        )
    now = _now()
    payload = {
        **prior,
        **normalized,
        "id": key,
        "created_by": "gemini_mcp",
        "owner_review_status": prior.get("owner_review_status") or "not_reviewed",
        "created_at": prior.get("created_at") or now,
        "updated_at": now,
    }
    # Do not let an update made by Gemini move an owner-reviewed item backwards
    # or set any owner-only state. The allowed stage field above is pre-approval only.
    store._request(
        "POST",
        TABLE,
        params={"on_conflict": "owner_key,record_type,record_key"},
        payload={
            "owner_key": store.owner_key,
            "record_type": PIPELINE_TYPE,
            "record_key": key,
            "payload": payload,
            "updated_at": now,
        },
        prefer="resolution=merge-duplicates,return=minimal",
    )
    return {
        "id": key,
        "stage": payload.get("stage"),
        "target_format": payload.get("target_format"),
        "owner_review_status": payload.get("owner_review_status"),
        "saved": True,
        "updated": bool(existing),
        "message": "Saved to the owner-scoped Content Factory roadmap. No YouTube upload or publishing action occurred.",
    }


def update_content_plan(store, plan_id: str, fields: dict[str, Any]) -> dict:
    key = str(plan_id or "").strip()
    if not key or len(key) > 100 or not all(ch.isalnum() or ch in "-_." for ch in key):
        raise ContentFactoryValidationError("Provide a valid existing plan_id.")
    normalized = normalize_plan_fields(fields, creating=False)
    if not normalized:
        raise ContentFactoryValidationError("Provide at least one supported field to update.")
    existing = _owner_record(store, PIPELINE_TYPE, key)
    if not existing:
        raise KeyError("The requested content plan does not exist in this owner's roadmap.")
    prior = existing.get("payload") if isinstance(existing.get("payload"), dict) else {}
    if (
        str(prior.get("owner_review_status") or "not_reviewed") != "not_reviewed"
        or str(prior.get("stage") or "") in {"approved_to_upload", "uploaded", "published"}
    ):
        raise ContentFactoryValidationError(
            "Gemini cannot revise a plan after an owner approval or upload milestone. "
            "The owner must request revisions in Content Factory first."
        )
    payload = {**prior, **normalized, "id": key, "updated_at": _now()}
    store._request(
        "PATCH",
        TABLE,
        params={
            "owner_key": f"eq.{store.owner_key}",
            "record_type": f"eq.{PIPELINE_TYPE}",
            "record_key": f"eq.{key}",
        },
        payload={"payload": payload, "updated_at": payload["updated_at"]},
        prefer="return=minimal",
    )
    return {
        "id": key,
        "stage": payload.get("stage"),
        "updated": True,
        "owner_review_status": payload.get("owner_review_status") or "not_reviewed",
        "message": "Content plan updated. Owner approval and YouTube publishing remain manual.",
    }


def list_research_sources(store, *, limit: int = 50) -> dict:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ContentFactoryValidationError("limit must be an integer between 1 and 100.")
    rows = store._request(
        "GET",
        TABLE,
        params={
            "owner_key": f"eq.{store.owner_key}",
            "record_type": f"eq.{RADAR_TYPE}",
            "select": "record_key,payload,created_at,updated_at",
            "order": "updated_at.desc",
            "limit": str(limit),
        },
    )
    return {
        "sources": [
            {
                "id": row.get("record_key"),
                **(row.get("payload") if isinstance(row.get("payload"), dict) else {}),
                "created_at": row.get("created_at"),
                "updated_at": row.get("updated_at"),
            }
            for row in (rows or [])
        ],
        "returned": len(rows or []),
        "limit": limit,
    }


def save_research_source(
    store,
    *,
    title: str,
    source_url: str,
    category: str,
    summary: str,
    source_date: str = "",
    channel_relevance: str = "",
    video_angles: list[dict] | None = None,
) -> dict:
    title = _text(title, "title", required=True)
    source_url = _https_url(source_url, "source_url")
    category = _text(category, "category", required=True)
    summary = _text(summary, "summary", required=True)
    source_date = _text(source_date, "source_date") or ""
    channel_relevance = _text(channel_relevance, "channel_relevance") or ""
    video_angles = _bounded_json(video_angles or [], "video_angles", list, 20)
    record_key = "gemini-" + hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:24]
    existing = _owner_record(store, RADAR_TYPE, record_key)
    prior = existing.get("payload") if existing and isinstance(existing.get("payload"), dict) else {}
    now = _now()
    payload = {
        **prior,
        "id": record_key,
        "title": title,
        "source_url": source_url,
        "category": category,
        "source_date": source_date,
        "retrieved_at_utc": now,
        "channel_relevance": channel_relevance,
        "discovered_date": now[:10],
        "summary": summary,
        "video_angles": video_angles,
        "status": "active",
        "source_type": "gemini_research",
        "is_live_ingested": True,
        "updated_at": now,
    }
    store._request(
        "POST",
        TABLE,
        params={"on_conflict": "owner_key,record_type,record_key"},
        payload={
            "owner_key": store.owner_key,
            "record_type": RADAR_TYPE,
            "record_key": record_key,
            "payload": payload,
            "updated_at": now,
        },
        prefer="resolution=merge-duplicates,return=minimal",
    )
    return {
        "id": record_key,
        "saved": True,
        "updated": bool(existing),
        "source_url": source_url,
        "message": "Research source saved to the persistent owner-scoped Research Radar.",
    }
