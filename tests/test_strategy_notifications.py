"""Tests for Discord notification formatting and fail-closed metadata gatekeeper."""

import unittest
from unittest.mock import Mock, patch

from core.metadata_gatekeeper import evaluate_metadata_gatekeeper
from strategy_notifications import build_notifications, main
from discord_notifications import build_discord_payload, send_discord_message


class TestStrategyNotifications(unittest.TestCase):
    def test_review_and_publish_events_create_actionable_notifications(self):
        actions = [
            {"status": "pending_review", "video_title": "Review this video", "video_id": "abcdefghijk", "confidence": 0.81, "reason": "Creator review required."},
            {"status": "auto_published", "video_title": "Published video", "video_id": "lmnopqrstuv"},
        ]
        messages = build_notifications({"status": "completed"}, actions, "success")
        self.assertEqual(len(messages), 2)
        self.assertIn("Review required", messages[0]["title"])
        self.assertIn("81%", messages[0]["message"])
        self.assertIn("Successfully published", messages[1]["message"])

    def test_successful_noop_run_is_silent(self):
        self.assertEqual(build_notifications({"status": "completed"}, [], "success"), [])

    def test_schedule_recommendation_creates_individual_review_notification(self):
        audits = [{
            "video_id": "abcdefghijk",
            "video_title": "Upcoming long-form video",
            "status": "pending_review",
            "result": {
                "kind": "schedule_recommendation",
                "schedule_recommendation": {
                    "current_publish_at": "2026-12-04T12:00:00Z",
                    "recommended_publish_at": "2026-12-05T13:00:00Z",
                    "evidence": {
                        "current_slot_videos": 5,
                        "recommended_slot_videos": 6,
                        "observed_median_view_difference_percent": 40.0,
                    },
                },
            },
        }]
        messages = build_notifications(
            {"status": "completed"}, [], "success", schedule_audits=audits
        )
        self.assertEqual(len(messages), 1)
        self.assertIn("Schedule recommendation", messages[0]["title"])
        self.assertIn("40.0%", messages[0]["message"])
        self.assertIn("/approvals", messages[0]["message"])
        self.assertIn("No schedule has been changed", messages[0]["message"])

    def test_shadow_notification_uses_real_newline_separators(self):
        messages = build_notifications(
            {"status": "completed"},
            [{"status": "shadow_published", "video_title": "Video A"}],
            "success",
        )
        self.assertEqual(len(messages), 1)
        self.assertIn("\n• Video A", messages[0]["message"])
        self.assertNotIn("\\n• Video A", messages[0]["message"])

    def test_failed_run_always_alerts(self):
        messages = build_notifications({"status": "failed", "error": "Worker exception"}, [], "failure")
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["priority"], "5")

    def test_gatekeeper_holds_when_prechecks_fail_without_calling_gemini(self):
        candidate = {"diagnosis": "metadata_quality", "decision": "review", "confidence": 0.99}
        verdict = evaluate_metadata_gatekeeper(candidate, {}, {}, api_key="test")
        self.assertEqual(verdict["decision"], "HOLD")
        self.assertIn("packaging", verdict["reason"])

    @patch("core.metadata_gatekeeper.LLMRouter")
    def test_gatekeeper_pass_requires_independent_critic_and_exact_source_quote(self, router_class):
        candidate = {
            "diagnosis": "packaging", "decision": "review", "confidence": 0.82,
            "impressions": 1000, "ctr_percent": 1.8,
            "reasons": ["Thumbnail CTR is 1.8%, below the same-format median of 4.0%."],
            "current_metadata": {"title": "RAG in production", "description": "Learn why RAG fails in production.", "tags": ["RAG"]},
            "factual_evidence": "RAG in production",
            "fields_to_modify": ["title"],
        }
        before = {"title": "RAG in production", "description": "Learn why RAG fails in production.", "tags": ["RAG"]}
        proposed = {"title": "RAG in Production: The Real Problem", "description": before["description"], "tags": ["RAG"]}
        router_class.return_value.generate.return_value = (
            '{"decision":"PASS","confidence":0.94,"human_judgment_required":false,"factual_support":true,"reasons":["Supported by source metadata."]}',
            "Gemini", "critic-selected-model",
        )
        verdict = evaluate_metadata_gatekeeper(
            candidate, before, proposed, api_key="test", model="critic-selected-model"
        )
        self.assertEqual(verdict["decision"], "PASS")
        self.assertEqual(verdict["provider"], "Gemini")
        self.assertEqual(verdict["model"], "critic-selected-model")
        router_class.assert_called_once()
        self.assertEqual(router_class.call_args.kwargs["task"], "metadata_gatekeeper")
        router_class.return_value.generate.assert_called_once()

    @patch("core.llm.call_gemini_api", side_effect=__import__("core.llm", fromlist=["LLMError"]).LLMError(
        "network down", provider="gemini", recoverable=True
    ))
    def test_gatekeeper_fails_closed_when_gemini_unavailable(self, call_gemini):
        candidate = {
            "diagnosis": "packaging", "decision": "auto_publish", "confidence": 0.9,
            "impressions": 1000, "ctr_percent": 1.8,
            "reasons": ["Thumbnail CTR is 1.8%, below the same-format median of 4.0%."],
            "current_metadata": {"title": "RAG", "description": "RAG production guide", "tags": ["RAG"]},
            "factual_evidence": "RAG production guide",
            "fields_to_modify": ["title"],
        }
        before = {"title": "RAG", "description": "RAG production guide", "tags": ["RAG"]}
        proposed = {"title": "RAG: Production Guide", "description": before["description"], "tags": ["RAG"]}
        verdict = evaluate_metadata_gatekeeper(candidate, before, proposed, api_key="test")
        self.assertEqual(verdict["decision"], "HOLD")
        self.assertGreaterEqual(call_gemini.call_count, 1)

    def test_discord_payload_uses_priority_color_and_disables_mentions(self):
        payload = build_discord_payload({
            "title": "Review required",
            "message": "Please review this proposal.",
            "priority": "4",
            "tags": "warning",
            "click": "https://example.com/review",
        })
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(payload["embeds"][0]["color"], 0xF1C40F)
        self.assertEqual(payload["embeds"][0]["url"], "https://example.com/review")

    @patch("discord_notifications.requests.post")
    def test_discord_sender_posts_embed_to_webhook(self, post):
        post.return_value = Mock(status_code=204)
        post.return_value.raise_for_status.return_value = None
        send_discord_message(
            {"title": "Test", "message": "Hello", "priority": "5"},
            webhook_url="https://discord.com/api/webhooks/123456/secret-token",
        )
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs["json"]["embeds"][0]["title"], "Test")

    def test_discord_sender_rejects_non_discord_webhook_urls(self):
        with self.assertRaises(ValueError):
            send_discord_message({"message": "x"}, webhook_url="https://example.com/api/webhooks/123/token")

    @patch.dict("os.environ", {
        "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/123456/secret-token",
        "DISCORD_TEST_NOTIFICATION": "1",
    }, clear=True)
    @patch("strategy_notifications.send_discord_message")
    def test_manual_discord_test_mode_sends_without_supabase(self, send_message):
        self.assertEqual(main(), 0)
        send_message.assert_called_once()


if __name__ == "__main__":
    unittest.main()
