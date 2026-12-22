import unittest
from unittest.mock import patch

import ai_model_benchmark_worker as worker


class BenchmarkWorkerLoggingTests(unittest.TestCase):
    def test_quality_issues_fail_workflow_even_when_all_results_were_persisted(self):
        outcome = {
            "available": True,
            "session_number": 4,
            "max_sessions": 30,
            "status": "completed",
            "summary": {
                "expected": 15,
                "persisted": 15,
                "succeeded": 7,
                "failed": 8,
                "skipped": 0,
                "schema_passed": 5,
                "schema_pass_rate": 5 / 7,
                "actual_tokens": 9084,
                "quality_status": "issues",
            },
            "attempts": [],
        }
        with patch.object(worker, "config_from_environment", return_value={}), patch.object(
            worker, "run_campaign_session", return_value=outcome
        ), self.assertLogs(worker.log, level="ERROR") as captured:
            self.assertEqual(worker.main(), 2)
        self.assertIn("not a clean benchmark run", "\n".join(captured.output))

    def test_clean_completed_benchmark_succeeds(self):
        outcome = {
            "available": True,
            "session_number": 5,
            "max_sessions": 30,
            "status": "completed",
            "summary": {
                "expected": 15,
                "persisted": 15,
                "succeeded": 15,
                "failed": 0,
                "skipped": 0,
                "schema_passed": 15,
                "schema_pass_rate": 1.0,
                "actual_tokens": 9000,
                "quality_status": "clean",
            },
            "attempts": [],
        }
        with patch.object(worker, "config_from_environment", return_value={}), patch.object(
            worker, "run_campaign_session", return_value=outcome
        ):
            self.assertEqual(worker.main(), 0)

    def test_logs_actual_campaign_length_and_redacted_failure_reason(self):
        outcome = {
            "available": True,
            "session_number": 3,
            "max_sessions": 28,
            "status": "partial",
            "summary": {
                "succeeded": 3,
                "failed": 12,
                "skipped": 0,
                "schema_pass_rate": 1.0,
                "actual_tokens": 2893,
            },
            "attempts": [{
                "task": "metadata_editor",
                "provider": "openrouter",
                "model_id": "example/model:free",
                "status": "failed",
                "schema_pass": None,
                "latency_ms": 1200,
                "actual_tokens": None,
                "error_type": "LLMError",
                "error_message": "LLMError: HTTP 429 upstream rate limit",
            }],
        }
        with patch.object(worker, "config_from_environment", return_value={}), patch.object(
            worker, "run_campaign_session", return_value=outcome
        ), self.assertLogs(worker.log, level="INFO") as captured:
            self.assertEqual(worker.main(), 1)

        output = "\n".join(captured.output)
        self.assertIn("session 3/28", output)
        self.assertIn("HTTP 429 upstream rate limit", output)
        self.assertIn("12", output)


if __name__ == "__main__":
    unittest.main()
