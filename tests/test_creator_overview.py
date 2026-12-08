import unittest
from unittest.mock import Mock

from ui.creator_overview import bounded_count, fetch_overview_snapshot


class CreatorOverviewTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.get_strategy_settings.return_value = {"automation_mode": "shadow"}
        self.store.list_strategy_runs.return_value = [{"status": "completed", "cadence": "daily"}]
        self.store.list_strategy_actions.return_value = [{"id": "action-1"}]
        self.store.list_metadata_editor_audits.return_value = [{"id": "audit-1"}]
        self.store.list_comment_reply_drafts.return_value = [{"id": "reply-1"}]
        self.store.owner_key = "verified-owner"

    def test_fetches_only_compact_owner_scoped_review_data(self):
        result = fetch_overview_snapshot(self.store)
        self.assertEqual(result["settings"]["automation_mode"], "shadow")
        self.assertEqual(result["latest_run"]["status"], "completed")
        self.assertEqual(len(result["strategy_actions"]), 1)
        self.assertEqual(len(result["metadata_audits"]), 1)
        self.assertEqual(len(result["comment_drafts"]), 1)
        self.store.list_metadata_editor_audits.assert_called_once_with(
            status="pending_review", limit=6, include_metadata=False
        )
        self.store.list_comment_reply_drafts.assert_called_once()
        comment_query = self.store.list_comment_reply_drafts.call_args.kwargs
        self.assertEqual(comment_query["status"], "pending_review")
        self.assertEqual(comment_query["limit"], 6)
        self.assertNotIn("created_after", comment_query)

    def test_partial_store_failure_does_not_hide_other_queues(self):
        self.store.list_strategy_actions.side_effect = RuntimeError("temporarily unavailable")
        result = fetch_overview_snapshot(self.store)
        self.assertEqual(result["strategy_actions"], [])
        self.assertEqual(len(result["metadata_audits"]), 1)
        self.assertEqual(len(result["comment_drafts"]), 1)
        self.assertTrue(any("Strategy Actions" in item for item in result["warnings"]))

    def test_empty_run_list_is_reported_without_index_error(self):
        self.store.list_strategy_runs.return_value = []
        result = fetch_overview_snapshot(self.store)
        self.assertIsNone(result["latest_run"])

    def test_bounded_counts_are_honest_about_pagination(self):
        self.assertEqual(bounded_count([]), "0")
        self.assertEqual(bounded_count([{"id": "1"}]), "1")
        self.assertEqual(bounded_count([{"id": str(i)} for i in range(5)]), "5")
        self.assertEqual(bounded_count([{"id": str(i)} for i in range(6)]), "5+")


if __name__ == "__main__":
    unittest.main()
