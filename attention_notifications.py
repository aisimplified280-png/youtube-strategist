"""Discord alerts for owner attention items created outside scheduled strategy runs.

This scanner is invoked by the five-minute background worker. It only notifies;
it never approves, publishes, edits YouTube, or changes an item's workflow status.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from discord_notifications import send_discord_message

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("discord-owner-attention")
DEFAULT_APP_URL = "https://youtube-strategist-gvysp46objgfmgmdemckwe.streamlit.app/"
NOTIFIED_KEY = "discord_attention_notified_digest"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_text(value: Any, limit: int = 180) -> str:
    return " ".join(str(value or "").split())[:limit]


def _row_digest(row: dict) -> str:
    return str(row.get("approval_digest") or "__no_digest__")


def _already_notified(row: dict) -> bool:
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    return result.get(NOTIFIED_KEY) == _row_digest(row)


def _format_video_link(row: dict) -> str:
    video_id = str(row.get("video_id") or "").strip()
    if len(video_id) == 11 and all(ch.isalnum() or ch in "_-" for ch in video_id):
        return f"https://www.youtube.com/watch?v={video_id}"
    return ""


def build_pending_metadata_message(rows: list[dict], app_url: str = DEFAULT_APP_URL) -> dict:
    lines = [f"{len(rows)} full-metadata draft(s) are waiting for your review."]
    for row in rows[:5]:
        title = _safe_text(row.get("video_title") or row.get("video_id") or "Video", 90)
        parts = row.get("updated_parts") or []
        changed = ", ".join(_safe_text(part, 30) for part in parts[:4] if part)
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        source = str(result.get("source") or "").strip().lower()
        source_label = "Gemini MCP suggestion" if source == "gemini_mcp" else ""
        draft_id = _safe_text(row.get("id"), 36)
        line = f"• {title}" + (f" — {changed}" if changed else "")
        if source_label:
            line += f" [{source_label}]"
        if draft_id:
            line += f"\n  Draft: {draft_id}"
        link = _format_video_link(row)
        if link:
            line += f"\n  {link}"
        lines.append(line)
    if len(rows) > 5:
        lines.append(f"• Plus {len(rows) - 5} more draft(s).")
    lines.append("Open Metadata Editor or use /approvals in Discord. No changes are published until you approve.")
    return {
        "title": "Metadata Editor review required",
        "message": "\n".join(lines),
        "priority": "4",
        "tags": "memo",
        "click": app_url,
    }


def _draft_age_days(row: dict) -> int | None:
    raw = str(row.get("created_at") or "").strip()
    if not raw:
        return None
    try:
        created = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return max(0, (datetime.now(timezone.utc) - created.astimezone(timezone.utc)).days)


def _content_plan_digest(payload: dict) -> str:
    """Hash only review-relevant fields so changed drafts trigger a fresh alert."""
    fields = (
        "id", "title", "target_format", "stage", "notes", "hook_text", "script",
        "storyboard", "visual_direction", "voiceover_language", "thumbnail_brief",
        "metadata_package", "research_sources", "drive_folder_url", "drive_script_url",
        "drive_assets_url", "drive_video_url",
    )
    snapshot = {key: payload.get(key) for key in fields if key in payload}
    encoded = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_content_factory_message(rows: list[dict], app_url: str = DEFAULT_APP_URL) -> dict:
    """Build one actionable Discord alert for production packages awaiting owner review."""
    lines = [f"{len(rows)} content package(s) have reached owner review in Content Factory."]
    for row in rows[:5]:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        title = _safe_text(payload.get("title") or row.get("record_key") or "Untitled video", 100)
        target_format = _safe_text(payload.get("target_format") or "long", 20).title()
        stage = _safe_text(payload.get("stage") or "ready_for_review", 32).replace("_", " ")
        lines.append(f"• {title} — {target_format} · {stage}")
        drive_folder = str(payload.get("drive_folder_url") or "").strip()
        if drive_folder.startswith("https://"):
            lines.append(f"  Drive folder: {drive_folder}")
        elif payload.get("script"):
            lines.append("  Video render is not linked yet; review the script/storyboard, not a finished export.")
    if len(rows) > 5:
        lines.append(f"• Plus {len(rows) - 5} more production package(s).")
    lines.append(
        "Open Content Factory to inspect the research, script, storyboard, thumbnail and assets. "
        "This alert does not claim a finished video exists. Nothing was uploaded or published."
    )
    return {
        "title": "Content Factory review required",
        "message": "\n".join(lines),
        "priority": "4",
        "tags": "clapper",
        "click": app_url,
    }


def _load_content_factory_ready_rows(
    base_url: str,
    service_key: str,
    owner_key: str,
) -> list[dict]:
    """Read owner-scoped production cards and return only new/changed review-ready plans."""
    rows = _supabase_request(base_url, service_key, "creator_memory_records", {
        "owner_key": f"eq.{owner_key}",
        "record_type": "eq.production_pipeline",
        "payload->>stage": "eq.ready_for_review",
        "select": "record_key,owner_key,payload,created_at,updated_at",
        "order": "updated_at.asc",
        "limit": "100",
    })
    pending = []
    for row in rows:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if str(payload.get("owner_review_status") or "not_reviewed") != "not_reviewed":
            continue
        digest = _content_plan_digest(payload)
        if payload.get("discord_attention_notified_digest") == digest:
            continue
        row["_content_plan_digest"] = digest
        pending.append(row)
    return pending


def _mark_content_plan_notified(
    base_url: str,
    service_key: str,
    owner_key: str,
    row: dict,
) -> bool:
    """Mark only the exact version observed; never overwrite a concurrent plan update."""
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    digest = str(row.get("_content_plan_digest") or _content_plan_digest(payload))
    now = _now_iso()
    updated_payload = {
        **payload,
        "discord_attention_notified_digest": digest,
        "discord_attention_notified_at": now,
        "updated_at": now,
    }
    params = {
        "owner_key": f"eq.{owner_key}",
        "record_type": "eq.production_pipeline",
        "record_key": f"eq.{row['record_key']}",
    }
    if row.get("updated_at"):
        params["updated_at"] = f"eq.{row['updated_at']}"
    updated = _supabase_request(
        base_url,
        service_key,
        "creator_memory_records",
        params,
        method="PATCH",
        payload={"payload": updated_payload, "updated_at": now},
    )
    return bool(updated)


def _send_content_factory_ready(
    rows: list[dict],
    base_url: str,
    service_key: str,
    owner_key: str,
    webhook_url: str,
    app_url: str = DEFAULT_APP_URL,
) -> int:
    if not rows:
        return 0
    send_discord_message(build_content_factory_message(rows, app_url), webhook_url=webhook_url)
    marked = 0
    for row in rows:
        try:
            marked += int(_mark_content_plan_notified(base_url, service_key, owner_key, row))
        except Exception:
            log.exception("Discord alert was sent but content-plan notification marker failed for %s.", row.get("record_key"))
    return marked



def _research_radar_digest(payload: dict) -> str:
    """Hash the research fields that materially change an owner-facing Radar alert."""
    fields = (
        "id", "title", "status", "summary", "category", "source_url",
        "source_date", "source_type", "discovered_date", "channel_relevance",
        "video_angles",
    )
    snapshot = {key: payload.get(key) for key in fields if key in payload}
    encoded = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_research_radar_message(rows: list[dict], app_url: str = DEFAULT_APP_URL) -> dict:
    """Build an actionable Discord digest for new or changed Research Radar sources."""
    lines = [f"{len(rows)} research source(s) were added or updated in Research Radar."]
    for row in rows[:6]:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        title = _safe_text(payload.get("title") or row.get("record_key") or "Untitled source", 110)
        category = _safe_text(payload.get("category") or "research", 36).replace("_", " ").title()
        source_date = _safe_text(payload.get("source_date") or "date not supplied", 24)
        lines.append(f"• {title} — {category} · source date: {source_date}")
        summary = _safe_text(payload.get("summary") or "", 220)
        if summary:
            lines.append(f"  {summary}")
        source_url = str(payload.get("source_url") or "").strip()
        if source_url.startswith("https://"):
            lines.append(f"  Source: {source_url}")
        angles = payload.get("video_angles")
        if isinstance(angles, list) and angles:
            first = angles[0] if isinstance(angles[0], dict) else {}
            angle = _safe_text(first.get("angle") or first.get("hook") or "", 150)
            if angle:
                lines.append(f"  Video angle: {angle}")
    if len(rows) > 6:
        lines.append(f"• Plus {len(rows) - 6} more research source(s).")
    lines.append(
        "Open Research Radar to assess relevance and evidence before using a source. "
        "These are research suggestions only; no content is approved, uploaded or published."
    )
    return {
        "title": "Research Radar update",
        "message": "\\n".join(lines),
        "priority": "4",
        "tags": "mag",
        "click": app_url,
    }


def _load_research_radar_rows(
    base_url: str,
    service_key: str,
    owner_key: str,
) -> list[dict]:
    """Read owner-scoped new/changed Research Radar entries, excluding archived items."""
    rows = _supabase_request(base_url, service_key, "creator_memory_records", {
        "owner_key": f"eq.{owner_key}",
        "record_type": "eq.research_radar",
        "select": "record_key,owner_key,payload,created_at,updated_at",
        "order": "updated_at.asc",
        "limit": "100",
    })
    pending = []
    for row in rows:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        status = str(payload.get("status") or "active").strip().lower()
        if status in {"archived", "inactive", "dismissed", "rejected"}:
            continue
        digest = _research_radar_digest(payload)
        if payload.get("discord_attention_notified_digest") == digest:
            continue
        row["_research_radar_digest"] = digest
        pending.append(row)
    return pending


def _mark_research_radar_notified(
    base_url: str,
    service_key: str,
    owner_key: str,
    row: dict,
) -> bool:
    """Mark only the exact Radar version alerted; preserve concurrent updates."""
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    digest = str(row.get("_research_radar_digest") or _research_radar_digest(payload))
    now = _now_iso()
    updated_payload = {
        **payload,
        "discord_attention_notified_digest": digest,
        "discord_attention_notified_at": now,
        "updated_at": now,
    }
    params = {
        "owner_key": f"eq.{owner_key}",
        "record_type": "eq.research_radar",
        "record_key": f"eq.{row['record_key']}",
    }
    if row.get("updated_at"):
        params["updated_at"] = f"eq.{row['updated_at']}"
    updated = _supabase_request(
        base_url,
        service_key,
        "creator_memory_records",
        params,
        method="PATCH",
        payload={"payload": updated_payload, "updated_at": now},
    )
    return bool(updated)


def _send_research_radar_ready(
    rows: list[dict],
    base_url: str,
    service_key: str,
    owner_key: str,
    webhook_url: str,
    app_url: str = DEFAULT_APP_URL,
) -> int:
    if not rows:
        return 0
    send_discord_message(build_research_radar_message(rows, app_url), webhook_url=webhook_url)
    marked = 0
    for row in rows:
        try:
            marked += int(_mark_research_radar_notified(base_url, service_key, owner_key, row))
        except Exception:
            log.exception(
                "Discord Research Radar alert was sent but marker failed for %s.",
                row.get("record_key"),
            )
    return marked

def build_comment_drafts_message(rows: list[dict], app_url: str = DEFAULT_APP_URL) -> dict:
    lines = [f"{len(rows)} pending comment-reply draft(s) are waiting for manual approval."]
    for row in rows[:5]:
        title = _safe_text(row.get("video_title") or row.get("video_id") or "Video", 70)
        author = _safe_text(row.get("comment_author_display_name") or "Viewer", 50)
        excerpt = _safe_text(row.get("comment_text_snapshot") or "", 145)
        age_days = _draft_age_days(row)
        age_note = f" [older draft: {age_days}d; recheck thread]" if age_days is not None and age_days > 7 else ""
        lines.append(f"• {title} — {author}: {excerpt or 'New comment'}{age_note}")
        link = _format_video_link(row)
        if link:
            lines.append(f"  {link}")
    if len(rows) > 5:
        lines.append(f"• Plus {len(rows) - 5} more reply draft(s).")
    lines.append("Open Comments Inbox to review/edit. Recheck older drafts against the current thread before approval. Replies are never published automatically.")
    return {
        "title": "Comment replies need your review",
        "message": "\n".join(lines),
        "priority": "4",
        "tags": "speech_balloon",
        "click": app_url,
    }


def build_stalled_batch_message(rows: list[dict], app_url: str = DEFAULT_APP_URL) -> dict:
    """Alert on old queued batches without implying any YouTube write took place."""
    lines = [f"{len(rows)} metadata batch job(s) have been waiting for the background worker."]
    now = datetime.now(timezone.utc)
    for row in rows[:6]:
        created_raw = str(row.get("created_at") or "")
        age_minutes = None
        try:
            created = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            age_minutes = max(0, int((now - created.astimezone(timezone.utc)).total_seconds() // 60))
        except ValueError:
            pass
        short_id = _safe_text(row.get("id") or "unknown", 8)
        total = int(row.get("total_count") or 0)
        age_note = f" — queued {age_minutes} min" if age_minutes is not None else ""
        lines.append(f"• Batch {short_id} — {total} video row(s){age_note}")
    if len(rows) > 6:
        lines.append(f"• Plus {len(rows) - 6} more queued batch(es).")
    lines.append(
        "The Supabase watchdog is retrying the worker dispatch. No batch metadata is published automatically; "
        "open Metadata Editor to inspect progress or request a worker run."
    )
    return {
        "title": "Metadata batch worker is delayed",
        "message": "\n".join(lines),
        "priority": "5",
        "tags": "rotating_light",
        "click": app_url,
    }


def _load_stalled_batch_jobs(base_url: str, service_key: str) -> list[dict]:
    stale_before = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    return _supabase_request(base_url, service_key, "batch_jobs", {
        "status": "eq.queued",
        "created_at": f"lt.{stale_before}",
        "worker_stall_notified_at": "is.null",
        "select": "id,status,total_count,created_at,updated_at,worker_stall_notified_at",
        "order": "created_at.asc",
        "limit": "20",
    })


def _mark_stalled_batch_notified(
    base_url: str,
    service_key: str,
    row: dict,
) -> bool:
    updated = _supabase_request(
        base_url,
        service_key,
        "batch_jobs",
        {
            "id": f"eq.{row['id']}",
            "status": "eq.queued",
            "worker_stall_notified_at": "is.null",
        },
        method="PATCH",
        payload={"worker_stall_notified_at": _now_iso(), "updated_at": _now_iso()},
    )
    return bool(updated)


def build_failure_message(rows: list[dict], app_url: str = DEFAULT_APP_URL) -> dict:
    lines = [f"{len(rows)} recent item(s) need attention after an unsuccessful or unverified operation."]
    for row in rows[:6]:
        status = _safe_text(row.get("status") or "issue", 40).replace("_", " ")
        title = _safe_text(
            row.get("video_title")
            or row.get("comment_author_display_name")
            or row.get("video_id")
            or "YouTube item",
            85,
        )
        lines.append(f"• {title} — {status}. Open the relevant workspace for details.")
    if len(rows) > 6:
        lines.append(f"• Plus {len(rows) - 6} more item(s).")
    lines.append("Check the relevant workspace and YouTube Studio before retrying an unverified write.")
    return {
        "title": "YouTube Strategist needs attention",
        "message": "\n".join(lines),
        "priority": "5",
        "tags": "rotating_light",
        "click": app_url,
    }


def _supabase_request(
    base_url: str,
    service_key: str,
    table: str,
    params: dict,
    *,
    method: str = "GET",
    payload: dict | None = None,
) -> list[dict]:
    response = requests.request(
        method,
        f"{base_url.rstrip('/')}/rest/v1/{table}",
        params=params,
        json=payload,
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Accept": "application/json",
            "Prefer": "return=representation",
        },
        timeout=15,
    )
    response.raise_for_status()
    if response.status_code == 204:
        return []
    data = response.json()
    if not isinstance(data, list):
        raise ValueError(f"Supabase returned an unexpected payload for {table}.")
    return data


def _resolve_owner_key(base_url: str, service_key: str) -> str:
    rows = _supabase_request(base_url, service_key, "owner_oauth_credentials", {
        "purpose": "eq.youtube",
        "revoked": "eq.false",
        "select": "owner_key",
        "limit": "10",
    })
    keys = sorted({str(row.get("owner_key") or "") for row in rows if row.get("owner_key")})
    if len(keys) != 1:
        raise RuntimeError("Expected exactly one active YouTube owner credential; refusing to notify an ambiguous owner.")
    return keys[0]


def _load_attention_rows(base_url: str, service_key: str, owner_key: str) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    now = datetime.now(timezone.utc)
    thirty_days_ago = (now - timedelta(days=30)).isoformat()

    metadata_pending_rows = _supabase_request(base_url, service_key, "metadata_editor_audits", {
        "owner_key": f"eq.{owner_key}",
        "status": "eq.pending_review",
        "select": "id,owner_key,video_id,video_title,updated_parts,approval_digest,status,result,error,created_at,updated_at",
        "order": "created_at.asc",
        "limit": "100",
    })
    metadata_failure_rows = _supabase_request(base_url, service_key, "metadata_editor_audits", {
        "owner_key": f"eq.{owner_key}",
        "status": "in.(failed,stale,verification_unavailable)",
        "updated_at": f"gte.{thirty_days_ago}",
        "select": "id,owner_key,video_id,video_title,updated_parts,approval_digest,status,result,error,created_at,updated_at",
        "order": "updated_at.desc",
        "limit": "100",
    })
    # Schedule proposals are already announced by the daily/weekly/monthly strategist
    # notification workflow; skip them here to avoid duplicate Discord alerts.
    metadata_pending = [
        row for row in metadata_pending_rows
        if (row.get("result") if isinstance(row.get("result"), dict) else {}).get("kind")
        != "schedule_recommendation"
        and not _already_notified(row)
    ]
    metadata_failures = [
        row for row in metadata_failure_rows
        if (row.get("result") if isinstance(row.get("result"), dict) else {}).get("kind")
        != "schedule_recommendation"
        and not _already_notified(row)
    ]

    comment_pending_rows = _supabase_request(base_url, service_key, "comment_reply_drafts", {
        "owner_key": f"eq.{owner_key}",
        "status": "eq.pending_review",
        "select": "id,owner_key,video_id,video_title,comment_author_display_name,comment_text_snapshot,approval_digest,status,result,error,created_at,updated_at",
        "order": "created_at.asc",
        "limit": "100",
    })
    comment_failure_rows = _supabase_request(base_url, service_key, "comment_reply_drafts", {
        "owner_key": f"eq.{owner_key}",
        "status": "in.(failed,verification_unavailable,held_for_review,likely_spam)",
        "updated_at": f"gte.{thirty_days_ago}",
        "select": "id,owner_key,video_id,video_title,comment_author_display_name,comment_text_snapshot,approval_digest,status,result,error,created_at,updated_at",
        "order": "updated_at.desc",
        "limit": "100",
    })
    comment_pending = [row for row in comment_pending_rows if not _already_notified(row)]
    comment_failures = [row for row in comment_failure_rows if not _already_notified(row)]
    return metadata_pending, comment_pending, metadata_failures, comment_failures

def _mark_notified(
    base_url: str,
    service_key: str,
    table: str,
    owner_key: str,
    row: dict,
) -> bool:
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    digest = _row_digest(row)
    result = {
        **result,
        NOTIFIED_KEY: digest,
        "discord_attention_notified_at": _now_iso(),
    }
    params = {
        "id": f"eq.{row['id']}",
        "owner_key": f"eq.{owner_key}",
        "status": f"eq.{row['status']}",
        "approval_digest": f"eq.{row.get('approval_digest') or ''}",
    }
    updated = _supabase_request(
        base_url,
        service_key,
        table,
        params,
        method="PATCH",
        payload={"result": result, "updated_at": _now_iso()},
    )
    return bool(updated)


def _send_group(
    rows: list[dict],
    table: str,
    message: dict,
    base_url: str,
    service_key: str,
    owner_key: str,
    webhook_url: str,
) -> int:
    if not rows:
        return 0
    send_discord_message(message, webhook_url=webhook_url)
    marked = 0
    for row in rows:
        try:
            marked += int(_mark_notified(base_url, service_key, table, owner_key, row))
        except Exception:
            log.exception("Discord alert was sent but attention marker could not be saved for %s.", row.get("id"))
    return marked


def main() -> int:
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        log.info("DISCORD_WEBHOOK_URL is not configured; skipping owner-attention notifications.")
        return 0

    app_url = os.getenv("STRATEGIST_APP_URL", DEFAULT_APP_URL).strip()
    conclusion = os.getenv("WORKFLOW_CONCLUSION", "success").strip().lower()
    github_url = ""
    repository = os.getenv("GITHUB_REPOSITORY", "").strip()
    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    server_url = os.getenv("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    if repository and run_id:
        github_url = f"{server_url}/{repository}/actions/runs/{run_id}"

    if conclusion in {"failure", "cancelled", "timed_out"}:
        try:
            send_discord_message({
                "title": "Background worker needs attention",
                "message": f"The five-minute publishing worker ended with: {conclusion}. Inspect the run logs before retrying.",
                "priority": "5",
                "tags": "rotating_light",
                "click": github_url or "https://github.com/aisimplified280-png/youtube-strategist/actions",
            }, webhook_url=webhook_url)
        except Exception:
            log.exception("Could not send background worker failure alert.")

    base_url = os.getenv("SUPABASE_URL", "").strip()
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not base_url or not service_key:
        log.warning("Supabase credentials unavailable; queue notifications were skipped.")
        return 0

    try:
        owner_key = _resolve_owner_key(base_url, service_key)
        metadata_pending, comment_pending, metadata_failures, comment_failures = _load_attention_rows(
            base_url, service_key, owner_key
        )
        stalled_batches = _load_stalled_batch_jobs(base_url, service_key)
        content_factory_ready = _load_content_factory_ready_rows(base_url, service_key, owner_key)
        if content_factory_ready:
            _send_content_factory_ready(
                content_factory_ready,
                base_url,
                service_key,
                owner_key,
                webhook_url,
                app_url,
            )
        research_radar_ready = []
        try:
            research_radar_ready = _load_research_radar_rows(base_url, service_key, owner_key)
            if research_radar_ready:
                _send_research_radar_ready(
                    research_radar_ready,
                    base_url,
                    service_key,
                    owner_key,
                    webhook_url,
                    app_url,
                )
        except Exception:
            # A Radar alert failure must not suppress other owner-attention alerts.
            log.exception("Could not send Research Radar notifications.")
        if stalled_batches:
            send_discord_message(
                build_stalled_batch_message(stalled_batches, app_url),
                webhook_url=webhook_url,
            )
            for batch in stalled_batches:
                try:
                    _mark_stalled_batch_notified(base_url, service_key, batch)
                except Exception:
                    log.exception(
                        "Could not save stalled-batch notification marker for %s.",
                        batch.get("id"),
                    )
        _send_group(
            metadata_pending,
            "metadata_editor_audits",
            build_pending_metadata_message(metadata_pending, app_url),
            base_url, service_key, owner_key, webhook_url,
        )
        _send_group(
            comment_pending,
            "comment_reply_drafts",
            build_comment_drafts_message(comment_pending, app_url),
            base_url, service_key, owner_key, webhook_url,
        )
        failures = metadata_failures + comment_failures
        if failures:
            send_discord_message(build_failure_message(failures, app_url), webhook_url=webhook_url)
            for table, rows in (
                ("metadata_editor_audits", metadata_failures),
                ("comment_reply_drafts", comment_failures),
            ):
                for row in rows:
                    try:
                        _mark_notified(base_url, service_key, table, owner_key, row)
                    except Exception:
                        log.exception("Could not save failure notification marker for %s.", row.get("id"))
        log.info(
            "Discord owner attention: %s metadata drafts, %s comment drafts, %s metadata issues, %s comment issues.",
            len(metadata_pending), len(comment_pending), len(metadata_failures), len(comment_failures),
        )
        log.info("Discord owner attention: %s stale queued metadata batches.", len(stalled_batches))
        log.info("Discord owner attention: %s new/changed content packages ready for review.", len(content_factory_ready))
        log.info("Discord owner attention: %s new/changed Research Radar sources.", len(research_radar_ready))
    except Exception:
        # Notifications never change worker publishing success/failure.
        log.exception("Could not scan or send owner-attention notifications.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
