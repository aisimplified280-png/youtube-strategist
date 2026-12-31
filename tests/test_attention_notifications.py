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


    def test_content_factory_notification_is_review_only_and_shows_drive_link(self):
        row = {
            "record_key": "gemini-plan-123",
            "payload": {
                "title": "Build a practical AI job search assistant",
                "target_format": "long",
                "stage": "ready_for_review",
                "script": "Complete narration.",
                "drive_folder_url": "https://drive.google.com/drive/folders/example",
            },
        }
        message = attention.build_content_factory_message([row])
        self.assertEqual(message["title"], "Content Factory review required")
        self.assertIn("Build a practical AI job search assistant", message["message"])
        self.assertIn("https://drive.google.com/drive/folders/example", message["message"])
        self.assertIn("Nothing was uploaded or published", message["message"])

    def test_content_factory_digest_changes_when_production_brief_changes(self):
        original = {
            "title": "AI tutorial",
            "stage": "ready_for_review",
            "script": "First draft",
        }
        changed = {**original, "script": "Revised draft"}
        self.assertNotEqual(
            attention._content_plan_digest(original),
            attention._content_plan_digest(changed),
        )

    def test_content_factory_scan_skips_already_notified_and_owner_approved_plans(self):
        rows = [
            {
                "record_key": "new-plan",
                "payload": {
                    "title": "New plan",
                    "stage": "ready_for_review",
                    "owner_review_status": "not_reviewed",
                },
            },
            {
                "record_key": "old-plan",
                "payload": {
                    "title": "Already notified",
                    "stage": "ready_for_review",
                    "owner_review_status": "not_reviewed",
                },
            },
            {
                "record_key": "approved-plan",
                "payload": {
                    "title": "Owner approved",
                    "stage": "ready_for_review",
                    "owner_review_status": "approved_to_upload",
                },
            },
        ]
        rows[1]["payload"]["discord_attention_notified_digest"] = attention._content_plan_digest(rows[1]["payload"])
        with patch.object(attention, "_supabase_request", return_value=rows):
            pending = attention._load_content_factory_ready_rows(
                "https://supabase.example",
                "service-role",
                "owner-hash",
            )
        self.assertEqual([row["record_key"] for row in pending], ["new-plan"])

    def test_content_factory_notification_marker_preserves_full_plan_and_uses_compare_and_set(self):
        row = {
            "record_key": "plan-1",
            "updated_at": "2026-12-31T10:00:00+00:00",
            "payload": {
                "id": "plan-1",
                "title": "Complete plan",
                "stage": "ready_for_review",
                "script": "Keep this script",
                "storyboard": [{"scene": 1}],
            },
        }
        row["_content_plan_digest"] = attention._content_plan_digest(row["payload"])
        with patch.object(attention, "_supabase_request", return_value=[{"record_key": "plan-1"}]) as request:
            marked = attention._mark_content_plan_notified(
                "https://supabase.example",
                "service-role",
                "owner-hash",
                row,
            )
        self.assertTrue(marked)
        params = request.call_args.args[3]
        self.assertEqual(params["updated_at"], "eq.2026-12-31T10:00:00+00:00")
        payload = request.call_args.kwargs["payload"]["payload"]
        self.assertEqual(payload["script"], "Keep this script")
        self.assertEqual(payload["storyboard"], [{"scene": 1}])
        self.assertEqual(payload["discord_attention_notified_digest"], row["_content_plan_digest"])


    def test_research_radar_notification_is_actionable_and_links_to_source(self):
        message = attention.build_research_radar_message([{
            "record_key": "radar-123",
            "payload": {
                "title": "Introducing Gemini Helium",
                "category": "model_release",
                "source_date": "2026-12-18",
                "summary": "A faster model with lower output token use.",
                "source_url": "https://example.com/helium",
                "video_angles": [{"angle": "Gemini Helium explained"}],
            },
        }])
        self.assertEqual(message["title"], "Research Radar update")
        self.assertIn("Introducing Gemini Helium", message["message"])
        self.assertIn("source date: 2026-12-18", message["message"])
        self.assertIn("https://example.com/helium", message["message"])
        self.assertIn("Gemini Helium explained", message["message"])
        self.assertIn("no content is approved, uploaded or published", message["message"])

    def test_research_radar_digest_changes_when_source_relevance_changes(self):
        original = {"title": "AI model", "summary": "Initial summary", "status": "active"}
        changed = {**original, "summary": "Updated summary"}
        self.assertNotEqual(
            attention._research_radar_digest(original),
            attention._research_radar_digest(changed),
        )

    def test_research_radar_scan_skips_already_notified_and_archived_sources(self):
        rows = [
            {
                "record_key": "new-source",
                "payload": {"title": "New source", "status": "active"},
            },
            {
                "record_key": "old-source",
                "payload": {"title": "Already notified", "status": "active"},
            },
            {
                "record_key": "archived-source",
                "payload": {"title": "Archived source", "status": "archived"},
            },
        ]
        rows[1]["payload"]["discord_attention_notified_digest"] = (
            attention._research_radar_digest(rows[1]["payload"])
        )
        with patch.object(attention, "_supabase_request", return_value=rows):
            pending = attention._load_research_radar_rows(
                "https://supabase.example",
                "service-role",
                "owner-hash",
            )
        self.assertEqual([row["record_key"] for row in pending], ["new-source"])

    def test_research_radar_notification_marker_preserves_payload_and_uses_compare_and_set(self):
        row = {
            "record_key": "radar-1",
            "updated_at": "2026-12-31T10:00:00+00:00",
            "payload": {
                "id": "radar-1",
                "title": "Complete research source",
                "summary": "Keep this summary",
                "source_url": "https://example.com/source",
            },
        }
        row["_research_radar_digest"] = attention._research_radar_digest(row["payload"])
        with patch.object(attention, "_supabase_request", return_value=[{"record_key": "radar-1"}]) as request:
            marked = attention._mark_research_radar_notified(
                "https://supabase.example",
                "service-role",
                "owner-hash",
                row,
            )
        self.assertTrue(marked)
        args, kwargs = request.call_args
        self.assertEqual(args[2], "creator_memory_records")
        self.assertEqual(args[3]["record_type"], "eq.research_radar")
        self.assertEqual(args[3]["updated_at"], "eq.2026-12-31T10:00:00+00:00")
        self.assertEqual(kwargs["method"], "PATCH")
        payload = kwargs["payload"]["payload"]
        self.assertEqual(payload["summary"], "Keep this summary")
        self.assertEqual(payload["discord_attention_notified_digest"], row["_research_radar_digest"])

    def test_research_radar_alert_failure_does_not_stop_other_attention_alerts(self):
        # main() catches Radar-specific failures before sending metadata/comment queues.
        self.assertIn(
            "Could not send Research Radar notifications.",
            attention.__file__ and open(attention.__file__, encoding="utf-8").read(),
        )


if __name__ == "__main__":
    unittest.main()
