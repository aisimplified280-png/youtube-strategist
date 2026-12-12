import unittest
from unittest.mock import Mock, patch

from core.persistent_store import PersistentStoreError, SupabasePersistentStore


class PersistentStoreBatchQueryTests(unittest.TestCase):
    def setUp(self):
        self.store = SupabasePersistentStore(
            "https://example.supabase.co",
            "service-role-test-key",
            "verified-owner-subject",
        )

    def _response(self, rows=None):
        response = Mock()
        rows = rows or []
        response.content = b"[]" if not rows else b"[{}]"
        response.json.return_value = rows
        return response

    def test_worker_client_initializes_the_pooled_session_before_rest_requests(self):
        worker_store = SupabasePersistentStore.worker_client(
            "https://example.supabase.co",
            "service-role-test-key",
        )
        self.addCleanup(worker_store.session.close)
        self.assertEqual(worker_store.owner_key, "")
        self.assertEqual(worker_store.timeout, 20)
        self.assertIsNotNone(worker_store.session.get_adapter("https://"))

        with patch.object(
            worker_store.session,
            "request",
            return_value=self._response([{"id": "job-1"}]),
        ) as request:
            rows = worker_store._request(
                "GET", "batch_jobs", params={"limit": "1"}
            )

        self.assertEqual(rows, [{"id": "job-1"}])
        request.assert_called_once()
        self.assertEqual(request.call_args.args[0], "GET")
        self.assertTrue(request.call_args.args[1].endswith("/rest/v1/batch_jobs"))

    def test_store_reuses_its_instance_session_for_multiple_requests(self):
        session = self.store.session
        with patch.object(session, "request", side_effect=[
            self._response([{"id": "job-1"}]),
            self._response([{"id": "job-2"}]),
        ]) as request:
            first = self.store.list_jobs()
            second = self.store.list_jobs()

        self.assertEqual(first[0]["id"], "job-1")
        self.assertEqual(second[0]["id"], "job-2")
        self.assertEqual(request.call_count, 2)
        self.assertIs(self.store.session, session)
        self.assertTrue(session.adapters["https://"]._pool_maxsize >= 1)

    def test_list_jobs_uses_compact_status_projection(self):
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response(),
        ) as request:
            self.store.list_jobs()

        selected = request.call_args.kwargs["params"]["select"]
        self.assertIn("status", selected)
        self.assertIn("processed_count", selected)
        self.assertIn("worker_id", selected)
        self.assertIn("lease_expires_at", selected)
        self.assertIn("conversation_id", selected)
        self.assertNotIn("input_payload", selected)
        self.assertNotIn("instruction_text", selected)
        self.assertEqual(request.call_args.kwargs["params"]["limit"], "3")

        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response(),
        ) as request:
            self.store.list_jobs(limit=3, before="2026-11-18T10:00:00Z")
        self.assertEqual(request.call_args.kwargs["params"]["created_at"], "lt.2026-11-18T10:00:00Z")

    def test_purge_copilot_history_deletes_only_verified_owner_rows(self):
        with patch.object(self.store, "_request", side_effect=[[], [], []]) as request:
            self.assertTrue(self.store.purge_copilot_history())

        self.assertEqual(request.call_count, 3)
        first, second, verify = request.call_args_list
        self.assertEqual(first.args[0:2], ("DELETE", "copilot_messages"))
        self.assertEqual(second.args[0:2], ("DELETE", "copilot_conversations"))
        self.assertEqual(verify.args[0:2], ("GET", "copilot_conversations"))
        for call in (first, second):
            self.assertEqual(call.kwargs["params"]["owner_key"], f"eq.{self.store.owner_key}")
            self.assertEqual(call.kwargs["prefer"], "return=minimal")
        self.assertEqual(verify.kwargs["params"]["owner_key"], f"eq.{self.store.owner_key}")

    def test_purge_copilot_history_fails_if_owner_conversations_remain(self):
        with patch.object(self.store, "_request", side_effect=[[], [], [{"id": "still-there"}]]):
            with self.assertRaisesRegex(PersistentStoreError, "could not be fully cleared"):
                self.store.purge_copilot_history()

    def test_conversation_list_uses_recent_page_and_cursor(self):
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response(),
        ) as request:
            self.store.list_conversations()
        params = request.call_args.kwargs["params"]
        self.assertEqual(params["limit"], "15")
        self.assertEqual(params["order"], "updated_at.desc")
        self.assertEqual(params["last_message_at"], "not.is.null")
        self.assertIn("last_message_at", params["select"])

        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response(),
        ) as request:
            self.store.list_conversations(limit=15, before="2026-11-18T10:00:00Z")
        self.assertEqual(
            request.call_args.kwargs["params"]["updated_at"],
            "lt.2026-11-18T10:00:00Z",
        )

    def test_append_message_uses_trigger_and_performs_one_insert_request(self):
        created = {"id": "message-1", "role": "user", "content": "Hello"}
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response([created]),
        ) as request:
            result = self.store.append_message(
                "conversation-1", "user", "Hello", metadata={"source": "test"}
            )

        self.assertEqual(result, created)
        self.assertEqual(request.call_count, 1)
        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertTrue(args[1].endswith("/rest/v1/copilot_messages"))
        self.assertEqual(kwargs["json"], {
            "conversation_id": "conversation-1",
            "owner_key": self.store.owner_key,
            "role": "user",
            "content": "Hello",
            "metadata": {"source": "test"},
        })
        self.assertEqual(kwargs["headers"]["Prefer"], "return=representation")

    def test_message_loader_fetches_newest_page_then_restores_chronology(self):
        rows = [
            {"id": "new", "created_at": "2026-11-18T10:02:00Z"},
            {"id": "old", "created_at": "2026-11-18T10:01:00Z"},
        ]
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response(rows),
        ) as request:
            messages = self.store.load_messages("conversation-1", limit=50)
        self.assertEqual([row["id"] for row in messages], ["old", "new"])
        params = request.call_args.kwargs["params"]
        self.assertEqual(params["limit"], "50")
        self.assertEqual(params["order"], "created_at.desc")

    def test_pending_counts_use_head_content_range_without_fetching_ids(self):
        def head_response(content_range):
            response = Mock()
            response.headers = {"Content-Range": content_range}
            response.content = b""
            response.raise_for_status.return_value = None
            return response

        with patch.object(
            self.store.session,
            "request",
            side_effect=[head_response("*/1007"), head_response("0-0/3")],
        ) as request:
            strategy_count = self.store.count_pending_strategy_actions()
            audit_count = self.store.count_pending_metadata_editor_audits()

        self.assertEqual(strategy_count, 1007)
        self.assertEqual(audit_count, 3)
        self.assertEqual(request.call_count, 2)
        for call in request.call_args_list:
            method, url = call.args
            self.assertEqual(method, "HEAD")
            self.assertTrue(url.endswith("/rest/v1/channel_strategy_actions") or
                            url.endswith("/rest/v1/metadata_editor_audits"))
            self.assertEqual(call.kwargs["headers"]["Prefer"], "count=exact")
            self.assertEqual(call.kwargs["headers"]["Range-Unit"], "items")
            self.assertEqual(call.kwargs["headers"]["Range"], "0-0")
            self.assertNotIn("select", call.kwargs.get("params", {}))
            self.assertEqual(
                call.kwargs["params"]["owner_key"],
                f"eq.{self.store.owner_key}",
            )
            self.assertEqual(
                call.kwargs["params"]["status"],
                "eq.pending_review",
            )
            
    def test_pending_count_fails_closed_without_exact_content_range(self):
        response = Mock()
        response.headers = {"Content-Range": "0-0/*"}
        response.content = b""
        response.raise_for_status.return_value = None
        with patch.object(self.store.session, "request", return_value=response):
            with self.assertRaisesRegex(PersistentStoreError, "exact count"):
                self.store.count_pending_strategy_actions()

    def test_create_metadata_editor_audit_is_owner_scoped(self):
        created = {"id": "audit-1", "status": "pending_review"}
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response([created]),
        ) as request:
            result = self.store.create_metadata_editor_audit({
                "video_id": "abcdefghijk",
                "video_title": "Example",
                "before_metadata": {"snippet": {"title": "Before"}},
                "proposed_metadata": {"snippet": {"title": "After"}},
                "updated_parts": ["snippet"],
                "approval_digest": "digest",
                "status": "pending_review",
                "ignored_secret": "must-not-be-sent",
            })
        self.assertEqual(result["id"], "audit-1")
        payload = request.call_args.kwargs["json"]
        self.assertEqual(payload["owner_key"], self.store.owner_key)
        self.assertNotIn("ignored_secret", payload)

    def test_metadata_editor_review_projection_can_include_full_before_after_payload(self):
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response(),
        ) as request:
            self.store.list_metadata_editor_audits(status="pending_review", include_metadata=True, limit=25)
        selected = request.call_args.kwargs["params"]["select"]
        self.assertIn("before_metadata", selected)
        self.assertIn("proposed_metadata", selected)
        self.assertEqual(request.call_args.kwargs["params"]["limit"], "25")

    def test_metadata_editor_claim_is_atomic_and_owner_scoped(self):
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response([{"id": "audit-1", "status": "publishing"}]),
        ) as request:
            result = self.store.claim_metadata_editor_audit("audit-1")
        self.assertEqual(result["status"], "publishing")
        params = request.call_args.kwargs["params"]
        self.assertEqual(params["status"], "eq.approved")
        self.assertEqual(params["owner_key"], f"eq.{self.store.owner_key}")
        self.assertEqual(request.call_args.kwargs["json"]["status"], "publishing")

    def test_metadata_editor_audit_reads_and_updates_are_owner_scoped(self):
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response([{"id": "audit-1"}]),
        ) as request:
            self.store.get_metadata_editor_audit("audit-1")
        self.assertEqual(request.call_args.kwargs["params"]["owner_key"], f"eq.{self.store.owner_key}")

        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response([{"id": "audit-1"}]),
        ) as request:
            self.store.update_metadata_editor_audit("audit-1", {
                "status": "approved",
                "approved_by": "owner-subject",
                "ignored_secret": "must-not-be-sent",
            })
        params = request.call_args.kwargs["params"]
        self.assertEqual(params["owner_key"], f"eq.{self.store.owner_key}")
        payload = request.call_args.kwargs["json"]
        self.assertEqual(payload["status"], "approved")
        self.assertNotIn("ignored_secret", payload)

    def test_metadata_editor_audit_list_uses_compact_projection_and_limit(self):
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response(),
        ) as request:
            self.store.list_metadata_editor_audits(status="pending_review", limit=10)
        params = request.call_args.kwargs["params"]
        self.assertEqual(params["status"], "eq.pending_review")
        self.assertEqual(params["limit"], "10")
        self.assertNotIn("before_metadata", params["select"])
        self.assertNotIn("proposed_metadata", params["select"])

    def test_comment_reply_draft_create_is_owner_scoped(self):
        created = {"id": "reply-draft-1", "status": "pending_review"}
        with patch(
            "core.persistent_store.requests.Session.request",
            side_effect=[self._response(), self._response([created])],
        ) as request:
            result = self.store.create_comment_reply_draft({
                "channel_id": "UC123",
                "video_id": "abcdefghijk",
                "thread_id": "thread-1",
                "parent_comment_id": "comment-1",
                "comment_text_snapshot": "Question?",
                "draft_text": "Short answer.",
                "approval_digest": "digest",
                "status": "pending_review",
            })
        self.assertEqual(result["id"], "reply-draft-1")
        self.assertEqual(request.call_count, 2)
        payload = request.call_args.kwargs["json"]
        self.assertEqual(payload["owner_key"], self.store.owner_key)

    def test_comment_reply_draft_revision_invalidates_old_approval(self):
        active = {"id": "reply-draft-1", "status": "approved"}
        updated = {"id": "reply-draft-1", "status": "pending_review"}
        with patch(
            "core.persistent_store.requests.Session.request",
            side_effect=[self._response([active]), self._response([updated])],
        ) as request:
            result = self.store.create_comment_reply_draft({
                "parent_comment_id": "comment-1",
                "draft_text": "Revised reply.",
                "approval_digest": "new-digest",
                "status": "pending_review",
            })
        self.assertEqual(result["status"], "pending_review")
        payload = request.call_args.kwargs["json"]
        self.assertEqual(payload["status"], "pending_review")
        self.assertIsNone(payload["approved_by"])
        self.assertIsNone(payload["approved_at"])

    def test_pending_comment_reply_projection_includes_can_reply_without_large_payloads(self):
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response(),
        ) as request:
            self.store.list_comment_reply_drafts(
                status="pending_review", limit=20, created_after="2026-11-23T00:00:00+00:00"
            )
        params = request.call_args.kwargs["params"]
        selected = params["select"]
        self.assertEqual(params["created_at"], "gte.2026-11-23T00:00:00+00:00")
        self.assertIn("created_at", selected)
        self.assertIn("can_reply", selected)
        self.assertIn("comment_text_snapshot", selected)
        self.assertIn("published_comment_id", selected)
        self.assertNotIn("result", selected)
        self.assertNotIn("owner_key", selected)

    def test_uncertain_or_moderated_reply_outcome_blocks_duplicate_draft(self):
        for status in ("verification_unavailable", "held_for_review", "likely_spam"):
            active = {"id": "reply-draft-1", "status": status}
            with self.subTest(status=status):
                with patch(
                    "core.persistent_store.requests.Session.request",
                    return_value=self._response([active]),
                ) as request:
                    with self.assertRaisesRegex(PersistentStoreError, "Verify it in YouTube Studio"):
                        self.store.create_comment_reply_draft({
                            "parent_comment_id": "comment-1",
                            "draft_text": "A second reply.",
                            "approval_digest": "digest-2",
                        })
                self.assertEqual(request.call_count, 1)

    def test_comment_reply_claim_is_atomic_and_owner_scoped(self):
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response([{"id": "reply-draft-1", "status": "publishing"}]),
        ) as request:
            result = self.store.claim_comment_reply_draft("reply-draft-1")
        self.assertEqual(result["status"], "publishing")
        params = request.call_args.kwargs["params"]
        self.assertEqual(params["status"], "eq.approved")
        self.assertEqual(params["owner_key"], f"eq.{self.store.owner_key}")
        self.assertEqual(request.call_args.kwargs["json"]["status"], "publishing")

    def test_enqueue_batch_dispatches_only_after_all_rows_are_saved(self):
        job = {"id": "job-123", "status": "queued"}
        row = {
            "row_number": 1,
            "video_id": "abcdefghijk",
            "context_title": "Example video",
            "status": "parsed",
            "errors": [],
        }
        with patch.object(
            self.store,
            "_request",
            side_effect=[ [job], [], {"status": "dispatch_submitted", "batch_job_id": "job-123"} ],
        ) as request:
            result = self.store.enqueue_batch(
                "conversation-1",
                "Improve titles",
                {"rows": [row]},
                source_type="spreadsheet",
            )

        self.assertEqual(result["id"], "job-123")
        self.assertEqual(result["worker_dispatch"]["status"], "dispatch_submitted")
        self.assertEqual(request.call_count, 3)
        self.assertEqual(request.call_args_list[0].args[:2], ("POST", "batch_jobs"))
        self.assertEqual(request.call_args_list[1].args[:2], ("POST", "batch_job_rows"))
        self.assertEqual(request.call_args_list[2].args[:2], ("POST", "rpc/request_batch_worker"))
        self.assertEqual(
            request.call_args_list[2].kwargs["payload"],
            {"p_batch_job_id": "job-123", "p_trigger_source": "enqueue"},
        )

    def test_enqueue_batch_keeps_saved_job_when_immediate_dispatch_fails(self):
        job = {"id": "job-456", "status": "queued"}
        with patch.object(
            self.store,
            "_request",
            side_effect=[[job], [], PersistentStoreError("GitHub dispatch unavailable")],
        ) as request:
            result = self.store.enqueue_batch(
                None,
                "Improve descriptions",
                {"rows": [{"row_number": 1, "video_id": "abcdefghijk", "status": "parsed"}]},
                source_type="spreadsheet",
            )

        self.assertEqual(result["id"], "job-456")
        self.assertEqual(result["worker_dispatch"]["status"], "watchdog_fallback")
        self.assertEqual(request.call_count, 3)


    def test_enqueue_batch_rejects_invalid_text_batch_before_any_supabase_request(self):
        invalid_text_batch = {"is_text_batch": True, "rows": []}
        with patch.object(self.store, "_request") as request:
            with self.assertRaisesRegex(ValueError, "No video rows"):
                self.store.enqueue_batch(
                    None,
                    "Malformed natural-language batch",
                    invalid_text_batch,
                    source_type="text",
                )
        request.assert_not_called()

    def test_request_batch_worker_uses_idempotent_supabase_rpc(self):
        with patch.object(
            self.store,
            "_request",
            return_value={"status": "dispatch_accepted", "batch_job_id": "job-1"},
        ) as request:
            result = self.store.request_batch_worker("job-1", trigger_source="owner_retry")

        self.assertEqual(result["status"], "dispatch_accepted")
        self.assertEqual(request.call_args.args[:2], ("POST", "rpc/request_batch_worker"))
        self.assertEqual(
            request.call_args.kwargs["payload"],
            {"p_batch_job_id": "job-1", "p_trigger_source": "owner_retry"},
        )

    def test_get_latest_worker_run_uses_most_recent_heartbeat_projection(self):
        heartbeat = {"id": 9, "status": "running", "heartbeat_at": "2026-12-11T10:00:00Z"}
        with patch.object(self.store, "_request", return_value=[heartbeat]) as request:
            result = self.store.get_latest_worker_run()

        self.assertEqual(result, heartbeat)
        self.assertEqual(request.call_args.args[:2], ("GET", "batch_worker_runs"))
        self.assertEqual(request.call_args.kwargs["params"]["order"], "started_at.desc")
        self.assertEqual(request.call_args.kwargs["params"]["limit"], "1")
        self.assertIn("heartbeat_at", request.call_args.kwargs["params"]["select"])

    def test_get_job_rows_uses_only_review_fields(self):
        with patch(
            "core.persistent_store.requests.Session.request",
            return_value=self._response(),
        ) as request:
            self.store.get_job_rows("job-123")

        selected = request.call_args.kwargs["params"]["select"]
        self.assertIn("proposed_metadata", selected)
        self.assertIn("approval_digest", selected)
        self.assertNotIn("input_payload", selected)
        self.assertNotIn("owner_key", selected)


if __name__ == "__main__":
    unittest.main()
