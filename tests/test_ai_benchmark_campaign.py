import unittest
from unittest.mock import patch

from core.ai_benchmark_campaign import (
    CORE_TASKS,
    MAX_SESSIONS,
    TASK_OUTPUT_TOKEN_BUDGETS,
    TASK_TIMEOUT_SECONDS,
    PROVIDERS,
    build_benchmark_plan,
    _run_with_transient_retry,
    _retry_delay_seconds,
    _classify_session_status,
)
from core.ai_benchmark import load_synthetic_benchmark_cases
from core.ai_model_registry import get_all_free_benchmark_models, get_model_record


class BenchmarkCampaignPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = load_synthetic_benchmark_cases()

    def test_each_session_keeps_ten_primary_provider_evaluations(self):
        for session_number in range(1, MAX_SESSIONS + 1):
            plan = build_benchmark_plan(self.dataset, session_number)
            self.assertEqual(len(plan), len(CORE_TASKS) * len(PROVIDERS))
            self.assertEqual({item["task"] for item in plan}, set(CORE_TASKS))
            for task in CORE_TASKS:
                rows = [item for item in plan if item["task"] == task]
                self.assertEqual({item["provider"] for item in rows}, set(PROVIDERS))
                self.assertEqual(len(rows), len(PROVIDERS))
                self.assertEqual(len({item["case"]["id"] for item in rows}), 1)

    def test_every_general_purpose_free_model_is_tested_on_every_core_task(self):
        plans = [
            build_benchmark_plan(self.dataset, session_number)
            for session_number in range(1, MAX_SESSIONS + 1)
        ]
        for task in CORE_TASKS:
            for provider in PROVIDERS:
                expected = {
                    model_id for model_id in get_all_free_benchmark_models(provider)
                    if task in (get_model_record(provider, model_id) or {}).get("tasks", [])
                }
                observed = {
                    item["model_id"]
                    for plan in plans
                    for item in plan
                    if item["task"] == task and item["provider"] == provider
                }
                self.assertTrue(expected, f"No free model candidates for {provider}/{task}")
                self.assertEqual(observed, expected, f"Rotation missed a free model for {provider}/{task}")

    def test_task_ineligible_text_only_models_are_not_sent_to_core_task_benchmarks(self):
        text_only_candidate = "nvidia/nemotron-3.5-lightning:free"
        record = get_model_record("openrouter", text_only_candidate)
        self.assertFalse(record["supports_json"])
        for task in CORE_TASKS:
            self.assertNotIn(task, record["tasks"])
        for session_number in range(1, MAX_SESSIONS + 1):
            plan = build_benchmark_plan(self.dataset, session_number)
            self.assertNotIn(
                text_only_candidate,
                {item["model_id"] for item in plan if item["provider"] == "openrouter"},
            )

    def test_model_marked_unavailable_is_excluded_from_benchmark_rotation(self):
        unavailable = "baidu/ernie-5.5-flash-preview:free"
        self.assertNotIn(unavailable, get_all_free_benchmark_models("openrouter"))

    def test_retired_gemini_25_pro_is_excluded_from_benchmark_rotation(self):
        self.assertNotIn("gemini-2.5-pro", get_all_free_benchmark_models("gemini"))
        for session_number in range(1, MAX_SESSIONS + 1):
            plan = build_benchmark_plan(self.dataset, session_number)
            self.assertNotIn("gemini-2.5-pro", {item["model_id"] for item in plan})

    def test_model_rotation_changes_candidates_instead_of_reusing_a_fixed_first_choice(self):
        first = build_benchmark_plan(self.dataset, 1)
        second = build_benchmark_plan(self.dataset, 2)
        for task in CORE_TASKS:
            for provider in PROVIDERS:
                first_row = next(item for item in first if item["task"] == task and item["provider"] == provider)
                candidates = [
                    model_id for model_id in get_all_free_benchmark_models(provider)
                    if task in (get_model_record(provider, model_id) or {}).get("tasks", [])
                ]
                self.assertEqual(first_row["candidate_count"], len(candidates))
                if len(candidates) > 1:
                    second_row = next(item for item in second if item["task"] == task and item["provider"] == provider)
                    self.assertNotEqual(first_row["model_id"], second_row["model_id"])

    def test_each_model_is_repeated_across_different_synthetic_fixtures(self):
        plans = [
            build_benchmark_plan(self.dataset, session_number)
            for session_number in range(1, MAX_SESSIONS + 1)
        ]
        for task in CORE_TASKS:
            for provider in PROVIDERS:
                candidates = [
                    model_id for model_id in get_all_free_benchmark_models(provider)
                    if task in (get_model_record(provider, model_id) or {}).get("tasks", [])
                ]
                observed = [
                    item for plan in plans for item in plan
                    if item["task"] == task and item["provider"] == provider
                ]
                counts = {}
                fixtures = {}
                for item in observed:
                    counts[item["model_id"]] = counts.get(item["model_id"], 0) + 1
                    fixtures.setdefault(item["model_id"], set()).add(item["case"]["id"])
                for model_id in candidates:
                    self.assertGreaterEqual(counts.get(model_id, 0), 2)
                    self.assertGreaterEqual(len(fixtures.get(model_id, set())), 2)

    def test_long_form_tasks_have_token_budgets_above_the_old_truncation_limit(self):
        self.assertGreaterEqual(TASK_OUTPUT_TOKEN_BUDGETS["channel_strategy"], 3000)
        self.assertGreaterEqual(TASK_OUTPUT_TOKEN_BUDGETS["retention"], 3000)
        self.assertGreater(TASK_OUTPUT_TOKEN_BUDGETS["metadata_editor"], 800)
        self.assertGreater(TASK_OUTPUT_TOKEN_BUDGETS["comments"], 600)
        self.assertLessEqual(TASK_OUTPUT_TOKEN_BUDGETS["comments"], 800)

    def test_reasoning_heavy_tasks_have_longer_benchmark_timeouts(self):
        self.assertEqual(TASK_TIMEOUT_SECONDS["channel_strategy"], 60)
        self.assertEqual(TASK_TIMEOUT_SECONDS["retention"], 60)
        self.assertEqual(TASK_TIMEOUT_SECONDS["comments"], 45)
        self.assertEqual(TASK_TIMEOUT_SECONDS["metadata_editor"], 45)
        self.assertEqual(TASK_TIMEOUT_SECONDS["playlist"], 45)
        self.assertTrue(all(30 < seconds <= 120 for seconds in TASK_TIMEOUT_SECONDS.values()))

    def test_campaign_is_limited_to_thirty_daily_sessions(self):
        self.assertEqual(MAX_SESSIONS, 30)

    def test_every_task_has_five_committed_synthetic_fixture_variants(self):
        ids = {case["id"] for case in self.dataset["cases"]}
        fixture_ids = {
            "metadata_editor": tuple(f"metadata-{index:03d}" for index in range(1, 6)),
            "channel_strategy": ("strategy-001", "strategy-002", "strategy-003", "strategy-004", "strategy-005"),
            "playlist": tuple(f"playlist-{index:03d}" for index in range(1, 6)),
            "retention": tuple(f"retention-{index:03d}" for index in range(1, 6)),
            "comments": tuple(f"comments-{index:03d}" for index in range(1, 6)),
        }
        for task, expected_ids in fixture_ids.items():
            self.assertIn(task, CORE_TASKS)
            for fixture_id in expected_ids:
                self.assertIn(fixture_id, ids)


    def test_session_completion_depends_on_persisted_outcomes_not_model_success(self):
        # A model failure or schema failure is a benchmark result, not a lost run.
        self.assertEqual(_classify_session_status(10, 10), "completed")

    def test_session_is_partial_when_some_terminal_outcomes_were_not_persisted(self):
        self.assertEqual(_classify_session_status(10, 9), "partial")

    def test_session_fails_when_no_outcomes_were_persisted(self):
        self.assertEqual(_classify_session_status(10, 0), "failed")

    def test_transient_provider_429_is_retried_once_with_backoff(self):
        calls = []
        def operation():
            calls.append(True)
            if len(calls) == 1:
                raise RuntimeError("OpenRouter HTTP 429: temporarily rate-limited upstream")
            return {"schema_pass": True}
        with patch("core.ai_benchmark_campaign.time.sleep") as sleep:
            result = _run_with_transient_retry(operation, max_attempts=2)
        self.assertEqual(result, {"schema_pass": True})
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(5.0)

    def test_rate_limit_retries_twice_with_progressive_backoff(self):
        calls = []
        def operation():
            calls.append(True)
            if len(calls) < 3:
                raise RuntimeError("OpenRouter HTTP 429: temporarily rate-limited upstream")
            return {"schema_pass": True}
        with patch("core.ai_benchmark_campaign.time.sleep") as sleep:
            result = _run_with_transient_retry(operation, max_attempts=3)
        self.assertEqual(result, {"schema_pass": True})
        self.assertEqual(len(calls), 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5.0, 10.0])

    def test_timeout_gets_only_one_retry(self):
        calls = []
        def operation():
            calls.append(True)
            raise RuntimeError("Gemini request timed out after 30s.")
        with patch("core.ai_benchmark_campaign.time.sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                _run_with_transient_retry(operation, max_attempts=3)
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(2.0)

    def test_empty_completion_is_retried_once(self):
        calls = []
        def operation():
            calls.append(True)
            if len(calls) == 1:
                raise RuntimeError("OpenRouter returned an empty or invalid completion.")
            return {"schema_pass": True}
        with patch("core.ai_benchmark_campaign.time.sleep") as sleep:
            result = _run_with_transient_retry(operation, max_attempts=3)
        self.assertEqual(result, {"schema_pass": True})
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(2.0)

    def test_retry_after_header_is_respected_and_capped(self):
        class RateLimitError(Exception):
            response_headers = {"retry_after": "45"}
        self.assertEqual(_retry_delay_seconds(RateLimitError(), 0), 30.0)

    def test_non_transient_model_unavailable_error_is_not_retried(self):
        calls = []
        def operation():
            calls.append(True)
            raise RuntimeError("OpenRouter HTTP 404: model is unavailable for free")
        with patch("core.ai_benchmark_campaign.time.sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 404"):
                _run_with_transient_retry(operation, max_attempts=2)
        self.assertEqual(len(calls), 1)
        sleep.assert_not_called()

    def test_usage_budget_errors_are_never_retried(self):
        calls = []
        class AIUsageBudgetError(Exception):
            pass
        def operation():
            calls.append(True)
            raise AIUsageBudgetError("daily request budget exhausted")
        with patch("core.ai_benchmark_campaign.time.sleep") as sleep:
            with self.assertRaisesRegex(AIUsageBudgetError, "budget exhausted"):
                _run_with_transient_retry(operation, max_attempts=2)
        self.assertEqual(len(calls), 1)
        sleep.assert_not_called()

if __name__ == "__main__":
    unittest.main()
