import unittest
from unittest.mock import patch

from core.llm import LLMError, LLMRouter, resolve_ai_profile


class LLMRouterProviderOrderTests(unittest.TestCase):
    def test_gemini_is_primary_even_when_groq_credentials_exist(self):
        router = LLMRouter({
            "groq": {"api_key": "groq-key", "model": "groq-primary", "fallback_models": ["groq-fallback"]},
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary", "fallback_models": ["gemini-fallback"]},
        })
        with patch("core.llm.call_gemini_api", return_value="Gemini response") as gemini, patch(
            "core.llm.call_groq_api"
        ) as groq:
            result = router.generate("prompt")

        self.assertEqual(result, ("Gemini response", "Gemini", "gemini-primary"))
        gemini.assert_called_once_with("gemini-key", "gemini-primary", "prompt")
        groq.assert_not_called()

    def test_no_silent_cross_provider_fallback_after_gemini_failure(self):
        router = LLMRouter({
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("quota exhausted", provider="gemini", recoverable=True),
        ) as gemini, patch("core.llm.call_groq_api") as groq:
            with self.assertRaisesRegex(LLMError, "cross_provider_fallback=False"):
                router.generate("prompt")
        gemini.assert_called_once_with("gemini-key", "gemini-primary", "prompt")
        groq.assert_not_called()

    def test_cross_provider_fallback_requires_explicit_opt_in(self):
        router = LLMRouter({
            "ai": {"provider": "gemini", "allow_cross_provider_fallback": True},
            "groq": {"api_key": "groq-key", "model": "groq-primary"},
            "gemini": {"api_key": "gemini-key", "model": "gemini-primary"},
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("quota exhausted", provider="gemini", recoverable=True),
        ), patch("core.llm.call_groq_api", return_value="Groq fallback") as groq:
            result = router.generate("prompt")
        self.assertEqual(result, ("Groq fallback", "Groq", "groq-primary"))
        groq.assert_called_once_with("groq-key", "groq-primary", "prompt")

    def test_model_fallbacks_are_disabled_even_if_a_list_is_present(self):
        router = LLMRouter({
            "gemini": {
                "api_key": "gemini-key",
                "model": "gemini-primary",
                "fallback_models": ["gemini-fallback"],
            }
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=LLMError("quota exhausted", provider="gemini", recoverable=True),
        ) as gemini:
            with self.assertRaises(LLMError):
                router.generate("prompt")
        gemini.assert_called_once_with("gemini-key", "gemini-primary", "prompt")

    def test_model_fallbacks_require_explicit_opt_in(self):
        router = LLMRouter({
            "ai": {"allow_model_fallbacks": True},
            "gemini": {
                "api_key": "gemini-key",
                "model": "gemini-primary",
                "fallback_models": ["gemini-fallback"],
            }
        })
        with patch(
            "core.llm.call_gemini_api",
            side_effect=[
                LLMError("model unavailable", provider="gemini", recoverable=True),
                "Fallback response",
            ],
        ) as gemini:
            result = router.generate("prompt")
        self.assertEqual(result, ("Fallback response", "Gemini", "gemini-fallback"))
        self.assertEqual(gemini.call_count, 2)

    def test_groq_is_used_only_when_explicitly_selected(self):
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

    def test_batch_task_uses_its_own_gemini_model_without_implicit_fallbacks(self):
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
        self.assertEqual(profile["gemini_fallbacks"], [])
        self.assertFalse(profile["allow_cross_provider_fallback"])
        self.assertFalse(profile["allow_model_fallbacks"])

    def test_all_missing_selected_provider_keys_fail_closed(self):
        router = LLMRouter({
            "groq": {"api_key": "groq-key"},
            "gemini": {},
        })
        with patch("core.llm.call_groq_api") as groq, patch("core.llm.call_gemini_api") as gemini:
            with self.assertRaisesRegex(LLMError, "No API key configured"):
                router.generate("prompt")
        groq.assert_not_called()
        gemini.assert_not_called()


if __name__ == "__main__":
    unittest.main()
