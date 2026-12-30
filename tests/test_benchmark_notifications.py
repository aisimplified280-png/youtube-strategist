"""Tests for actionable Discord notifications from model benchmark runs."""

import unittest

from benchmark_notifications import (
    build_benchmark_exception_notification,
    build_benchmark_notification,
)


class BenchmarkNotificationTests(unittest.TestCase):
    def test_no_active_campaign_is_silent(self):
        self.assertIsNone(build_benchmark_notification({
            "available": False,
            "message": "No active campaign",
        }))

    def test_clean_benchmark_session_sends_compact_success_summary(self):
        message = build_benchmark_notification(
            {
                "available": True,
                "status": "completed",
                "session_number": 4,
                "max_sessions": 30,
                "summary": {
                    "quality_status": "clean",
                    "persisted": 15,
                    "expected": 15,
                    "succeeded": 15,
                    "failed": 0,
                    "skipped": 0,
                    "schema_passed": 15,
                    "actual_tokens": 18000,
                },
                "attempts": [],
            },
            workflow_url="https://github.com/owner/repo/actions/runs/123",
        )
        self.assertIn("completed", message["title"])
        self.assertIn("4/30", message["title"])
        self.assertIn("Persisted outcomes: 15/15", message["message"])
        self.assertIn("All planned outcomes were persisted", message["message"])
        self.assertEqual(message["priority"], "3")
        self.assertEqual(message["click"], "https://github.com/owner/repo/actions/runs/123")

    def test_partial_or_quality_failed_session_is_high_priority(self):
        message = build_benchmark_notification(
            {
                "available": True,
                "status": "completed",
                "session_number": 7,
                "summary": {
                    "quality_status": "degraded",
                    "persisted": 15,
                    "expected": 15,
                    "succeeded": 12,
                    "failed": 2,
                    "skipped": 1,
                    "schema_passed": 10,
                    "actual_tokens": 9000,
                },
                "attempts": [
                    {
                        "task": "metadata",
                        "provider": "groq",
                        "model_id": "model-a",
                        "status": "failed",
                        "schema_pass": False,
                        "error_type": "RateLimitError",
                        "error_message": "sensitive raw provider details",
                    }
                ],
            }
        )
        self.assertIn("needs attention", message["title"])
        self.assertEqual(message["priority"], "5")
        self.assertIn("metadata — groq/model-a: failed", message["message"])
        self.assertIn("RateLimitError", message["message"])
        self.assertNotIn("sensitive raw provider details", message["message"])
        self.assertIn("Production routing was not changed", message["message"])

    def test_pre_session_worker_exception_has_safe_alert(self):
        message = build_benchmark_exception_notification(
            "SupabaseUnavailable",
            workflow_url="https://github.com/owner/repo/actions/runs/456",
        )
        self.assertEqual(message["priority"], "5")
        self.assertIn("stopped before it could report", message["message"])
        self.assertIn("SupabaseUnavailable", message["message"])
        self.assertEqual(message["click"], "https://github.com/owner/repo/actions/runs/456")


if __name__ == "__main__":
    unittest.main()
