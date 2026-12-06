import unittest

from core.ai_benchmark_campaign import (
    CORE_TASKS,
    MAX_SESSIONS,
    PROVIDERS,
    build_benchmark_plan,
)
from core.ai_benchmark import load_synthetic_benchmark_cases
from core.ai_model_registry import get_all_task_model_candidates


class BenchmarkCampaignPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = load_synthetic_benchmark_cases()

    def test_each_session_keeps_fifteen_evaluations_and_same_task_fixture_across_providers(self):
        for session_number in range(1, MAX_SESSIONS + 1):
            plan = build_benchmark_plan(self.dataset, session_number)
            self.assertEqual(len(plan), 15)
            self.assertEqual({item["task"] for item in plan}, set(CORE_TASKS))
            for task in CORE_TASKS:
                rows = [item for item in plan if item["task"] == task]
                self.assertEqual({item["provider"] for item in rows}, set(PROVIDERS))
                self.assertEqual(len(rows), 3)
                self.assertEqual(len({item["case"]["id"] for item in rows}), 1)

    def test_all_task_eligible_free_models_are_in_the_rotation(self):
        plans = [
            build_benchmark_plan(self.dataset, session_number)
            for session_number in range(1, MAX_SESSIONS + 1)
        ]
        for task in CORE_TASKS:
            for provider in PROVIDERS:
                expected = set(get_all_task_model_candidates(task, provider, require_json=True))
                observed = {
                    item["model_id"]
                    for plan in plans
                    for item in plan
                    if item["task"] == task and item["provider"] == provider
                }
                self.assertTrue(expected, f"No eligible model candidates for {provider}/{task}")
                self.assertEqual(observed, expected, f"Rotation missed a free model for {provider}/{task}")

    def test_model_rotation_changes_candidates_instead_of_reusing_a_fixed_first_choice(self):
        first = build_benchmark_plan(self.dataset, 1)
        second = build_benchmark_plan(self.dataset, 2)
        for task in CORE_TASKS:
            for provider in PROVIDERS:
                first_row = next(item for item in first if item["task"] == task and item["provider"] == provider)
                candidates = get_all_task_model_candidates(task, provider, require_json=True)
                self.assertEqual(first_row["candidate_count"], len(candidates))
                if len(candidates) > 1:
                    second_row = next(item for item in second if item["task"] == task and item["provider"] == provider)
                    self.assertNotEqual(first_row["model_id"], second_row["model_id"])

    def test_each_candidate_is_repeated_across_different_synthetic_fixtures(self):
        plans = [
            build_benchmark_plan(self.dataset, session_number)
            for session_number in range(1, MAX_SESSIONS + 1)
        ]
        for task in CORE_TASKS:
            for provider in PROVIDERS:
                candidates = get_all_task_model_candidates(task, provider, require_json=True)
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

    def test_campaign_is_limited_to_twenty_eight_sessions(self):
        self.assertEqual(MAX_SESSIONS, 28)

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


if __name__ == "__main__":
    unittest.main()
