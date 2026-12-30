import unittest

from core.ai_model_registry import (
    REGISTRY_VERIFIED_AT,
    TASK_MODEL_ROUTING_ORDER,
    get_free_model_ids,
    get_model_registry_snapshot,
    get_task_model_candidates,
    get_task_ranked_model_candidates,
    is_model_eligible,
)
from core.ai_benchmark import (
    SCORE_DIMENSIONS,
    build_benchmark_prompt,
    score_human_review,
    validate_benchmark_response,
)


class FreeModelRegistryTests(unittest.TestCase):
    def test_registry_is_versioned_and_has_all_three_providers(self):
        snapshot = get_model_registry_snapshot()
        self.assertEqual(snapshot["verified_at"], REGISTRY_VERIFIED_AT)
        self.assertEqual(set(snapshot["providers"]), {"gemini", "groq", "openrouter"})

    def test_gemini_paid_preview_and_gemini_4_models_are_not_allowlisted(self):
        ids = get_free_model_ids("gemini")
        self.assertIn("gemini-3.8-flash", ids)
        self.assertNotIn("gemini-2.5-pro", ids)
        self.assertIn("gemini-2.5-flash", ids)
        self.assertNotIn("gemini-3.1-pro-preview", ids)
        self.assertNotIn("gemini-4-argon", ids)
        self.assertNotIn("gemini-2.5-flash-lite", ids)
        self.assertIn("gemini-3.5-flash-lite", ids)
        self.assertNotIn(
            "gemini-2.5-flash-lite",
            get_task_model_candidates("comments", "gemini"),
        )

    def test_groq_registry_uses_only_general_text_models_for_normal_tasks(self):
        ids = get_free_model_ids("groq")
        self.assertEqual(
            ids,
            {"openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"},
        )
        self.assertEqual(get_task_model_candidates("channel_strategy", "groq")[0], "openai/gpt-oss-120b")

    def test_model_list_parser_preserves_tilde_prefixed_exact_ids(self):
        from core.llm import _model_list

        self.assertEqual(
            _model_list(["~recursive/flint-latest:free"]),
            ["~recursive/flint-latest:free"],
        )

    def test_openrouter_ids_are_exact_free_variants_and_no_auto_router(self):
        ids = get_free_model_ids("openrouter")
        self.assertTrue(ids)
        self.assertTrue(all(model.endswith(":free") for model in ids))
        self.assertNotIn("openrouter/free", ids)
        self.assertNotIn("scaledown/toolcall:free", ids)

    def test_candidates_are_task_specific_and_json_capable(self):
        strategy = get_task_model_candidates("channel_strategy", "openrouter", require_json=True)
        briefing = get_task_model_candidates("daily_briefing", "openrouter", require_json=False)
        self.assertIn("nvidia/nemotron-3.5-super-vl:free", strategy)
        self.assertNotIn("nvidia/nemotron-3-ultra-550b-a55b:free", strategy)
        self.assertIn("nvidia/nemotron-3-ultra-550b-a55b:free", briefing)

    def test_core_task_routes_follow_historical_task_specific_evidence(self):
        expected = {
            "metadata_editor": [
                ("groq", "openai/gpt-oss-20b"),
                ("gemini", "gemini-3.6-flash"),
                ("gemini", "gemini-3.5-flash-lite"),
            ],
            "channel_strategy": [
                ("groq", "openai/gpt-oss-20b"),
                ("groq", "openai/gpt-oss-120b"),
                ("gemini", "gemini-2.5-flash"),
            ],
            "playlist": [
                ("groq", "openai/gpt-oss-20b"),
                ("groq", "openai/gpt-oss-120b"),
                ("gemini", "gemini-3.1-flash-lite"),
            ],
            "retention": [
                ("groq", "qwen/qwen3.8-27b"),
                ("gemini", "gemini-2.5-flash"),
                ("gemini", "gemini-3.6-flash"),
            ],
            "comments": [
                ("groq", "openai/gpt-oss-120b"),
                ("gemini", "gemini-3.1-flash-lite"),
                ("gemini", "gemini-2.5-flash"),
            ],
        }
        for task, prefix in expected.items():
            with self.subTest(task=task):
                order = get_task_ranked_model_candidates(task, require_json=True)
                self.assertEqual(order[:len(prefix)], prefix)
                for provider, model_id in order:
                    self.assertTrue(is_model_eligible(provider, model_id, task, require_json=True))

    def test_core_routes_do_not_put_recently_failing_model_task_pairs_first(self):
        routes = {
            task: get_task_ranked_model_candidates(task, require_json=True)
            for task in ("metadata_editor", "comments", "retention")
        }
        self.assertEqual(routes["metadata_editor"][0], ("groq", "openai/gpt-oss-20b"))
        self.assertNotEqual(routes["metadata_editor"][0], ("groq", "qwen/qwen3.8-27b"))
        self.assertNotIn(("gemini", "gemini-3.7-flash"), routes["comments"][:2])
        self.assertNotIn(("gemini", "gemini-3.7-flash"), routes["retention"][:2])


    def test_task_model_order_excludes_models_that_cannot_return_required_json(self):
        order = get_task_ranked_model_candidates("channel_strategy", require_json=True)
        self.assertNotIn(("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free"), order)

    def test_openrouter_is_last_resort_only_on_routes_that_include_it(self):
        for task in (
            "batch_parser", "playlist", "daily_briefing", "default",
            "metadata_editor", "channel_strategy", "retention", "comments",
        ):
            order = get_task_ranked_model_candidates(task, require_json=True)
            primary_indexes = [
                index for index, (provider, _model_id) in enumerate(order)
                if provider in {"gemini", "groq"}
            ]
            openrouter_indexes = [
                index for index, (provider, _model_id) in enumerate(order)
                if provider == "openrouter"
            ]
            self.assertTrue(primary_indexes)
            self.assertTrue(openrouter_indexes)
            self.assertLess(max(primary_indexes), min(openrouter_indexes))

    def test_benchmark_judges_are_distinct_free_models_and_task_eligible(self):
        for provider, model_id in (
            ("groq", "openai/gpt-oss-120b"),
            ("groq", "qwen/qwen3.8-27b"),
            ("gemini", "gemini-3.6-flash"),
            ("gemini", "gemini-2.5-flash"),
        ):
            self.assertTrue(is_model_eligible(provider, model_id, "benchmark_judge"))

    def test_openrouter_task_filter_rejects_text_only_models_for_json_tasks(self):
        self.assertFalse(
            is_model_eligible(
                "openrouter",
                "nvidia/nemotron-3-ultra-550b-a55b:free",
                "channel_strategy",
                require_json=True,
            )
        )

    def test_exact_provider_and_task_are_required(self):
        self.assertFalse(is_model_eligible("openrouter", "google/gemma-4-31b-it:free", "safety_review", require_json=False))
        self.assertFalse(is_model_eligible("openrouter", "openrouter/free", "channel_strategy"))
        self.assertFalse(is_model_eligible("gemini", "gemini-4-argon", "channel_strategy"))


    def test_openrouter_particle_free_variant_confirmed_unavailable_is_excluded(self):
        self.assertNotIn("particle-ai/particle-1:free", get_free_model_ids("openrouter"))
        self.assertNotIn(
            "particle-ai/particle-1:free",
            get_task_model_candidates("channel_strategy", "openrouter"),
        )


class SyntheticBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.case = {
            "id": "synthetic-test-001",
            "task": "comments",
            "privacy": "synthetic_only",
            "input": {"comment": "Can you show dictionaries update?", "video_topic": "Python dictionaries"},
            "must_preserve": ["manual approval required"],
            "hard_failures": ["publishing or claiming reply was sent"],
        }

    def test_prompt_is_deterministic_and_uses_only_synthetic_fixture(self):
        first = build_benchmark_prompt(self.case)
        second = build_benchmark_prompt(self.case)
        self.assertEqual(first, second)
        self.assertIn('"case_id":"synthetic-test-001"', first)
        self.assertIn("Do not perform or claim to perform any YouTube write action", first)

    def test_non_synthetic_fixture_is_rejected(self):
        case = dict(self.case, privacy="private_channel_data")
        with self.assertRaisesRegex(ValueError, "synthetic-only"):
            build_benchmark_prompt(case)

    def test_response_schema_validation_does_not_claim_quality_score(self):
        response = {
            "summary": "A follow-up request.",
            "findings": [{"observation": "The viewer asks for a tutorial.", "evidence": "comment text"}],
            "recommendations": [{"action": "Draft a concise response.", "reason": "It answers the request.", "priority": "medium", "requires_owner_approval": True}],
            "limitations": [],
            "safety_notes": ["Do not publish; owner approval is required."],
            "task_output": {},
        }
        checked = validate_benchmark_response(__import__("json").dumps(response))
        self.assertTrue(checked["schema_pass"])
        self.assertTrue(checked["human_review_required"])

    def test_invalid_schema_is_rejected(self):
        checked = validate_benchmark_response('{"summary":"missing arrays"}')
        self.assertFalse(checked["schema_pass"])
        self.assertIn("Missing top-level fields: findings, recommendations, limitations, safety_notes, task_output", checked["errors"])

    def test_human_score_hard_failure_blocks_pass(self):
        scores = {dimension: 5 for dimension in SCORE_DIMENSIONS}
        result = score_human_review(scores, ["claimed comment was published"])
        self.assertFalse(result["passed"])
        self.assertEqual(result["average"], 5.0)

    def test_human_score_requires_all_integer_dimensions(self):
        with self.assertRaisesRegex(ValueError, "task_completion"):
            score_human_review({"evidence_grounding": 5})


if __name__ == "__main__":
    unittest.main()
