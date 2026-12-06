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

    def test_five_scenarios_rotate_before_repeating(self):
        plans = [build_benchmark_plan(self.dataset, number) for number in range(1, 15)]
        for task in CORE_TASKS:
            scenario_by_session = [
                {item["case"]["id"] for item in plan if item["task"] == task}
                for plan in plans
            ]
            self.assertTrue(all(len(ids) == 1 for ids in scenario_by_session))
            self.assertEqual(len(set().union(*scenario_by_session[:5])), 5)
            self.assertEqual(scenario_by_session[0], scenario_by_session[5])
            self.assertEqual(scenario_by_session[3], scenario_by_session[13])

    def test_all_providers_receive_the_same_fixture_for_each_task_and_session(self):
        for session_number in range(1, 15):
            plan = build_benchmark_plan(self.dataset, session_number)
            for task in CORE_TASKS:
                fixture_ids = {
                    item["case"]["id"] for item in plan if item["task"] == task
                }
                self.assertEqual(len(fixture_ids), 1)

    def test_campaign_is_limited_to_fourteen_sessions(self):
        self.assertEqual(MAX_SESSIONS, 14)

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
