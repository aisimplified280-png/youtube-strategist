import unittest

from core.http import RETRYABLE_STATUS_CODES, SAFE_RETRY_METHODS, create_pooled_session


class PooledHttpSessionTests(unittest.TestCase):
    def test_default_session_has_bounded_retries_for_safe_read_methods_only(self):
        session = create_pooled_session()
        try:
            adapter = session.get_adapter("https://api.example.com")
            retry = adapter.max_retries
            self.assertEqual(retry.total, 2)
            self.assertEqual(retry.connect, 2)
            self.assertEqual(retry.read, 1)
            self.assertEqual(retry.status, 2)
            self.assertEqual(retry.allowed_methods, SAFE_RETRY_METHODS)
            self.assertIn("GET", retry.allowed_methods)
            self.assertNotIn("POST", retry.allowed_methods)
            self.assertNotIn("PATCH", retry.allowed_methods)
            self.assertNotIn("DELETE", retry.allowed_methods)
            self.assertEqual(retry.status_forcelist, set(RETRYABLE_STATUS_CODES))
            self.assertFalse(retry.respect_retry_after_header)
        finally:
            session.close()

    def test_retry_and_pool_configuration_is_bounded(self):
        session = create_pooled_session(
            pool_connections=100,
            pool_maxsize=100,
            retries=20,
            backoff_factor=10,
        )
        try:
            adapter = session.get_adapter("https://api.example.com")
            self.assertEqual(adapter._pool_connections, 16)
            self.assertEqual(adapter._pool_maxsize, 32)
            self.assertEqual(adapter.max_retries.total, 3)
            self.assertLessEqual(adapter.max_retries.backoff_factor, 1.0)
        finally:
            session.close()


if __name__ == "__main__":
    unittest.main()
