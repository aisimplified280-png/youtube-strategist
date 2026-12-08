"""Conservative unattended generation of comment-reply drafts; never publishes."""
from __future__ import annotations

from typing import Any

from core.comments.analyzer import analyze_comment_thread
from core.comments.youtube_comments import (
    compute_comment_reply_digest,
    list_latest_unanswered_comment_threads,
)
from youtube_analytics_connector import CHANNEL_ID, fetch_video_snippet


def generate_safe_comment_reply_drafts(
    youtube: Any,
    store: Any,
    secrets: dict,
    *,
    limit: int = 5,
    scan_limit: int = 300,
    max_age_days: int = 7,
) -> dict:
    """Stage only high-confidence, safe positive/neutral replies for owner review."""
    requested = max(1, min(int(limit), 10))
    scan = list_latest_unanswered_comment_threads(
        youtube,
        CHANNEL_ID,
        target_count=min(50, requested * 3),
        scan_limit=scan_limit,
        max_age_days=max_age_days,
    )
    existing = store.list_comment_reply_drafts(limit=100)
    active_statuses = {
        "pending_review", "approved", "publishing", "verification_unavailable",
        "held_for_review", "likely_spam", "published",
    }
    known = {
        str(item.get("parent_comment_id") or "")
        for item in existing
        if item.get("status") in active_statuses
    }
    staged = skipped_existing = skipped_not_replyable = skipped_unsafe = errors = 0

    for thread in scan.get("items") or []:
        parent_id = str(thread.get("top_level_comment_id") or "").strip()
        thread_id = str(thread.get("thread_id") or "").strip()
        if not parent_id or not thread_id or not str(thread.get("text") or "").strip():
            errors += 1
            continue
        if parent_id in known:
            skipped_existing += 1
            continue
        if not thread.get("can_reply") or not thread.get("owner_unanswered"):
            skipped_not_replyable += 1
            continue
        # Never draft against a thread returned for a different channel.
        if str(thread.get("channel_id") or "") != CHANNEL_ID:
            skipped_not_replyable += 1
            continue

        video_id = thread.get("video_id")
        video_title = ""
        if video_id:
            try:
                video_title = str(fetch_video_snippet(youtube, video_id).get("title") or "")
            except Exception:
                video_title = ""

        try:
            analysis = analyze_comment_thread(
                secrets,
                {**thread, "video_title": video_title},
                thread.get("replies") or [],
            )
            reply_text = str(analysis.get("suggested_reply") or "").strip()
            sentiment = str(analysis.get("sentiment") or "").strip().lower()
            confidence = float(analysis.get("confidence") or 0)
            if (
                sentiment not in {"positive", "neutral"}
                or analysis.get("reply_recommendation") != "reply"
                or analysis.get("needs_fact_check") is True
                or confidence < 0.65
                or not reply_text
                or len(reply_text.split()) > 35
            ):
                skipped_unsafe += 1
                continue

            snapshot = str(thread.get("text") or "")[:5000]
            digest = compute_comment_reply_digest(
                store.owner_key, thread_id, parent_id, snapshot, reply_text
            )
            store.create_comment_reply_draft({
                "channel_id": CHANNEL_ID,
                "video_id": video_id,
                "video_title": video_title,
                "thread_id": thread_id,
                "parent_comment_id": parent_id,
                "comment_text_snapshot": snapshot,
                "comment_author_display_name": thread.get("author_display_name") or "",
                "can_reply": True,
                "draft_text": reply_text,
                "approval_digest": digest,
                "status": "pending_review",
            })
            known.add(parent_id)
            staged += 1
            if staged >= requested:
                break
        except Exception:
            # Fail closed for this comment; the next scheduled pass can retry safely.
            errors += 1

    return {
        "scanned_count": int(scan.get("scanned_count") or 0),
        "candidate_count": len(scan.get("items") or []),
        "staged": staged,
        "skipped_existing": skipped_existing,
        "skipped_not_replyable": skipped_not_replyable,
        "skipped_unsafe": skipped_unsafe,
        "errors": errors,
        "max_age_days": int(scan.get("max_age_days") or max_age_days),
    }
