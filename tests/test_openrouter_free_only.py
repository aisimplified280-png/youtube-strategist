import unittest
from unittest.mock import Mock, patch

from core.llm import (
    LLMError,
    LLMRouter,
    call_openrouter_api,
    resolve_ai_profile,
)


FREE_MODEL = "google/gemma-4-31b-it:free"


class OpenRouterFreeOnlyTests(unittest.TestCase):
    def test_openrouter_is_disabled_by_default(self):
        profile = resolve_ai_profile({
            "gemini": {"api_key": "gemini-key"},
            "openrouter": {"api_key": "openrouter-key"},
        }, task="metadata_editor")

        self.assertFalse(profile["openrouter_available"])
        self.assertFalse(profile["allow_cross_provider_fallback"])

    def test_openrouter_primary_requires_explicit_privacy_approval(self):
        with self.assertRaisesRegex(ValueError, "explicitly approve private-data use"):
            resolve_ai_profile({
                "ai": {"provider": "openrouter"},
                "openrouter": {
                    "api_key": "openrouter-key",
                    "enabled": True,
                    "allow_private_data": False,
                    "model": FREE_MODEL,
                },
            })

    def test_paid_or_unlisted_preferences_are_ignored_during_profile_resolution(self):
        profile = resolve_ai_profile({
            "ai": {
                "provider": "gemini",
                "allow_model_fallbacks": True,
                "allow_cross_provider_fallback": True,
            },
            "gemini": {"api_key": "gemini-key"},
            "openrouter": {
                "api_key": "openrouter-key",
                "enabled": True,
                "allow_private_data": True,
                "model": "openai/gpt-4.1",
            },
        }, task="metadata_editor")

        self.assertTrue(profile["openrouter_available"])
        self.assertEqual(profile["openrouter_model"], FREE_MODEL)
        self.assertIn(("openrouter", FREE_MODEL), profile["model_order"])

    @patch("core.llm.requests.post")
    def test_adapter_sends_only_the_exact_free_model_and_json_mode(self, post):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "choices": [{"message": {"content": "{\"ok\": true}"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        }
        post.return_value = response

        result = call_openrouter_api(
            "openrouter-key", FREE_MODEL, "Return JSON.", max_completion_tokens=700, json_mode=True
        )

        self.assertEqual(str(result), '{"ok": true}')
        self.assertEqual(result.usage["total_tokens"], 14)
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["json"]["model"], FREE_MODEL)
        self.assertEqual(kwargs["json"]["max_tokens"], 700)
        self.assertEqual(kwargs["json"]["response_format"], {"type": "json_object"})
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer openrouter-key")
        self.assertNotEqual(kwargs["json"]["model"], "openrouter/free")

    @patch("core.llm.requests.post")
    def test_adapter_rejects_non_allowlisted_model_before_network_call(self, post):
        with self.assertRaisesRegex(LLMError, "only exact allowlisted"):
            call_openrouter_api("openrouter-key", "provider/model:free", "prompt")
        post.assert_not_called()

    @patch("core.llm.AIUsageBudget")
    def test_openrouter_requires_the_shared_usage_ledger(self, budget_class):
        budget_class.return_value.enabled = False
        with self.assertRaisesRegex(ValueError, "requires the shared Supabase AI usage ledger"):
            LLMRouter({
                "gemini": {"api_key": "gemini-key"},
                "openrouter": {
                    "api_key": "openrouter-key",
                    "enabled": True,
                    "allow_private_data": True,
                    "model": FREE_MODEL,
                },
            }, task="metadata_editor")

    @patch("core.llm.AIUsageBudget")
    def test_openrouter_is_last_resort_after_gemini_and_groq_fail(self, budget_class):
        from core.llm import LLMError

        budget = budget_class.return_value
        budget.enabled = True
        budget.reserve.return_value = {"provider": "test", "reserved_tokens": 100}
        router = LLMRouter({
            "ai": {
                "provider": "gemini",
                "allow_model_fallbacks": False,
                "allow_cross_provider_fallback": True,
                "tasks": {
                    "metadata_editor": {
                        "model_order": [
                            f"openrouter:{FREE_MODEL}",
                            "gemini:gemini-3.8-flash",
                        ],
                    },
                },
            },
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
            "openrouter": {
                "api_key": "openrouter-key",
                "enabled": True,
                "allow_private_data": True,
                "model": FREE_MODEL,
            },
        }, task="metadata_editor")

        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("Gemini temporary outage", provider="gemini", status_code=503, recoverable=True),
        ) as gemini, patch(
            "core.llm.call_groq_api",
            side_effect=LLMError("Groq temporary outage", provider="groq", status_code=503, recoverable=True),
        ) as groq, patch(
            "core.llm.call_openrouter_api", return_value="OpenRouter response"
        ) as openrouter:
            result = router.generate("synthetic benchmark prompt")

        self.assertEqual(result, ("OpenRouter response", "OpenRouter", FREE_MODEL))
        gemini.assert_called_once()
        groq.assert_called_once()
        openrouter.assert_called_once()
        self.assertEqual(openrouter.call_args.args[:3], ("openrouter-key", FREE_MODEL, "synthetic benchmark prompt"))
        self.assertEqual(budget.reserve.call_count, 3)
        self.assertEqual(budget.settle.call_count, 3)

    @patch("core.llm.AIUsageBudget")
    def test_openrouter_is_never_called_without_private_data_approval(self, budget_class):
        budget_class.return_value.reserve.return_value = {"provider": "gemini", "reserved_tokens": 10}
        router = LLMRouter({
            "ai": {
                "provider": "gemini",
                "allow_model_fallbacks": False,
                "allow_cross_provider_fallback": True,
            },
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
            "openrouter": {
                "api_key": "openrouter-key",
                "enabled": True,
                "allow_private_data": False,
                "model": FREE_MODEL,
            },
        }, task="metadata_editor")

        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("Gemini unavailable", provider="gemini", status_code=503, recoverable=True),
        ), patch("core.llm.call_openrouter_api") as openrouter:
            with self.assertRaises(LLMError):
                router.generate("synthetic benchmark prompt")

        openrouter.assert_not_called()


if __name__ == "__main__":
    unittest.main()
