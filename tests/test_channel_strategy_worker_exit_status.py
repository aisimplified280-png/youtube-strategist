import json
import os
import sys
import unittest
from unittest.mock import patch

import channel_strategy_worker


class ChannelStrategyWorkerExitStatusTests(unittest.TestCase):
    def _run_main(self, result):
        with (
            patch.dict(os.environ, {
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_SERVICE_ROLE_KEY": "service-role-test-key",
                "YOUTUBE_STRATEGIST_STATE_SECRET": "test-state-secret",
            }),
            patch.object(channel_strategy_worker.SupabasePersistentStore, "worker_client", return_value=object()),
            patch.object(channel_strategy_worker, "_cipher", return_value=object()),
            patch.object(channel_strategy_worker, "run_strategy_agent", return_value=result),
            patch.object(sys, "argv", ["channel_strategy_worker.py"]),
        ):
            return channel_strategy_worker.main()

    def test_partial_run_fails_workflow(self):
        self.assertEqual(self._run_main({"status": "partial", "run_id": "run-1"}), 1)

    def test_failed_run_fails_workflow(self):
        self.assertEqual(self._run_main({"status": "failed", "run_id": "run-2"}), 1)

    def test_completed_run_succeeds(self):
        self.assertEqual(self._run_main({"status": "completed", "run_id": "run-3"}), 0)

    def test_deduplicated_run_is_a_successful_noop(self):
        self.assertEqual(self._run_main({"status": "already_completed"}), 0)


if __name__ == "__main__":
    unittest.main()
