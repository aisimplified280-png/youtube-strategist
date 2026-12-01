"""Discord alerts for owner attention items created outside scheduled strategy runs.

This scanner is invoked by the five-minute background worker. It only notifies;
it never approves, publishes, edits YouTube, or changes an item's workflow status.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from discord_notifications import send_discord_message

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
        line = f"• {title}" + (f" — {changed}" if changed else "")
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


def build_comment_drafts_message(rows: list[dict], app_url: str = DEFAULT_APP_URL) -> dict:
    lines = [f"{len(rows)} recent comment-reply draft(s) are waiting for manual approval."]
    for row in rows[:5]:
        title = _safe_text(row.get("video_title") or row.get("video_id") or "Video", 70)
        author = _safe_text(row.get("comment_author_display_name") or "Viewer", 50)
        excerpt = _safe_text(row.get("comment_text_snapshot") or "", 145)
        lines.append(f"• {title} — {author}: {excerpt or 'New comment'}")
        link = _format_video_link(row)
        if link:
            lines.append(f"  {link}")
    if len(rows) > 5:
        lines.append(f"• Plus {len(rows) - 5} more reply draft(s).")
    lines.append("Open Comments Inbox to review/edit. Replies are never published automatically.")
    return {
        "title": "Comment replies need your review",
        "message": "\n".join(lines),
        "priority": "4",
        "tags": "speech_balloon",
        "click": app_url,
    }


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
        error = _safe_text(row.get("error") or "", 180)
        lines.append(f"• {title} — {status}" + (f": {error}" if error else ""))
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


def _load_attention_rows(base_url: str, service_key: str, owner_key: str) -> tuple[list[dict], list[dict], list[dict]]:
    now = datetime.now(timezone.utc)
    seven_days_ago = (now - timedelta(days=7)).isoformat()
    thirty_days_ago = (now - timedelta(days=30)).isoformat()

    metadata_rows = _supabase_request(base_url, service_key, "metadata_editor_audits", {
        "owner_key": f"eq.{owner_key}",
        "status": "in.(pending_review,failed,stale,verification_unavailable)",
        "select": "id,owner_key,video_id,video_title,updated_parts,approval_digest,status,result,error,created_at,updated_at",
        "order": "updated_at.asc",
        "limit": "100",
    })
    # Schedule proposals are already announced by the daily/weekly/monthly strategist
    # notification workflow; skip them here to avoid duplicate Discord alerts.
    metadata_rows = [
        row for row in metadata_rows
        if (row.get("result") or {}).get("kind") != "schedule_recommendation"
        and not _already_notified(row)
    ]

    comment_pending = _supabase_request(base_url, service_key, "comment_reply_drafts", {
        "owner_key": f"eq.{owner_key}",
        "status": "eq.pending_review",
        "created_at": f"gte.{seven_days_ago}",
        "select": "id,owner_key,video_id,video_title,comment_author_display_name,comment_text_snapshot,approval_digest,status,result,error,created_at,updated_at",
        "order": "created_at.asc",
        "limit": "100",
    })
    comment_failures = _supabase_request(base_url, service_key, "comment_reply_drafts", {
        "owner_key": f"eq.{owner_key}",
        "status": "in.(failed,verification_unavailable,held_for_review,likely_spam)",
        "updated_at": f"gte.{thirty_days_ago}",
        "select": "id,owner_key,video_id,video_title,comment_author_display_name,comment_text_snapshot,approval_digest,status,result,error,created_at,updated_at",
        "order": "updated_at.asc",
        "limit": "100",
    })
    comment_rows = [
        row for row in comment_pending + comment_failures
        if not _already_notified(row)
    ]

    metadata_pending = [
        row for row in metadata_rows
        if row.get("status") == "pending_review"
    ]
    metadata_failures = [
        row for row in metadata_rows
        if row.get("status") in {"failed", "stale", "verification_unavailable"}
        and (str(row.get("updated_at") or "") >= thirty_days_ago)
    ]
    comment_failures = [
        row for row in comment_rows
        if row.get("status") in {"failed", "verification_unavailable", "held_for_review", "likely_spam"}
    ]
    comment_pending = [
        row for row in comment_rows
        if row.get("status") == "pending_review"
    ]
    return metadata_pending, comment_pending, metadata_failures + comment_failures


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
        metadata_pending, comment_pending, failures = _load_attention_rows(base_url, service_key, owner_key)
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
        # Failures may come from either table; mark each in its own owner-scoped table.
        metadata_failures = [
            row for row in failures
            if row.get("status") in {"failed", "stale", "verification_unavailable"}
        ]
        comment_failures = [
            row for row in failures
            if row.get("status") in {"held_for_review", "likely_spam"}
            or row.get("table") == "comment_reply_drafts"
        ]
        if failures:
            send_discord_message(build_failure_message(failures, app_url), webhook_url=webhook_url)
            for row in failures:
                table = "comment_reply_drafts" if row in comment_failures else "metadata_editor_audits"
                try:
                    _mark_notified(base_url, service_key, table, owner_key, row)
                except Exception:
                    log.exception("Could not save failure notification marker for %s.", row.get("id"))
        log.info(
            "Discord owner attention: %s metadata drafts, %s comment drafts, %s failures.",
            len(metadata_pending), len(comment_pending), len(failures),
        )
    except Exception:
        # Notifications never change worker publishing success/failure.
        log.exception("Could not scan or send owner-attention notifications.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
