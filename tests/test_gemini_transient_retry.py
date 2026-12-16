import unittest
from unittest.mock import Mock, patch

from core.llm import LLMError, call_gemini_api


class GeminiTransientRetryTests(unittest.TestCase):
    def _response(self, status_code, payload=None, text=""):
        response = Mock()
        response.status_code = status_code
        response.text = text
        response.json.return_value = payload or {}
        return response

    def test_retries_one_transient_503_then_accepts_success(self):
        success = self._response(
            200,
            {
                "candidates": [{
                    "content": {"parts": [{"text": '{"ok":true}'}]},
                    "finishReason": "STOP",
                }],
                "usageMetadata": {"totalTokenCount": 12},
            },
        )
        with patch("core.llm.requests.post", side_effect=[self._response(503, text="busy"), success]) as post, patch(
            "core.llm.time.sleep"
        ) as sleep:
            result = call_gemini_api("test-key", "gemini-3.8-flash", "test prompt")

        self.assertEqual(str(result), '{"ok":true}')
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_does_not_retry_quota_or_auth_failures(self):
        response = self._response(429, text="quota exhausted")
        with patch("core.llm.requests.post", return_value=response) as post, patch(
            "core.llm.time.sleep"
        ) as sleep:
            with self.assertRaises(LLMError):
                call_gemini_api("test-key", "gemini-3.8-flash", "test prompt")

        post.assert_called_once()
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
