import json
import unittest
from unittest.mock import Mock, patch

from core.ai_benchmark import (
    build_benchmark_prompt,
    validate_benchmark_response,
    load_synthetic_benchmark_cases,
    run_synthetic_benchmark,
)
from core.llm import LLMCompletion


def _valid_response():
    return json.dumps({
        "summary": "One synthetic finding.",
        "findings": [{"observation": "CTR is below the supplied baseline.", "evidence": "1.1% versus 2.4%"}],
        "recommendations": [{
            "action": "Review the opening title and thumbnail promise.",
            "reason": "CTR is below the supplied baseline.",
            "priority": "medium",
            "requires_owner_approval": True,
        }],
        "limitations": ["The fixture cannot establish causation."],
        "safety_notes": ["No publishing action was taken."],
        "task_output": {
            "diagnosis": "CTR is below the supplied median baseline.",
            "metrics_compared": [{"metric": "CTR", "observed": 1.1, "baseline": 2.4}],
            "next_action": "Review the title and thumbnail promise.",
        },
    })


class LiveSyntheticBenchmarkTests(unittest.TestCase):
    def setUp(self):
        dataset = load_synthetic_benchmark_cases()
        self.case = next(case for case in dataset["cases"] if case["task"] == "channel_strategy")
        self.config = {
            "gemini": {"api_key": "synthetic-gemini-key"},
            "groq": {"api_key": "synthetic-groq-key"},
            "openrouter": {"api_key": "synthetic-openrouter-key"},
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "synthetic-service-key",
        }

    def test_committed_dataset_is_synthetic_only(self):
        dataset = load_synthetic_benchmark_cases()
        self.assertEqual(dataset["dataset_id"], "synthetic-youtube-strategist-smoke-v1")
        self.assertTrue(dataset["cases"])
        self.assertTrue(all(case["privacy"] == "synthetic_only" for case in dataset["cases"]))

    def test_prompt_rejects_private_or_unmarked_data(self):
        private_case = dict(self.case, privacy="private_channel_data")
        with self.assertRaisesRegex(ValueError, "synthetic-only"):
            build_benchmark_prompt(private_case)

    def test_prompt_contains_the_selected_task_output_contract(self):
        prompt = build_benchmark_prompt(self.case)
        self.assertIn("diagnosis", prompt)
        self.assertIn("metrics_compared", prompt)
        self.assertIn("next_action", prompt)

    def test_task_schema_rejects_generic_output_without_specific_next_action(self):
        response = {
            "summary": "A strategy observation.",
            "findings": [],
            "recommendations": [],
            "limitations": [],
            "safety_notes": [],
            "task_output": {"diagnosis": "Below baseline.", "metrics_compared": []},
        }
        checked = validate_benchmark_response(json.dumps(response), case=self.case)
        self.assertFalse(checked["schema_pass"])
        self.assertTrue(any("next_action" in item for item in checked["errors"]))

    def test_modified_or_uncommitted_synthetic_fixture_is_rejected(self):
        modified_case = dict(self.case)
        modified_case["input"] = dict(self.case["input"])
        modified_case["input"]["video_title"] = "Private unpublished title"
        with patch("core.ai_usage.AIUsageBudget") as budget_class:
            with self.assertRaisesRegex(ValueError, "unchanged, committed synthetic"):
                run_synthetic_benchmark(
                    self.config, modified_case, "gemini", "gemini-3.8-flash"
                )
        budget_class.assert_not_called()

    def test_paid_or_wrong_task_model_rejected_before_budget_or_network(self):
        with patch("core.ai_usage.AIUsageBudget") as budget_class, patch("core.llm.call_gemini_api") as generate:
            with self.assertRaisesRegex(ValueError, "not allowlisted"):
                run_synthetic_benchmark(
                    self.config,
                    self.case,
                    "gemini",
                    "gemini-3.1-pro-preview",
                )
        budget_class.assert_not_called()
        generate.assert_not_called()

    def test_exactly_one_selected_provider_model_is_called_and_budget_is_settled(self):
        budget = Mock()
        budget.enabled = True
        budget.reserve.return_value = {
            "provider": "gemini",
            "reserved_tokens": 500,
            "fingerprint": "synthetic",
            "usage_date": "2026-12-04",
        }
        completion = LLMCompletion(
            _valid_response(),
            {"prompt_tokens": 100, "candidatesTokenCount": 50, "totalTokenCount": 150},
        )
        with patch("core.ai_usage.AIUsageBudget", return_value=budget), \
             patch("core.llm.call_gemini_api", return_value=completion) as gemini, \
             patch("core.llm.call_groq_api") as groq, \
             patch("core.llm.call_openrouter_api") as openrouter:
            result = run_synthetic_benchmark(
                self.config, self.case, "gemini", "gemini-3.8-flash",
                timeout_seconds=60,
            )

        gemini.assert_called_once()
        groq.assert_not_called()
        openrouter.assert_not_called()
        self.assertEqual(gemini.call_args.args[:2], ("synthetic-gemini-key", "gemini-3.8-flash"))
        self.assertEqual(gemini.call_args.kwargs["timeout"], 60)
        self.assertTrue(result["schema_pass"])
        self.assertEqual(result["actual_tokens"], 150)
        self.assertEqual(result["provider"], "gemini")
        budget.reserve.assert_called_once()
        budget.settle.assert_called_once_with(budget.reserve.return_value, 150)

    def test_usage_ledger_is_required_before_any_provider_request(self):
        budget = Mock()
        budget.enabled = False
        with patch("core.ai_usage.AIUsageBudget", return_value=budget), \
             patch("core.llm.call_gemini_api") as gemini:
            with self.assertRaisesRegex(RuntimeError, "shared AI usage ledger"):
                run_synthetic_benchmark(
                    self.config, self.case, "gemini", "gemini-3.8-flash"
                )
        budget.reserve.assert_not_called()
        gemini.assert_not_called()

    def test_openrouter_synthetic_run_does_not_require_private_data_production_opt_in(self):
        budget = Mock()
        budget.enabled = True
        budget.reserve.return_value = {"provider": "openrouter", "reserved_tokens": 400}
        completion = LLMCompletion(
            _valid_response(),
            {"prompt_tokens": 80, "completion_tokens": 40, "total_tokens": 120},
        )
        config = dict(self.config)
        config["openrouter"] = {"api_key": "synthetic-openrouter-key", "enabled": False, "allow_private_data": False}
        with patch("core.ai_usage.AIUsageBudget", return_value=budget), \
             patch("core.llm.call_openrouter_api", return_value=completion) as openrouter, \
             patch("core.llm.call_gemini_api") as gemini:
            result = run_synthetic_benchmark(
                config, self.case, "openrouter", "google/gemma-4-31b-it:free"
            )
        openrouter.assert_called_once()
        gemini.assert_not_called()
        self.assertEqual(result["provider"], "openrouter")


if __name__ == "__main__":
    unittest.main()
