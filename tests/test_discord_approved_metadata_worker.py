from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import worker


class DiscordApprovedMetadataWorkerTests(unittest.TestCase):
    def test_only_approved_rows_are_claimed_and_published(self):
        store = MagicMock()
        store._request.side_effect = [
            [{
                "id": "audit-1",
                "owner_key": "owner-hash",
                "video_id": "abcdefghijk",
                "video_title": "Test video",
                "before_metadata": {"snippet": {"title": "Before", "categoryId": "27"}},
                "proposed_metadata": {"snippet": {"title": "After", "categoryId": "27"}},
                "approval_digest": "digest",
            }]
        ]
        store.claim_metadata_editor_audit.return_value = {"id": "audit-1"}
        store.update_metadata_editor_audit.return_value = {"id": "audit-1"}
        youtube = MagicMock()
        publish_result = {"result": "success", "resource": {"snippet": {"title": "After"}}}

        with patch.object(worker, "_get_owner_credentials", return_value=object()), \
             patch.object(worker, "build", return_value=youtube), \
             patch.object(worker, "apply_approved_resource_proposal", return_value=publish_result) as apply:
            count = worker.process_approved_metadata_editor_audits(store, object(), limit=5)

        self.assertEqual(count, 1)
        self.assertEqual(store._request.call_args.kwargs["params"]["result->>source"], "eq.discord")
        store.claim_metadata_editor_audit.assert_called_once_with("audit-1")
        apply.assert_called_once()
        self.assertEqual(store.update_metadata_editor_audit.call_args.args[1]["status"], "approved_published")

    def test_unclaimable_row_is_skipped(self):
        store = MagicMock()
        store._request.return_value = [{
            "id": "audit-2", "owner_key": "owner-hash", "video_id": "abcdefghijk",
            "before_metadata": {}, "proposed_metadata": {}, "approval_digest": "digest",
        }]
        store.claim_metadata_editor_audit.return_value = None
        count = worker.process_approved_metadata_editor_audits(store, object(), limit=5)
        self.assertEqual(count, 0)
        store.update_metadata_editor_audit.assert_not_called()


    def test_read_only_reconciliation_marks_only_fully_verified_prior_update_published(self):
        store = MagicMock()
        store._request.return_value = [{
            "id": "audit-verify",
            "owner_key": "owner-hash",
            "video_id": "abcdefghijk",
            "video_title": "Test video",
            "before_metadata": {"snippet": {"title": "Before"}},
            "proposed_metadata": {"snippet": {"title": "After"}},
            "approval_digest": "digest",
            "result": {"source": "discord", "action": "approve", "worker": "background-worker"},
        }]
        live = {"snippet": {"title": "After"}}
        youtube = MagicMock()
        with patch.object(worker, "_get_owner_credentials", return_value=object()), \
             patch.object(worker, "build", return_value=youtube), \
             patch.object(worker, "fetch_video_resource", return_value=live), \
             patch.object(worker, "compare_approved_resource_readback", return_value={
                 "matches": True,
                 "mismatches": {},
                 "mismatched_fields": [],
                 "updated_parts": ["snippet"],
                 "resource": live,
             }), \
             patch.object(worker, "apply_approved_resource_proposal") as apply:
            count = worker.reconcile_discord_metadata_verification_unavailable(
                store, object(), limit=10
            )

        self.assertEqual(count, 1)
        patch_calls = [
            call for call in store._request.call_args_list
            if call.args[0] == "PATCH"
        ]
        self.assertEqual(len(patch_calls), 1)
        payload = patch_calls[0].kwargs["payload"]
        params = patch_calls[0].kwargs["params"]
        self.assertEqual(params["status"], "eq.verification_unavailable")
        self.assertEqual(payload["status"], "approved_published")
        self.assertTrue(payload["result"]["verified"])
        self.assertTrue(payload["result"]["verification_reconciled"])
        self.assertEqual(payload["after_metadata"], live)
        apply.assert_not_called()
        youtube.videos.assert_not_called()

    def test_read_only_reconciliation_keeps_mismatching_live_resource_unpublished(self):
        store = MagicMock()
        store._request.return_value = [{
            "id": "audit-mismatch",
            "owner_key": "owner-hash",
            "video_id": "abcdefghijk",
            "video_title": "Test video",
            "before_metadata": {"snippet": {"title": "Before"}},
            "proposed_metadata": {"snippet": {"title": "After"}},
            "approval_digest": "digest",
            "result": {"source": "discord", "action": "approve"},
        }]
        live = {"snippet": {"title": "Before"}}
        youtube = MagicMock()
        with patch.object(worker, "_get_owner_credentials", return_value=object()), \
             patch.object(worker, "build", return_value=youtube), \
             patch.object(worker, "fetch_video_resource", return_value=live), \
             patch.object(worker, "compare_approved_resource_readback", return_value={
                 "matches": False,
                 "mismatches": {"snippet": ["title"]},
                 "mismatched_fields": ["snippet.title"],
                 "updated_parts": ["snippet"],
                 "resource": live,
             }), \
             patch.object(worker, "apply_approved_resource_proposal") as apply:
            count = worker.reconcile_discord_metadata_verification_unavailable(
                store, object(), limit=10
            )

        self.assertEqual(count, 0)
        patch_calls = [
            call for call in store._request.call_args_list
            if call.args[0] == "PATCH"
        ]
        self.assertEqual(len(patch_calls), 1)
        payload = patch_calls[0].kwargs["payload"]
        self.assertEqual(payload["status"], "verification_unavailable")
        self.assertFalse(payload["result"]["verified"])
        self.assertEqual(payload["result"]["verification_mismatches"], ["snippet.title"])
        self.assertIn("snippet.title", payload["error"])
        apply.assert_not_called()
        youtube.videos.assert_not_called()

    def test_read_only_reconciliation_marks_only_fully_verified_prior_update_published(self):
        store = MagicMock()
        store._request.return_value = [{
            "id": "audit-verify",
            "owner_key": "owner-hash",
            "video_id": "abcdefghijk",
            "video_title": "Test video",
            "before_metadata": {"snippet": {"title": "Before"}},
            "proposed_metadata": {"snippet": {"title": "After"}},
            "approval_digest": "digest",
            "result": {"source": "discord", "action": "approve", "worker": "background-worker"},
        }]
        live = {"snippet": {"title": "After"}}
        youtube = MagicMock()
        with patch.object(worker, "_get_owner_credentials", return_value=object()), \
             patch.object(worker, "build", return_value=youtube), \
             patch.object(worker, "fetch_video_resource", return_value=live), \
             patch.object(worker, "compare_approved_resource_readback", return_value={
                 "matches": True,
                 "mismatches": {},
                 "mismatched_fields": [],
                 "updated_parts": ["snippet"],
                 "resource": live,
             }), \
             patch.object(worker, "apply_approved_resource_proposal") as apply:
            count = worker.reconcile_discord_metadata_verification_unavailable(
                store, object(), limit=10
            )

        self.assertEqual(count, 1)
        patch_calls = [
            call for call in store._request.call_args_list
            if call.args[0] == "PATCH"
        ]
        self.assertEqual(len(patch_calls), 1)
        payload = patch_calls[0].kwargs["payload"]
        params = patch_calls[0].kwargs["params"]
        self.assertEqual(params["status"], "eq.verification_unavailable")
        self.assertEqual(payload["status"], "approved_published")
        self.assertTrue(payload["result"]["verified"])
        self.assertTrue(payload["result"]["verification_reconciled"])
        self.assertEqual(payload["after_metadata"], live)
        apply.assert_not_called()
        youtube.videos.assert_not_called()

    def test_read_only_reconciliation_keeps_mismatching_live_resource_unpublished(self):
        store = MagicMock()
        store._request.return_value = [{
            "id": "audit-mismatch",
            "owner_key": "owner-hash",
            "video_id": "abcdefghijk",
            "video_title": "Test video",
            "before_metadata": {"snippet": {"title": "Before"}},
            "proposed_metadata": {"snippet": {"title": "After"}},
            "approval_digest": "digest",
            "result": {"source": "discord", "action": "approve"},
        }]
        live = {"snippet": {"title": "Before"}}
        youtube = MagicMock()
        with patch.object(worker, "_get_owner_credentials", return_value=object()), \
             patch.object(worker, "build", return_value=youtube), \
             patch.object(worker, "fetch_video_resource", return_value=live), \
             patch.object(worker, "compare_approved_resource_readback", return_value={
                 "matches": False,
                 "mismatches": {"snippet": ["title"]},
                 "mismatched_fields": ["snippet.title"],
                 "updated_parts": ["snippet"],
                 "resource": live,
             }), \
             patch.object(worker, "apply_approved_resource_proposal") as apply:
            count = worker.reconcile_discord_metadata_verification_unavailable(
                store, object(), limit=10
            )

        self.assertEqual(count, 0)
        patch_calls = [
            call for call in store._request.call_args_list
            if call.args[0] == "PATCH"
        ]
        self.assertEqual(len(patch_calls), 1)
        payload = patch_calls[0].kwargs["payload"]
        self.assertEqual(payload["status"], "verification_unavailable")
        self.assertFalse(payload["result"]["verified"])
        self.assertEqual(payload["result"]["verification_mismatches"], ["snippet.title"])
        self.assertIn("snippet.title", payload["error"])
        apply.assert_not_called()
        youtube.videos.assert_not_called()

if __name__ == "__main__":
    unittest.main()
