"""Tests for durable Discord owner-attention alerts."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import attention_notifications as attention


class DiscordAttentionNotificationTests(unittest.TestCase):
    def test_metadata_draft_notification_is_actionable_and_not_approval(self):
        message = attention.build_pending_metadata_message([{
            "video_id": "abcdefghijk",
            "video_title": "Gemini agents explained",
            "updated_parts": ["title", "description"],
        }])
        self.assertIn("Metadata Editor review required", message["title"])
        self.assertIn("Gemini agents explained", message["message"])
        self.assertIn("Open Metadata Editor", message["message"])
        self.assertIn("No changes are published until you approve", message["message"])

    def test_gemini_mcp_proposals_are_labeled_with_draft_id(self):
        row = {
            "id": "draft-gemini-123",
            "video_id": "abcdefghijk",
            "video_title": "AI agents explained",
            "updated_parts": ["snippet", "localizations"],
            "result": {"source": "gemini_mcp"},
        }
        message = attention.build_pending_metadata_message([row])
        self.assertIn("Gemini MCP suggestion", message["message"])
        self.assertIn("Draft: draft-gemini-123", message["message"])
        self.assertIn("https://www.youtube.com/watch?v=abcdefghijk", message["message"])
        self.assertIn("No changes are published until you approve", message["message"])

    def test_gemini_mcp_drafts_are_included_by_the_five_minute_attention_scan(self):
        gemini_row = {
            "id": "draft-gemini-123",
            "owner_key": "owner",
            "video_id": "abcdefghijk",
            "video_title": "AI agents explained",
            "updated_parts": ["snippet"],
            "approval_digest": "gemini-digest",
            "status": "pending_review",
            "result": {"source": "gemini_mcp"},
        }

        def fake_request(_base, _key, table, params, **_kwargs):
            if table == "metadata_editor_audits":
                return [gemini_row] if params.get("status") == "eq.pending_review" else []
            return []

        with patch.object(attention, "_supabase_request", side_effect=fake_request):
            metadata_rows, comment_rows, metadata_failures, comment_failures = (
                attention._load_attention_rows("https://example.supabase.co", "service", "owner")
            )

        self.assertEqual([row["id"] for row in metadata_rows], ["draft-gemini-123"])
        self.assertEqual(comment_rows, [])
        self.assertEqual(metadata_failures, [])
        self.assertEqual(comment_failures, [])

    def test_comment_draft_notification_keeps_manual_approval(self):
        message = attention.build_comment_drafts_message([{
            "video_id": "abcdefghijk",
            "video_title": "AI agents",
            "comment_author_display_name": "Viewer",
            "comment_text_snapshot": "Can you explain the setup?",
        }])
        self.assertIn("Comment replies need your review", message["title"])
        self.assertIn("Can you explain the setup?", message["message"])
        self.assertIn("never published automatically", message["message"])

    def test_old_pending_comment_drafts_are_still_alerted_and_flagged_for_review(self):
        old_date = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
        message = attention.build_comment_drafts_message([{
            "video_id": "abcdefghijk",
            "video_title": "Old video",
            "comment_author_display_name": "Viewer",
            "comment_text_snapshot": "Thanks for the tutorial",
            "created_at": old_date,
        }])
        self.assertIn("1 pending comment-reply draft", message["message"])
        self.assertIn("older draft:", message["message"])
        self.assertIn("Recheck older drafts", message["message"])
        self.assertIn("never published automatically", message["message"])

    def test_stalled_batch_alert_is_clear_that_nothing_was_published(self):
        old_created = (datetime.now(timezone.utc) - timedelta(minutes=18)).isoformat()
        message = attention.build_stalled_batch_message([{
            "id": "ab6544dd-de05-4a19-a7d1-e3c434088480",
            "total_count": 14,
            "created_at": old_created,
        }])
        self.assertEqual(message["title"], "Metadata batch worker is delayed")
        self.assertIn("Batch ab6544dd", message["message"])
        self.assertIn("queued 18 min", message["message"])
        self.assertIn("No batch metadata is published automatically", message["message"])

    def test_stalled_batch_loader_uses_ten_minute_cutoff_and_one_time_marker(self):
        with patch.object(attention, "_supabase_request", return_value=[{"id": "batch-1"}]) as request:
            result = attention._load_stalled_batch_jobs("https://example.supabase.co", "service")
        self.assertEqual(result, [{"id": "batch-1"}])
        self.assertEqual(request.call_args.args[2], "batch_jobs")
        params = request.call_args.args[3]
        self.assertEqual(params["status"], "eq.queued")
        self.assertTrue(params["created_at"].startswith("lt."))
        self.assertEqual(params["worker_stall_notified_at"], "is.null")
        self.assertIn("worker_stall_notified_at", params["select"])

    def test_stalled_batch_notification_marker_is_only_set_while_still_queued(self):
        row = {"id": "batch-1"}
        with patch.object(attention, "_supabase_request", return_value=[{"id": "batch-1"}]) as request:
            self.assertTrue(attention._mark_stalled_batch_notified(
                "https://example.supabase.co", "service", row
            ))
        args, kwargs = request.call_args
        self.assertEqual(args[2], "batch_jobs")
        self.assertEqual(args[3]["status"], "eq.queued")
        self.assertEqual(args[3]["worker_stall_notified_at"], "is.null")
        self.assertEqual(kwargs["method"], "PATCH")
        self.assertIn("worker_stall_notified_at", kwargs["payload"])

    def test_failure_message_warns_against_blind_retries(self):
        message = attention.build_failure_message([{
            "video_title": "AI memory",
            "status": "verification_unavailable",
            "error": "Could not confirm YouTube read-back",
        }])
        self.assertEqual(message["priority"], "5")
        self.assertIn("verification unavailable", message["message"])
        self.assertIn("before retrying", message["message"])

    def test_schedule_audits_are_not_duplicate_alerts_from_background_worker(self):
        metadata = [
            {
                "id": "meta-1", "status": "pending_review", "video_id": "abcdefghijk",
                "approval_digest": "digest-meta", "result": {},
            },
            {
                "id": "meta-schedule", "status": "pending_review", "video_id": "lmnopqrstuv",
                "approval_digest": "digest-schedule",
                "result": {"kind": "schedule_recommendation"},
            },
        ]
        comment_pending = [{
            "id": "comment-1", "status": "pending_review", "approval_digest": "digest-comment",
            "result": {},
        }]
        comment_failures = [{
            "id": "comment-2", "status": "failed", "approval_digest": "digest-old",
            "result": {"discord_attention_notified_digest": "digest-old"},
        }]

        def fake_request(_base, _key, table, params, **_kwargs):
            if table == "metadata_editor_audits":
                return metadata if params.get("status") == "eq.pending_review" else []
            if params.get("status") == "eq.pending_review":
                return comment_pending
            return comment_failures

        with patch.object(attention, "_supabase_request", side_effect=fake_request):
            metadata_rows, comment_rows, metadata_failures, comment_failures_result = (
                attention._load_attention_rows("https://example.supabase.co", "service", "owner")
            )

        self.assertEqual([row["id"] for row in metadata_rows], ["meta-1"])
        self.assertEqual([row["id"] for row in comment_rows], ["comment-1"])
        self.assertEqual(metadata_failures, [])
        self.assertEqual(comment_failures_result, [])

    def test_notification_marker_is_digest_bound_and_preserves_existing_result(self):
        row = {
            "id": "draft-1",
            "status": "pending_review",
            "approval_digest": "exact-digest",
            "result": {"source": "comments-inbox", "analysis": "safe"},
        }
        with patch.object(attention, "_supabase_request", return_value=[{"id": "draft-1"}]) as request:
            self.assertTrue(attention._mark_notified("https://example.supabase.co", "service", "comment_reply_drafts", "owner", row))
        args, kwargs = request.call_args
        self.assertEqual(args[2], "comment_reply_drafts")
        self.assertEqual(kwargs["method"], "PATCH")
        self.assertEqual(args[3]["approval_digest"], "eq.exact-digest")
        result = kwargs["payload"]["result"]
        self.assertEqual(result["source"], "comments-inbox")
        self.assertEqual(result["analysis"], "safe")
        self.assertEqual(result["discord_attention_notified_digest"], "exact-digest")


if __name__ == "__main__":
    unittest.main()
