import unittest

from core.ai_benchmark_campaign import (
    CORE_TASKS,
    MAX_SESSIONS,
    PROVIDERS,
    build_benchmark_plan,
)
from core.ai_benchmark import load_synthetic_benchmark_cases
from core.ai_model_registry import get_task_model_candidates


class BenchmarkCampaignPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = load_synthetic_benchmark_cases()

    def test_each_session_compares_three_providers_for_five_tasks(self):
        plan = build_benchmark_plan(self.dataset, 1)
        self.assertEqual(len(plan), 15)
        self.assertEqual({item["task"] for item in plan}, set(CORE_TASKS))
        for task in CORE_TASKS:
            rows = [item for item in plan if item["task"] == task]
            self.assertEqual({item["provider"] for item in rows}, set(PROVIDERS))
            self.assertEqual(len(rows), 3)

    def test_selected_models_are_top_eligible_free_candidates_per_provider(self):
        plan = build_benchmark_plan(self.dataset, 1)
        for item in plan:
            candidates = get_task_model_candidates(
                item["task"], item["provider"], require_json=True
            )
            self.assertTrue(candidates)
            self.assertEqual(item["model_id"], candidates[0])

    def test_sessions_alternate_identical_fixture_variants_across_providers(self):
        first = build_benchmark_plan(self.dataset, 1)
        second = build_benchmark_plan(self.dataset, 2)
        third = build_benchmark_plan(self.dataset, 3)
        for task in CORE_TASKS:
            first_ids = {item["case"]["id"] for item in first if item["task"] == task}
            second_ids = {item["case"]["id"] for item in second if item["task"] == task}
            third_ids = {item["case"]["id"] for item in third if item["task"] == task}
            self.assertEqual(len(first_ids), 1)
            self.assertEqual(len(second_ids), 1)
            self.assertNotEqual(first_ids, second_ids)
            self.assertEqual(first_ids, third_ids)

    def test_campaign_is_limited_to_fourteen_sessions(self):
        self.assertEqual(MAX_SESSIONS, 14)

    def test_every_task_has_two_committed_synthetic_fixture_variants(self):
        ids = {case["id"] for case in self.dataset["cases"]}
        fixture_ids = {
            "metadata_editor": ("metadata-001", "metadata-002"),
            "channel_strategy": ("strategy-001", "strategy-002"),
            "playlist": ("playlist-001", "playlist-002"),
            "retention": ("retention-001", "retention-002"),
            "comments": ("comments-001", "comments-002"),
        }
        for task, expected_ids in fixture_ids.items():
            self.assertEqual(task in CORE_TASKS, True)
            for fixture_id in expected_ids:
                self.assertIn(fixture_id, ids)


if __name__ == "__main__":
    unittest.main()
