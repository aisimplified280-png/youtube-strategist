import unittest
from unittest.mock import patch

from core.llm import LLMError, LLMRouter, resolve_ai_profile


class LLMRouterProviderOrderTests(unittest.TestCase):
    def test_gemini_is_primary_even_when_groq_credentials_exist(self):
        router = LLMRouter({
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
        })
        with patch("core.llm.call_gemini_api", return_value="Gemini response") as gemini, patch(
            "core.llm.call_groq_api"
        ) as groq:
            result = router.generate("prompt")

        self.assertEqual(result, ("Gemini response", "Gemini", "gemini-primary"))
        gemini.assert_called_once()
        self.assertEqual(gemini.call_args.args[:3], ("gemini-key", "gemini-primary", "prompt"))
        groq.assert_not_called()

    def test_gemini_failure_uses_groq_when_both_keys_are_available(self):
        router = LLMRouter({
            "ai": {"allow_model_fallbacks": False},
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("quota exhausted", provider="gemini", status_code=429, recoverable=True),
        ) as gemini, patch("core.llm.call_groq_api", return_value="Groq fallback") as groq:
            result = router.generate("prompt")

        self.assertEqual(result, ("Groq fallback", "Groq", "groq-primary"))
        gemini.assert_called_once()
        groq.assert_called_once()
        self.assertEqual(groq.call_args.args[:3], ("groq-key", "groq-primary", "prompt"))

    def test_cross_provider_fallback_can_be_disabled_by_owner_policy(self):
        router = LLMRouter({
            "ai": {"provider": "gemini", "allow_model_fallbacks": False, "allow_cross_provider_fallback": False},
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("quota exhausted", provider="gemini", recoverable=True),
        ) as gemini, patch("core.llm.call_groq_api") as groq:
            with self.assertRaisesRegex(LLMError, "cross_provider_fallback=False"):
                router.generate("prompt")
        gemini.assert_called_once()
        groq.assert_not_called()

    def test_nonrecoverable_gemini_error_does_not_consume_groq_fallback(self):
        router = LLMRouter({
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("invalid request", provider="gemini", status_code=400, recoverable=False),
        ), patch("core.llm.call_groq_api") as groq:
            with self.assertRaisesRegex(LLMError, "non-recoverably"):
                router.generate("prompt")
        groq.assert_not_called()

    def test_model_fallback_chain_is_enabled_by_default_for_configured_models(self):
        router = LLMRouter({
            "gemini": {
                "api_key": "gemini-key",
                "model": "gemini-primary",
                "fallback_models": ["gemini-fallback"],
            }
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=[
                LLMError("model unavailable", provider="gemini", status_code=503, recoverable=True),
                "Fallback response",
            ],
        ) as gemini:
            result = router.generate("prompt")
        self.assertEqual(result, ("Fallback response", "Gemini", "gemini-fallback"))
        self.assertEqual(gemini.call_count, 2)

    def test_model_fallbacks_can_be_disabled_explicitly(self):
        router = LLMRouter({
            "ai": {"allow_model_fallbacks": False},
            "gemini": {
                "api_key": "gemini-key",
                "model": "gemini-primary",
                "fallback_models": ["gemini-fallback"],
            }
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("model unavailable", provider="gemini", recoverable=True),
        ) as gemini:
            with self.assertRaises(LLMError):
                router.generate("prompt")
        gemini.assert_called_once()

    def test_groq_is_used_when_explicitly_selected(self):
        router = LLMRouter({
            "ai": {"provider": "groq"},
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
        })
        with patch("core.llm.call_groq_api", return_value="Groq response") as groq, patch(
            "core.llm.call_gemini_api"
        ) as gemini:
            result = router.generate("prompt")
        self.assertEqual(result, ("Groq response", "Groq", "groq-primary"))
        groq.assert_called_once()
        gemini.assert_not_called()

    def test_routine_tasks_get_the_cost_efficient_flash_lite_profile(self):
        profile = resolve_ai_profile({
            "gemini": {"api_key": "gemini-key"},
        }, task="comments")
        self.assertEqual(profile["gemini_model"], "gemini-3.1-flash-lite")
        self.assertEqual(profile["generation"]["thinking_level"], "MINIMAL")
        self.assertLessEqual(profile["generation"]["max_output_tokens"], 1000)
        self.assertFalse(profile["allow_cross_provider_fallback"])

    def test_interactive_metadata_editor_gets_medium_reasoning_profile(self):
        profile = resolve_ai_profile({
            "gemini": {"api_key": "gemini-key"},
            "groq": {"api_key": "groq-key"},
        }, task="metadata_editor")
        self.assertEqual(profile["gemini_model"], "gemini-3.8-flash")
        self.assertEqual(profile["generation"]["thinking_level"], "MEDIUM")
        self.assertEqual(profile["generation"]["max_output_tokens"], 4096)
        self.assertTrue(profile["allow_cross_provider_fallback"])

    def test_batch_metadata_uses_lower_cost_flash_lite_profile(self):
        profile = resolve_ai_profile({
            "gemini": {"api_key": "gemini-key"},
            "groq": {"api_key": "groq-key"},
        }, task="batch_metadata")
        self.assertEqual(profile["gemini_model"], "gemini-3.1-flash-lite")
        self.assertEqual(profile["generation"]["thinking_level"], "LOW")
        self.assertEqual(profile["generation"]["max_output_tokens"], 4096)
        self.assertTrue(profile["allow_cross_provider_fallback"])

    def test_heavy_strategy_tasks_keep_the_higher_reasoning_profile(self):
        profile = resolve_ai_profile({
            "gemini": {"api_key": "gemini-key"},
            "groq": {"api_key": "groq-key"},
        }, task="channel_strategy")
        self.assertEqual(profile["gemini_model"], "gemini-3.8-flash")
        self.assertEqual(profile["generation"]["thinking_level"], "HIGH")
        self.assertEqual(profile["groq_model"], "openai/gpt-oss-120b")
        self.assertTrue(profile["allow_cross_provider_fallback"])

    def test_batch_task_uses_its_specific_model_configuration(self):
        profile = resolve_ai_profile({
            "gemini": {
                "api_key": "gemini-key",
                "model": "general-model",
                "batch_model": "batch-model",
                "batch_fallback_models": ["batch-fallback"],
            }
        }, task="batch_metadata")
        self.assertEqual(profile["provider"], "gemini")
        self.assertEqual(profile["gemini_model"], "batch-model")
        self.assertEqual(profile["gemini_fallbacks"], ["batch-fallback"])
        self.assertTrue(profile["allow_model_fallbacks"])
        self.assertFalse(profile["allow_cross_provider_fallback"])

    @patch("core.llm.AIUsageBudget")
    def test_exhausted_gemini_budget_skips_provider_and_uses_available_groq_budget(self, budget_class):
        from core.ai_usage import AIUsageBudgetError
        budget = budget_class.return_value
        budget.reserve.side_effect = [
            AIUsageBudgetError("Gemini daily token budget reached"),
            {"provider": "groq", "reserved_tokens": 500},
        ]
        router = LLMRouter({
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
        })
        with patch("core.llm.call_gemini_api") as gemini, patch(
            "core.llm.call_groq_api", return_value="Groq under remaining budget"
        ) as groq:
            result = router.generate("prompt")

        self.assertEqual(result, ("Groq under remaining budget", "Groq", "groq-primary"))
        gemini.assert_not_called()
        groq.assert_called_once()
        self.assertEqual(budget.reserve.call_count, 2)
        budget.settle.assert_called_once_with(
            {"provider": "groq", "reserved_tokens": 500}, None
        )

    @patch("core.llm.AIUsageBudget")
    def test_exhausted_budgets_prevent_all_provider_calls(self, budget_class):
        from core.ai_usage import AIUsageBudgetError
        budget = budget_class.return_value
        budget.reserve.side_effect = [
            AIUsageBudgetError("Gemini budget exhausted"),
            AIUsageBudgetError("Groq budget exhausted"),
        ]
        router = LLMRouter({
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
        })
        with patch("core.llm.call_gemini_api") as gemini, patch(
            "core.llm.call_groq_api"
        ) as groq:
            with self.assertRaisesRegex(LLMError, "Groq budget exhausted"):
                router.generate("prompt")
        gemini.assert_not_called()
        groq.assert_not_called()
        self.assertEqual(budget.reserve.call_count, 2)

    def test_no_selected_or_fallback_provider_key_fails_closed(self):
        router = LLMRouter({"gemini": {}, "groq": {}})
        with patch("core.llm.call_groq_api") as groq, patch("core.llm.call_gemini_api") as gemini:
            with self.assertRaisesRegex(LLMError, "No API key configured"):
                router.generate("prompt")
        groq.assert_not_called()
        gemini.assert_not_called()


if __name__ == "__main__":
    unittest.main()
