import hashlib
import unittest
from unittest.mock import Mock, patch

import requests

from core.ai_usage import AIUsageBudget, AIUsageBudgetError


class AIUsageBudgetTests(unittest.TestCase):
    def make_budget(self):
        return AIUsageBudget({
            "SUPABASE_URL": "https://project.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "service-role-secret",
            "AI_DAILY_BUDGET_GEMINI_REQUESTS": "10",
            "AI_DAILY_BUDGET_GEMINI_TOKENS": "10000",
            "AI_DAILY_BUDGET_GROQ_REQUESTS": "5",
            "AI_DAILY_BUDGET_GROQ_TOKENS": "5000",
        })

    def test_disabled_budget_does_not_block_local_unit_calls(self):
        budget = AIUsageBudget({})
        self.assertFalse(budget.enabled)
        self.assertIsNone(budget.reserve("gemini", "test-key", "prompt", 100))
        budget.settle(None, 50)

    def test_explicitly_enabled_budget_without_supabase_credentials_fails_closed(self):
        budget = AIUsageBudget({
            "AI_USAGE_BUDGET_ENABLED": "true",
            "AI_USAGE_BUDGET_FAIL_CLOSED": "true",
        })
        self.assertTrue(budget.enabled)
        with self.assertRaisesRegex(AIUsageBudgetError, "budget service is unavailable"):
            budget.reserve("gemini", "api-key", "prompt", 100)

    @patch("core.ai_usage.requests.post")
    def test_reservation_uses_hashed_credentials_and_settles_unknown_usage_conservatively(self, post):
        reserve_response = Mock()
        reserve_response.json.return_value = {
            "allowed": True,
            "request_count": 1,
            "reserved_tokens": 400,
            "actual_tokens": 0,
        }
        reserve_response.raise_for_status.return_value = None
        settle_response = Mock()
        settle_response.raise_for_status.return_value = None
        post.side_effect = [reserve_response, settle_response]

        budget = self.make_budget()
        api_key = "raw-provider-api-key"
        reservation = budget.reserve("gemini", api_key, "x" * 300, 300)

        self.assertIsNotNone(reservation)
        request_payload = post.call_args_list[0].kwargs["json"]
        expected_fingerprint = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        self.assertEqual(request_payload["p_credential_fingerprint"], expected_fingerprint)
        self.assertNotIn(api_key, str(request_payload))
        self.assertGreaterEqual(request_payload["p_reserved_tokens"], 400)

        budget.settle(reservation, None)
        settlement = post.call_args_list[1].kwargs["json"]
        self.assertEqual(settlement["p_reserved_tokens"], reservation["reserved_tokens"])
        # A timeout can have consumed billable input/thinking tokens even without a usage receipt.
        self.assertEqual(settlement["p_actual_tokens"], reservation["reserved_tokens"])

    @patch("core.ai_usage.requests.post", side_effect=requests.ConnectionError("Supabase unavailable"))
    def test_budget_service_failure_is_fail_closed(self, post):
        budget = self.make_budget()
        with self.assertRaises(AIUsageBudgetError):
            budget.reserve("gemini", "api-key", "prompt", 100)
        post.assert_called_once()

    @patch("core.ai_usage.requests.post")
    def test_budget_denial_prevents_provider_call_reservation(self, post):
        response = Mock()
        response.json.return_value = {
            "allowed": False,
            "reason": "daily_token_budget_exhausted",
            "request_count": 10,
            "reserved_tokens": 9000,
            "actual_tokens": 1000,
        }
        response.raise_for_status.return_value = None
        post.return_value = response
        budget = self.make_budget()

        with self.assertRaisesRegex(AIUsageBudgetError, "daily_token_budget_exhausted"):
            budget.reserve("gemini", "api-key", "prompt", 1000)


if __name__ == "__main__":
    unittest.main()
