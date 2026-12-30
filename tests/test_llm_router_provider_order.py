import unittest
from unittest.mock import Mock, patch

from core.llm import LLMError, LLMRouter, resolve_ai_profile


class LLMRouterCapabilityOrderTests(unittest.TestCase):
    def test_best_task_model_is_first_even_when_multiple_provider_keys_exist(self):
        router = LLMRouter({
            "groq": {"api_key": "groq-key"},
            "gemini": {"api_key": "gemini-key"},
        })
        with patch("core.llm.call_gemini_api", return_value="Gemini response") as gemini, patch(
            "core.llm.call_groq_api"
        ) as groq:
            result = router.generate("prompt")

        self.assertEqual(result, ("Gemini response", "Gemini", "gemini-3.8-flash"))
        gemini.assert_called_once()
        self.assertEqual(gemini.call_args.args[:3], ("gemini-key", "gemini-3.8-flash", "prompt"))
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

        self.assertEqual(result, ("Groq fallback", "Groq", "openai/gpt-oss-20b"))
        gemini.assert_called_once()
        groq.assert_called_once()
        self.assertEqual(groq.call_args.args[:3], ("groq-key", "openai/gpt-oss-20b", "prompt"))

    @patch("core.llm.AIUsageBudget")
    def test_channel_strategy_uses_its_task_specific_groq_primary(self, budget_class):
        budget = budget_class.return_value
        budget.enabled = True
        budget.reserve.return_value = {"provider": "test", "reserved_tokens": 100}
        router = LLMRouter({
            "ai": {
                "provider": "gemini",
                "allow_model_fallbacks": True,
                "allow_cross_provider_fallback": True,
                "tasks": {"channel_strategy": {"generation": {"max_output_tokens": 2600}}},
            },
            "gemini": {"api_key": "gemini-key"},
            "groq": {"api_key": "groq-key"},
            "openrouter": {
                "api_key": "openrouter-key",
                "enabled": True,
                "allow_private_data": True,
            },
        }, task="channel_strategy")
        with patch(
            "core.llm.call_groq_api", return_value="Groq model won"
        ) as groq, patch("core.llm.call_gemini_api") as gemini, patch(
            "core.llm.call_openrouter_api"
        ) as openrouter:
            result = router.generate("prompt")

        self.assertEqual(result, ("Groq model won", "Groq", "openai/gpt-oss-20b"))
        groq.assert_called_once()
        self.assertEqual(groq.call_args.args[1], "openai/gpt-oss-20b")
        gemini.assert_not_called()
        openrouter.assert_not_called()
        self.assertEqual(budget.reserve.call_count, 1)

    @patch("core.llm.AIUsageBudget")
    def test_invalid_structured_response_advances_to_next_ranked_provider(self, budget_class):
        budget = budget_class.return_value
        budget.enabled = True
        budget.reserve.return_value = {"provider": "test", "reserved_tokens": 100}
        router = LLMRouter({
            "ai": {"allow_model_fallbacks": True, "allow_cross_provider_fallback": True},
            "gemini": {"api_key": "gemini-key"},
            "groq": {"api_key": "groq-key"},
        }, task="default")

        def validate(raw):
            if raw != '{"valid":true}':
                raise ValueError("invalid JSON schema")

        with patch(
            "core.llm.call_gemini_api", return_value="not-json"
        ) as gemini, patch(
            "core.llm.call_groq_api", return_value='{"valid":true}'
        ) as groq:
            result = router.generate("prompt", response_validator=validate)

        self.assertEqual(result, ('{"valid":true}', "Groq", "openai/gpt-oss-20b"))
        self.assertEqual(gemini.call_count, 3)
        groq.assert_called_once()
        self.assertEqual(budget.reserve.call_count, 4)
        self.assertEqual(budget.settle.call_count, 4)

    @patch("core.llm.AIUsageBudget")
    def test_groq_413_advances_to_next_compatible_model(self, budget_class):
        budget = budget_class.return_value
        budget.enabled = True
        budget.reserve.return_value = {"provider": "test", "reserved_tokens": 100}
        router = LLMRouter({
            "ai": {
                "provider": "groq",
                "allow_model_fallbacks": True,
                "allow_cross_provider_fallback": False,
            },
            "groq": {"api_key": "groq-key"},
        }, task="default")

        with patch(
            "core.llm.call_groq_api",
            side_effect=[
                LLMError("Request exceeds this model's current limit", provider="groq", status_code=413, recoverable=True),
                "Recovered with next ranked model",
            ],
        ) as groq:
            result = router.generate("small prompt")

        self.assertEqual(result, ("Recovered with next ranked model", "Groq", "qwen/qwen3.8-27b"))
        self.assertEqual(groq.call_args_list[0].args[1], "openai/gpt-oss-20b")
        self.assertEqual(groq.call_args_list[1].args[1], "qwen/qwen3.8-27b")

    @patch("core.llm.AIUsageBudget")
    def test_groq_model_is_skipped_before_request_when_estimated_tpm_would_be_exceeded(self, budget_class):
        budget = budget_class.return_value
        budget.enabled = True
        router = LLMRouter({
            "ai": {
                "provider": "groq",
                "allow_model_fallbacks": False,
                "allow_cross_provider_fallback": False,
            },
            "groq": {"api_key": "groq-key"},
        }, task="metadata_editor")

        with patch("core.llm.call_groq_api") as groq:
            with self.assertRaisesRegex(LLMError, "exceeds the model's listed per-minute ceiling"):
                router.generate("a" * 12000)

        groq.assert_not_called()
        budget.reserve.assert_not_called()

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


    @patch("core.llm.AIUsageBudget")
    def test_groq_json_validation_400_advances_to_next_ranked_provider(self, budget_class):
        budget = budget_class.return_value
        budget.enabled = True
        budget.reserve.return_value = {"provider": "test", "reserved_tokens": 100}
        router = LLMRouter({
            "ai": {
                "provider": "gemini",
                "allow_model_fallbacks": True,
                "allow_cross_provider_fallback": True,
            },
            "gemini": {"api_key": "gemini-key"},
            "groq": {"api_key": "groq-key"},
            "openrouter": {
                "api_key": "openrouter-key",
                "enabled": True,
                "allow_private_data": True,
            },
        }, task="default")
        groq_error = Mock()
        groq_error.status_code = 400
        groq_error.text = (
            '{"error":{"message":"Failed to generate JSON.","code":"json_validate_failed"}}'
        )
        groq_error.json.return_value = {
            "error": {"message": "Failed to generate JSON.", "code": "json_validate_failed"}
        }

        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("temporary Gemini failure", provider="gemini", status_code=503, recoverable=True),
        ) as gemini, patch("core.llm.requests.post", return_value=groq_error) as groq_post, patch(
            "core.llm.call_openrouter_api", return_value="OpenRouter fallback response"
        ) as openrouter:
            result = router.generate("short default prompt")

        self.assertEqual(result, ("OpenRouter fallback response", "OpenRouter", "google/gemma-4-31b-it:free"))
        self.assertEqual(gemini.call_count, 3)
        self.assertEqual(
            [call.args[1] for call in gemini.call_args_list],
            ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"],
        )
        self.assertEqual(groq_post.call_count, 3)
        self.assertEqual(
            [call.kwargs["json"]["model"] for call in groq_post.call_args_list],
            ["openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"],
        )
        self.assertEqual(openrouter.call_count, 1)
        self.assertEqual(openrouter.call_args.args[1], "google/gemma-4-31b-it:free")
        self.assertEqual(budget.reserve.call_count, 7)
        self.assertEqual(budget.settle.call_count, 7)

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
            "ai": {"allow_cross_provider_fallback": False},
            "gemini": {"api_key": "gemini-key"},
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=[
                LLMError("model unavailable", provider="gemini", status_code=503, recoverable=True),
                "Fallback response",
            ],
        ) as gemini:
            result = router.generate("prompt")
        self.assertEqual(result, ("Fallback response", "Gemini", "gemini-3.7-flash"))
        self.assertEqual(gemini.call_count, 2)

    def test_model_fallbacks_can_be_disabled_explicitly(self):
        router = LLMRouter({
            "ai": {"allow_model_fallbacks": False, "allow_cross_provider_fallback": False},
            "gemini": {"api_key": "gemini-key"}
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("model unavailable", provider="gemini", recoverable=True),
        ) as gemini:
            with self.assertRaises(LLMError):
                router.generate("prompt")
        gemini.assert_called_once()

    def test_explicit_provider_selection_does_not_override_task_model_ranking(self):
        router = LLMRouter({
            "ai": {"provider": "groq"},
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
        })
        with patch("core.llm.call_groq_api", return_value="Groq response") as groq, patch(
            "core.llm.call_gemini_api", return_value="Gemini response"
        ) as gemini:
            result = router.generate("prompt")
        self.assertEqual(result, ("Gemini response", "Gemini", "gemini-3.8-flash"))
        gemini.assert_called_once()
        groq.assert_not_called()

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

        self.assertEqual(result, ("Groq under remaining budget", "Groq", "openai/gpt-oss-20b"))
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
            with self.assertRaisesRegex(LLMError, "No configured free model"):
                router.generate("prompt")
        groq.assert_not_called()
        gemini.assert_not_called()


    def test_saved_model_order_cannot_promote_openrouter_ahead_of_primary_providers(self):
        profile = resolve_ai_profile({
            "ai": {
                "provider": "gemini",
                "allow_model_fallbacks": True,
                "allow_cross_provider_fallback": True,
                "tasks": {
                    "default": {
                        "model_order": [
                            "openrouter:google/gemma-4-31b-it:free",
                            "groq:qwen/qwen3.8-27b",
                            "gemini:gemini-3.8-flash",
                        ]
                    }
                },
            },
            "gemini": {"api_key": "gemini-key"},
            "groq": {"api_key": "groq-key"},
            "openrouter": {
                "api_key": "openrouter-key",
                "enabled": True,
                "allow_private_data": True,
            },
        }, task="default")

        provider_sequence = []
        for provider, _model_id in profile["model_order"]:
            if not provider_sequence or provider_sequence[-1] != provider:
                provider_sequence.append(provider)
        self.assertEqual(provider_sequence, ["gemini", "groq", "openrouter"])
        self.assertEqual(profile["model_order"][0], ("gemini", "gemini-3.8-flash"))


    def test_stale_disabled_openrouter_preferences_do_not_break_comments_routing(self):
        profile = resolve_ai_profile({
            "ai": {
                "provider": "gemini",
                "allow_model_fallbacks": True,
                "allow_cross_provider_fallback": True,
            },
            "gemini": {"api_key": "gemini-key"},
            "groq": {"api_key": "groq-key"},
            "openrouter": {
                "api_key": "openrouter-key",
                "enabled": False,
                "allow_private_data": False,
                "model": "baidu/ernie-5.5-flash-preview:free",
                "fallback_models": ["nvidia/nemotron-3.5-lightning:free"],
            },
        }, task="comments")

        self.assertFalse(profile["openrouter_available"])
        self.assertEqual(
            profile["model_order"],
            [
                ("groq", "openai/gpt-oss-120b"),
                ("gemini", "gemini-3.1-flash-lite"),
                ("gemini", "gemini-2.5-flash"),
                ("groq", "openai/gpt-oss-20b"),
            ],
        )
        self.assertEqual(profile["openrouter_model"], "")
        self.assertEqual(profile["openrouter_fallbacks"], [])

    def test_active_openrouter_uses_only_registry_models_when_saved_preferences_are_stale(self):
        profile = resolve_ai_profile({
            "ai": {
                "provider": "gemini",
                "allow_model_fallbacks": True,
                "allow_cross_provider_fallback": True,
            },
            "gemini": {"api_key": "gemini-key"},
            "groq": {"api_key": "groq-key"},
            "openrouter": {
                "api_key": "openrouter-key",
                "enabled": True,
                "allow_private_data": True,
                "model": "baidu/ernie-5.5-flash-preview:free",
                "fallback_models": ["nvidia/nemotron-3.5-lightning:free"],
            },
        }, task="comments")

        self.assertTrue(profile["openrouter_available"])
        self.assertEqual(
            profile["model_order"][-1],
            ("openrouter", "google/gemma-4-26b-a4b-it:free"),
        )
        self.assertEqual(profile["openrouter_model"], "google/gemma-4-26b-a4b-it:free")
        self.assertEqual(profile["openrouter_fallbacks"], [])

if __name__ == "__main__":
    unittest.main()
