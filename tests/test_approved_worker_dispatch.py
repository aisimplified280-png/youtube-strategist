"""Tests for continuation dispatch of durable, explicitly approved Discord work."""

import unittest
from unittest.mock import patch

from worker import _dispatch_approved_work_continuation


class FakeStore:
    def __init__(self, pending_tables=None, dispatch_result=None, dispatch_error=None):
        self.pending_tables = set(pending_tables or ())
        self.dispatch_result = dispatch_result or {"status": "dispatch_submitted"}
        self.dispatch_error = dispatch_error
        self.calls = []

    def _request(self, method, resource, params=None, payload=None, prefer=None):
        self.calls.append((method, resource, params, payload))
        if method == "GET":
            return [{"id": "approved-row"}] if resource in self.pending_tables else []
        if resource == "rpc/request_approved_worker_dispatch":
            if self.dispatch_error:
                raise self.dispatch_error
            return self.dispatch_result
        raise AssertionError(f"Unexpected request: {method} {resource}")


class ApprovedWorkerContinuationTests(unittest.TestCase):
    def test_dispatches_once_when_discord_approved_metadata_remains(self):
        store = FakeStore(pending_tables={"metadata_editor_audits"})

        result = _dispatch_approved_work_continuation(store)

        self.assertEqual(result["status"], "dispatch_submitted")
        rpc_calls = [call for call in store.calls if call[1] == "rpc/request_approved_worker_dispatch"]
        self.assertEqual(len(rpc_calls), 1)
        self.assertEqual(rpc_calls[0][0], "POST")
        self.assertEqual(rpc_calls[0][3], {"p_trigger_source": "worker_continuation"})

    def test_dispatches_when_only_strategy_approvals_remain(self):
        store = FakeStore(pending_tables={"channel_strategy_actions"})

        result = _dispatch_approved_work_continuation(store)

        self.assertEqual(result["status"], "dispatch_submitted")
        self.assertTrue(any(call[1] == "rpc/request_approved_worker_dispatch" for call in store.calls))

    def test_does_not_dispatch_when_both_approved_queues_are_empty(self):
        store = FakeStore()

        result = _dispatch_approved_work_continuation(store)

        self.assertIsNone(result)
        self.assertFalse(any(call[1] == "rpc/request_approved_worker_dispatch" for call in store.calls))

    def test_dispatch_failure_is_best_effort_and_does_not_raise(self):
        store = FakeStore(
            pending_tables={"metadata_editor_audits"},
            dispatch_error=RuntimeError("GitHub dispatch unavailable"),
        )
        with patch("worker.log.exception") as log_exception:
            result = _dispatch_approved_work_continuation(store)
        self.assertIsNone(result)
        log_exception.assert_called_once()


if __name__ == "__main__":
    unittest.main()
