import unittest
from unittest.mock import Mock, patch

from core.ai_benchmark_campaign import CORE_TASKS
from core.llm import LLMCompletion, LLMError, call_openrouter_api
from core.openrouter_diagnostics import (
    ACCESS_CHECK_PROMPT,
    _classify_error,
    run_openrouter_model_access_sweep,
)


class FakeBudget:
    def __init__(self, config=None):
        self.reservations = []
        self.settlements = []

    def reserve(self, provider, api_key, prompt, max_output_tokens):
        reservation = {"provider": provider, "key": api_key, "prompt": prompt}
        self.reservations.append(reservation)
        return reservation

    def settle(self, reservation, actual_tokens):
        self.settlements.append((reservation, actual_tokens))


class OpenRouterDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "openrouter": {"api_key": "synthetic-openrouter-key"},
            "SUPABASE_URL": "",
            "SUPABASE_SERVICE_ROLE_KEY": "",
        }
        self.records = {
            "baidu/ernie-5.5-flash-preview:free": {
                "id": "baidu/ernie-5.5-flash-preview:free",
                "name": "ERNIE 5.5 Flash Preview",
                "supports_json": True,
            },
            "google/gemma-4-31b-it:free": {
                "id": "google/gemma-4-31b-it:free",
                "name": "Gemma 4 31B",
                "supports_json": True,
            },
            "nvidia/nemotron-3-ultra-550b-a55b:free": {
                "id": "nvidia/nemotron-3-ultra-550b-a55b:free",
                "name": "Nemotron 3 Ultra",
                "supports_json": False,
            },
        }
        self.catalogue = {
            model_id: {
                "id": model_id,
                "pricing": {"prompt": "0", "completion": "0"},
            }
            for model_id in self.records
        }

    def _run(self, completion_fn):
        with (
            patch("core.openrouter_diagnostics.get_free_model_ids", return_value=set(self.records)),
            patch("core.openrouter_diagnostics.get_model_record", side_effect=lambda provider, model: self.records[model]),
            patch("core.openrouter_diagnostics.persist_openrouter_access_checks", return_value=False),
        ):
            return run_openrouter_model_access_sweep(
                self.config,
                catalogue_loader=lambda: self.catalogue,
                completion_fn=completion_fn,
                budget_factory=FakeBudget,
                sleep_fn=lambda _: None,
            )

    def test_all_registered_models_share_one_identical_synthetic_probe(self):
        calls = []

        def complete(api_key, model, prompt, **kwargs):
            calls.append((api_key, model, prompt, kwargs))
            return LLMCompletion("OPENROUTER_ACCESS_OK", {"total_tokens": 7})

        result = self._run(complete)

        self.assertEqual(len(calls), 3)
        self.assertEqual({call[2] for call in calls}, {ACCESS_CHECK_PROMPT})
        self.assertEqual({call[0] for call in calls}, {"synthetic-openrouter-key"})
        self.assertEqual({call[3]["max_completion_tokens"] for call in calls}, {64})
        self.assertEqual(result["working"], 3)
        self.assertEqual(result["catalog_listed"], 3)
        self.assertTrue(all(row["status"] == "working" for row in result["results"]))

    def test_upstream_429_is_distinguished_and_other_models_are_still_tested(self):
        calls = []

        def complete(api_key, model, prompt, **kwargs):
            calls.append(model)
            if model.startswith("baidu/"):
                raise LLMError(
                    "OpenRouter HTTP 429: upstream capacity unavailable",
                    provider="openrouter",
                    status_code=429,
                    recoverable=True,
                    metadata={
                        "limit_source": "upstream_provider_shared_pool",
                        "provider_name": "Baidu",
                    },
                )
            return LLMCompletion("OPENROUTER_ACCESS_OK", {"total_tokens": 7})

        result = self._run(complete)
        statuses = {row["model_id"]: row["status"] for row in result["results"]}

        self.assertEqual(len(calls), 3)
        self.assertEqual(statuses["baidu/ernie-5.5-flash-preview:free"], "upstream_rate_limited")
        self.assertEqual(statuses["google/gemma-4-31b-it:free"], "working")
        self.assertEqual(statuses["nvidia/nemotron-3-ultra-550b-a55b:free"], "working")

    def test_shared_openrouter_daily_limit_stops_remaining_model_calls(self):
        calls = []

        def complete(api_key, model, prompt, **kwargs):
            calls.append(model)
            raise LLMError(
                "OpenRouter free-model daily cap reached",
                provider="openrouter",
                status_code=429,
                recoverable=True,
                metadata={"limit_source": "openrouter_free_tier_daily"},
            )

        result = self._run(complete)
        statuses = {row["model_id"]: row["status"] for row in result["results"]}

        self.assertEqual(len(calls), 1)
        self.assertEqual(statuses[calls[0]], "account_daily_limited")
        self.assertEqual(
            sum(status == "not_tested_budget_stopped" for status in statuses.values()),
            2,
        )

    def test_model_missing_from_live_catalog_is_not_called(self):
        catalogue = dict(self.catalogue)
        catalogue.pop("baidu/ernie-5.5-flash-preview:free")
        calls = []

        def complete(api_key, model, prompt, **kwargs):
            calls.append(model)
            return LLMCompletion("OPENROUTER_ACCESS_OK", {"total_tokens": 7})

        with (
            patch("core.openrouter_diagnostics.get_free_model_ids", return_value=set(self.records)),
            patch("core.openrouter_diagnostics.get_model_record", side_effect=lambda provider, model: self.records[model]),
            patch("core.openrouter_diagnostics.persist_openrouter_access_checks", return_value=False),
        ):
            result = run_openrouter_model_access_sweep(
                self.config,
                catalogue_loader=lambda: catalogue,
                completion_fn=complete,
                budget_factory=FakeBudget,
            )
        statuses = {row["model_id"]: row["status"] for row in result["results"]}
        self.assertNotIn("baidu/ernie-5.5-flash-preview:free", calls)
        self.assertEqual(statuses["baidu/ernie-5.5-flash-preview:free"], "not_in_live_catalog")

    def test_nonzero_catalog_price_is_never_called(self):
        catalogue = dict(self.catalogue)
        catalogue["google/gemma-4-31b-it:free"] = {
            "id": "google/gemma-4-31b-it:free",
            "pricing": {"prompt": "0.01", "completion": "0.02"},
        }
        calls = []

        def complete(api_key, model, prompt, **kwargs):
            calls.append(model)
            return LLMCompletion("OPENROUTER_ACCESS_OK", {"total_tokens": 7})

        with (
            patch("core.openrouter_diagnostics.get_free_model_ids", return_value=set(self.records)),
            patch("core.openrouter_diagnostics.get_model_record", side_effect=lambda provider, model: self.records[model]),
            patch("core.openrouter_diagnostics.persist_openrouter_access_checks", return_value=False),
        ):
            result = run_openrouter_model_access_sweep(
                self.config,
                catalogue_loader=lambda: catalogue,
                completion_fn=complete,
                budget_factory=FakeBudget,
            )
        statuses = {row["model_id"]: row["status"] for row in result["results"]}
        self.assertNotIn("google/gemma-4-31b-it:free", calls)
        self.assertEqual(statuses["google/gemma-4-31b-it:free"], "not_confirmed_free")

    def test_openrouter_429_preserves_limit_source_and_safe_headers(self):
        response = Mock(
            status_code=429,
            text='{"error":{"message":"temporarily rate-limited upstream"}}',
            headers={"Retry-After": "3", "X-RateLimit-Remaining": "0"},
        )
        response.json.return_value = {
            "error": {
                "message": "temporarily rate-limited upstream",
                "code": 429,
                "metadata": {
                    "raw": "baidu/ernie-5.5-flash-preview:free is temporarily rate-limited upstream. Please retry shortly.",
                    "headers": {
                        "X-RateLimit-Limit": "20",
                        "X-RateLimit-Remaining": "0",
                    },
                },
            }
        }
        with patch("core.llm.requests.post", return_value=response):
            with self.assertRaises(LLMError) as caught:
                call_openrouter_api(
                    "synthetic-openrouter-key",
                    "baidu/ernie-5.5-flash-preview:free",
                    ACCESS_CHECK_PROMPT,
                    max_completion_tokens=64,
                )
        error = caught.exception
        self.assertEqual(error.status_code, 429)
        self.assertEqual(error.metadata["limit_source"], "upstream_provider_shared_pool")
        self.assertIn("rate-limited upstream", error.metadata["raw_provider_error"])
        self.assertIn("rate-limited upstream", str(error))
        self.assertEqual(error.response_headers["retry_after"], "3")
        self.assertIn("limit_source=upstream_provider_shared_pool", str(error))

    def test_error_categories_separate_provider_and_account_limits(self):
        self.assertEqual(
            _classify_error(LLMError(
                "upstream 429", status_code=429,
                metadata={"limit_source": "upstream_provider_shared_pool"},
            )),
            "upstream_rate_limited",
        )
        self.assertEqual(
            _classify_error(LLMError(
                "daily cap", status_code=429,
                metadata={"limit_source": "openrouter_free_tier_daily"},
            )),
            "account_daily_limited",
        )


if __name__ == "__main__":
    unittest.main()
