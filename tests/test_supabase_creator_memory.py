import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.supabase_creator_memory import (
    SupabaseCreatorMemoryStore,
    get_creator_memory_store,
)
import core.creator_db as creator_db
from core.creator_db import (
    claim_legacy_owner_records,
    get_creator_preferences,
    get_latest_daily_briefing,
    get_pipeline_items,
    get_radar_items,
    get_recent_proposal_history,
    record_proposal_decision,
    save_daily_briefing,
    save_pipeline_item,
    save_radar_item,
    set_creator_preference,
    update_pipeline_stage,
)


class _Response:
    def __init__(self, value=None):
        self.value = [] if value is None else value
        self.content = json.dumps(self.value).encode("utf-8") if self.value is not None else b""

    def raise_for_status(self):
        return None

    def json(self):
        return self.value


class _FakeMemoryStore:
    BACKFILL_KEY = "sqlite_backfill_v1"

    def __init__(self, *, ready=False):
        self.ready = ready
        self.owner_key = "verified-owner-hash"
        self.imported = []
        self.upserts = []
        self.remote_records = {}

    def is_backfilled(self, refresh=False):
        return self.ready

    def insert_records_ignoring_existing(self, records):
        self.imported.extend(records)
        return len(records)

    def upsert_record(self, record_type, record_key, payload):
        self.upserts.append((record_type, record_key, payload))
        self.remote_records[(record_type, str(record_key))] = {
            "record_key": str(record_key),
            "payload": payload,
        }
        if record_type == "migration" and payload.get("state") == "completed":
            self.ready = True

    def list_records(self, record_type, *, limit=500):
        rows = [
            row for (kind, _), row in self.remote_records.items()
            if kind == record_type
        ]
        return rows[:limit]


class SupabaseCreatorMemoryStoreTests(unittest.TestCase):
    def test_owner_key_matches_existing_persistent_store_hash_convention(self):
        owner = "google-subject-private"
        store = SupabaseCreatorMemoryStore("https://example.supabase.co", "service-key", owner)
        self.assertEqual(store.owner_key, hashlib.sha256(owner.encode("utf-8")).hexdigest())
        self.assertNotIn(owner, store.owner_key)

    def test_import_uses_ignore_duplicates_and_server_only_owner_key(self):
        store = SupabaseCreatorMemoryStore("https://example.supabase.co", "service-key", "owner-1")
        with patch(
            "core.supabase_creator_memory.requests.Session.request",
            return_value=_Response([]),
        ) as request:
            count = store.insert_records_ignoring_existing([
                {
                    "record_type": "preference",
                    "record_key": "voice_tone",
                    "payload": {"pref_value": "Direct and warm"},
                }
            ])
        self.assertEqual(count, 1)
        kwargs = request.call_args.kwargs
        self.assertEqual(kwargs["headers"]["Prefer"], "resolution=ignore-duplicates,return=minimal")
        self.assertEqual(kwargs["params"]["on_conflict"], "owner_key,record_type,record_key")
        sent = kwargs["json"][0]
        self.assertEqual(sent["record_type"], "preference")
        self.assertEqual(sent["record_key"], "voice_tone")
        self.assertEqual(sent["owner_key"], store.owner_key)

    def test_invalid_or_demo_owner_cannot_create_remote_store(self):
        secrets = {
            "supabase": {
                "url": "https://example.supabase.co",
                "service_role_key": "service-key",
            }
        }
        self.assertIsNone(get_creator_memory_store(None, secrets))
        self.assertIsNone(get_creator_memory_store("default_owner", secrets))
        self.assertIsNone(get_creator_memory_store("demo", secrets))
        self.assertIsNotNone(get_creator_memory_store("verified-owner", secrets))


class CreatorMemoryBackfillTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_path = os.environ.get("CREATOR_GROWTH_DB_PATH")
        os.environ["CREATOR_GROWTH_DB_PATH"] = str(
            Path(self.temp_dir.name) / "creator-memory.sqlite3"
        )

    def tearDown(self):
        if self.old_path is None:
            os.environ.pop("CREATOR_GROWTH_DB_PATH", None)
        else:
            os.environ["CREATOR_GROWTH_DB_PATH"] = self.old_path
        self.temp_dir.cleanup()

    def test_backfill_claims_owner_and_exports_durable_tables_idempotently(self):
        # Populate default-owner legacy records first, then run the same owner claim
        # that the app performs after Google owner verification.
        set_creator_preference("voice_tone", "Technical, practical, calm")
        record_proposal_decision(
            "video-1", "digest-1", "approved", {"title": "A test title"},
            feedback="Good evidence.",
        )
        save_pipeline_item("idea-1", "AI Job Search Assistant", "idea")
        save_radar_item(
            "radar-1", "Model release", "https://example.com", "model_release",
            "Verified summary", [{"angle": "Practical demo"}],
        )
        save_daily_briefing(
            "briefing-1", "channel-1", "2026-11-30", {"status": "ready"}
        )
        self.assertTrue(claim_legacy_owner_records("verified-owner")["success"])

        remote = _FakeMemoryStore()
        with patch.object(creator_db, "get_creator_memory_store", return_value=remote):
            result = creator_db.sync_creator_memory_to_supabase("verified-owner")

        self.assertTrue(result["success"], result)
        self.assertFalse(result["skipped"])
        self.assertGreaterEqual(result["attempted"], 5)
        kinds = {item["record_type"] for item in remote.imported}
        self.assertTrue({
            "preference", "proposal_history", "production_pipeline",
            "research_radar", "daily_briefing",
        }.issubset(kinds))
        self.assertFalse(any(item["record_type"] == "briefing_lock" for item in remote.imported))
        marker = [row for row in remote.upserts if row[0] == "migration"]
        self.assertEqual(marker[-1][2]["state"], "completed")

        # The local completion marker plus remote marker make the next call a no-op.
        with patch.object(creator_db, "get_creator_memory_store", return_value=remote):
            second = creator_db.sync_creator_memory_to_supabase("verified-owner")
        self.assertTrue(second["success"])
        self.assertTrue(second["skipped"])

    def test_backfill_refuses_unclaimed_or_differently_claimed_local_data(self):
        claim_legacy_owner_records("owner-a")
        remote = _FakeMemoryStore()
        with patch.object(creator_db, "get_creator_memory_store", return_value=remote):
            result = creator_db.sync_creator_memory_to_supabase("owner-b")
        self.assertFalse(result["success"])
        self.assertIn("not been claimed", result["reason"])
        self.assertEqual(remote.imported, [])

    def test_active_preferences_and_proposal_history_use_remote_after_backfill(self):
        remote = _FakeMemoryStore(ready=True)
        remote.remote_records[("preference", "voice_tone")] = {
            "record_key": "voice_tone",
            "payload": {"pref_key": "voice_tone", "pref_value": "Cloud voice"},
        }
        remote.remote_records[("proposal_history", "17")] = {
            "record_key": "17",
            "payload": {
                "id": 17,
                "video_id": "video-cloud",
                "proposal_digest": "digest-cloud",
                "status": "APPLIED",
                "proposal": {"title": "Cloud title"},
                "feedback": "Verified",
                "updated_at": "2026-11-30T10:00:00+00:00",
            },
        }
        with patch.object(creator_db, "_ready_creator_memory_store", return_value=remote):
            prefs = get_creator_preferences(owner_id="verified-owner")
            set_creator_preference("target_audience", "Telugu-first AI learners", owner_id="verified-owner")
            history = get_recent_proposal_history(limit=5, owner_id="verified-owner")
            record_proposal_decision(
                "video-local", "digest-local", "APPLIED", {"title": "Local title"},
                owner_id="verified-owner",
            )

        self.assertEqual(prefs["voice_tone"], "Cloud voice")
        self.assertTrue(any(row[0] == "preference" and row[1] == "target_audience" for row in remote.upserts))
        self.assertEqual(history[0]["video_id"], "video-cloud")
        proposal_writes = [row for row in remote.upserts if row[0] == "proposal_history"]
        self.assertTrue(proposal_writes)
        self.assertIn(":", proposal_writes[-1][1])
        self.assertTrue(proposal_writes[-1][2]["local_database_instance_id"])



    def test_pipeline_radar_and_briefing_are_read_through_and_dual_written(self):
        remote = _FakeMemoryStore(ready=True)
        with patch.object(creator_db, "_ready_creator_memory_store", return_value=remote):
            save_pipeline_item(
                "idea-cloud-1",
                "AI Job Search Assistant",
                "idea",
                target_format="long",
                notes="Build a practical tutorial",
                concepts=[{"angle": "Resume workflow"}],
                owner_id="verified-owner",
            )
            update_pipeline_stage("idea-cloud-1", "scripting", owner_id="verified-owner")
            pipeline = get_pipeline_items(owner_id="verified-owner")
            radar_id = "radar-cloud-1"
            save_radar_item(
                radar_id,
                "New AI release",
                "https://example.com/release",
                "model_release",
                "Verified launch summary",
                [{"angle": "What changed"}],
                owner_id="verified-owner",
            )
            radar = get_radar_items(owner_id="verified-owner")
            briefing = {"status": "ready", "summary": {"opportunity_count": 2}}
            save_daily_briefing(
                "briefing-cloud-1",
                "channel-cloud",
                "2026-11-30",
                briefing,
                owner_id="verified-owner",
            )
            loaded_briefing = get_latest_daily_briefing(
                "channel-cloud",
                run_date="2026-11-30",
                owner_id="verified-owner",
            )

        self.assertEqual(pipeline[0]["id"], "idea-cloud-1")
        self.assertEqual(pipeline[0]["stage"], "scripting")
        self.assertEqual(pipeline[0]["concepts"], [{"angle": "Resume workflow"}])
        self.assertEqual(radar[0]["id"], radar_id)
        self.assertEqual(radar[0]["video_angles"], [{"angle": "What changed"}])
        self.assertEqual(loaded_briefing, briefing)
        synced_types = {item[0] for item in remote.upserts}
        self.assertTrue({
            "production_pipeline", "research_radar", "daily_briefing"
        }.issubset(synced_types))

    def test_remote_reads_merge_local_recovery_records_without_hiding_cloud_rows(self):
        owner = "verified-owner"
        remote = _FakeMemoryStore(ready=True)
        old = "2000-01-01T00:00:00+00:00"

        remote.remote_records[("preference", "voice_tone")] = {
            "record_key": "voice_tone",
            "updated_at": old,
            "payload": {"pref_key": "voice_tone", "pref_value": "Old cloud voice", "updated_at_utc": old},
        }
        remote.remote_records[("preference", "cloud_only_pref")] = {
            "record_key": "cloud_only_pref",
            "updated_at": old,
            "payload": {"pref_key": "cloud_only_pref", "pref_value": "Cloud-only setting"},
        }
        remote.remote_records[("production_pipeline", "pipeline-merge")] = {
            "record_key": "pipeline-merge",
            "updated_at": old,
            "payload": {"id": "pipeline-merge", "title": "Offline title", "stage": "idea", "updated_at": old},
        }
        remote.remote_records[("production_pipeline", "pipeline-cloud-only")] = {
            "record_key": "pipeline-cloud-only",
            "updated_at": old,
            "payload": {"id": "pipeline-cloud-only", "title": "Cloud-only idea", "stage": "idea", "updated_at": old},
        }
        remote.remote_records[("research_radar", "radar-merge")] = {
            "record_key": "radar-merge",
            "updated_at": old,
            "payload": {
                "id": "radar-merge", "title": "Offline radar", "source_url": "https://example.com",
                "category": "model_release", "summary": "Old cloud summary", "video_angles": [],
                "status": "active", "discovered_date": "2000-01-01",
            },
        }
        remote.remote_records[("research_radar", "radar-cloud-only")] = {
            "record_key": "radar-cloud-only",
            "updated_at": old,
            "payload": {
                "id": "radar-cloud-only", "title": "Cloud-only radar", "source_url": "https://example.org",
                "category": "model_release", "summary": "Cloud record", "video_angles": [],
                "status": "active", "discovered_date": "2000-01-01",
            },
        }
        remote.remote_records[("daily_briefing", "briefing-merge")] = {
            "record_key": "briefing-merge",
            "updated_at": old,
            "payload": {
                "id": "briefing-merge", "channel_id": "channel-merge", "run_date": "2026-11-30",
                "status": "ready", "created_at_utc": old, "briefing": {"summary": "Old cloud briefing"},
            },
        }
        remote.remote_records[("proposal_history", "cloud-history:1")] = {
            "record_key": "cloud-history:1",
            "updated_at": old,
            "payload": {
                "id": 1, "video_id": "cloud-only-video", "proposal_digest": "cloud-digest",
                "status": "APPLIED", "proposal": {"title": "Cloud-only proposal"},
                "feedback": "", "updated_at": old,
            },
        }

        # Simulate a temporary cloud outage: every successful local write remains in SQLite.
        with patch.object(creator_db, "_ready_creator_memory_store", return_value=None):
            set_creator_preference("voice_tone", "New local voice", owner_id=owner)
            record_proposal_decision(
                "local-video", "local-digest", "APPROVED", {"title": "Local proposal"},
                owner_id=owner,
            )
            save_pipeline_item(
                "pipeline-merge", "Offline title", "scripting", owner_id=owner,
            )
            save_pipeline_item(
                "pipeline-local-only", "Local-only idea", "idea", owner_id=owner,
            )
            save_radar_item(
                "radar-merge", "Offline radar", "https://example.com", "model_release",
                "New local summary", [{"angle": "Local angle"}], owner_id=owner,
            )
            save_radar_item(
                "radar-local-only", "Local-only radar", "https://example.net", "model_release",
                "Local radar summary", [], owner_id=owner,
            )
            save_daily_briefing(
                "briefing-merge", "channel-merge", "2026-11-30",
                {"summary": "New local briefing"}, owner_id=owner,
            )

        with patch.object(creator_db, "_ready_creator_memory_store", return_value=remote):
            prefs = get_creator_preferences(owner_id=owner)
            history = get_recent_proposal_history(limit=10, owner_id=owner)
            pipeline = get_pipeline_items(owner_id=owner)
            radar = get_radar_items(owner_id=owner)
            briefing = get_latest_daily_briefing(
                "channel-merge", run_date="2026-11-30", owner_id=owner,
            )

        self.assertEqual(prefs["voice_tone"], "New local voice")
        self.assertEqual(prefs["cloud_only_pref"], "Cloud-only setting")

        history_video_ids = {item["video_id"] for item in history}
        self.assertIn("local-video", history_video_ids)
        self.assertIn("cloud-only-video", history_video_ids)

        pipeline_by_id = {item["id"]: item for item in pipeline}
        self.assertEqual(pipeline_by_id["pipeline-merge"]["stage"], "scripting")
        self.assertIn("pipeline-local-only", pipeline_by_id)
        self.assertIn("pipeline-cloud-only", pipeline_by_id)

        radar_by_id = {item["id"]: item for item in radar}
        self.assertEqual(radar_by_id["radar-merge"]["summary"], "New local summary")
        self.assertIn("radar-local-only", radar_by_id)
        self.assertIn("radar-cloud-only", radar_by_id)

        self.assertEqual(briefing, {"summary": "New local briefing"})


    def test_cloud_unavailable_marks_local_memory_for_reconciliation(self):
        with patch.object(
            creator_db,
            "get_creator_memory_store",
            side_effect=RuntimeError("temporary connection failure"),
        ):
            self.assertIsNone(creator_db._ready_creator_memory_store("verified-owner"))
        conn = creator_db.get_db_connection()
        try:
            row = conn.execute(
                "SELECT meta_value FROM system_metadata WHERE meta_key = 'creator_memory_sync_pending'"
            ).fetchone()
            self.assertEqual(row[0], "1")
        finally:
            conn.close()


    def test_reconciliation_updates_existing_cloud_record_when_local_recovery_is_newer(self):
        save_pipeline_item(
            "recovery-idea",
            "Updated from local recovery",
            "recording",
            owner_id="verified-owner",
        )
        self.assertTrue(claim_legacy_owner_records("verified-owner")["success"])
        creator_db._mark_creator_memory_sync_pending()

        remote = _FakeMemoryStore(ready=True)
        remote.remote_records[("production_pipeline", "recovery-idea")] = {
            "record_key": "recovery-idea",
            "updated_at": "2000-01-01T00:00:00+00:00",
            "payload": {
                "id": "recovery-idea",
                "title": "Old cloud value",
                "stage": "idea",
                "updated_at": "2000-01-01T00:00:00+00:00",
            },
        }
        with patch.object(creator_db, "get_creator_memory_store", return_value=remote):
            result = creator_db.sync_creator_memory_to_supabase("verified-owner")

        self.assertTrue(result["success"], result)
        repairs = [
            item for item in remote.upserts
            if item[0] == "production_pipeline" and item[1] == "recovery-idea"
        ]
        self.assertTrue(repairs)
        self.assertEqual(repairs[-1][2]["title"], "Updated from local recovery")
        self.assertEqual(repairs[-1][2]["stage"], "recording")

    def test_demo_mode_never_uses_supabase_creator_memory(self):
        with patch.object(
            creator_db, "get_creator_memory_store",
            side_effect=AssertionError("Demo mode must not construct Supabase memory storage."),
        ):
            prefs = get_creator_preferences(is_demo=True)
            history = get_recent_proposal_history(is_demo=True)
        self.assertTrue(prefs)
        self.assertTrue(history)


if __name__ == "__main__":
    unittest.main()
