import unittest
from unittest.mock import patch

from core.ai_benchmark_campaign import CORE_TASKS, MAX_SESSIONS, PROVIDERS, build_benchmark_plan


class ThirtyDayBenchmarkTests(unittest.TestCase):
    def test_campaign_is_thirty_sessions_and_rotates_all_free_models(self):
        self.assertEqual(MAX_SESSIONS, 30)
        dataset = {"cases": [
            {"id": f"{task}-{index}", "task": task}
            for task in CORE_TASKS for index in range(5)
        ]}
        with (
            patch(
                "core.ai_benchmark_campaign.get_all_free_benchmark_models",
                side_effect=lambda provider: [f"{provider}-free-a", f"{provider}-free-b"],
            ),
            patch(
                "core.ai_benchmark_campaign.get_model_record",
                side_effect=lambda provider, model: {"tier": "free", "tasks": list(CORE_TASKS)},
            ),
        ):
            first = build_benchmark_plan(dataset, 1)
            second = build_benchmark_plan(dataset, 2)
        self.assertEqual(len(first), len(CORE_TASKS) * len(PROVIDERS))
        self.assertEqual(len(second), len(CORE_TASKS) * len(PROVIDERS))
        self.assertEqual(
            {(item["task"], item["provider"]) for item in first},
            {(item["task"], item["provider"]) for item in second},
        )
        self.assertTrue(all(item["candidate_count"] == 2 for item in first))
        self.assertTrue(all(item["provider"] in {"gemini", "groq"} for item in first))
        self.assertTrue(any(
            first_item["model_id"] != second_item["model_id"]
            for first_item, second_item in zip(first, second)
        ))


if __name__ == "__main__":
    unittest.main()
