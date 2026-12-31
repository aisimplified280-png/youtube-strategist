import unittest

from core.content_factory_store import (
    ContentFactoryValidationError,
    list_content_plans,
    list_research_sources,
    save_content_plan,
    save_research_source,
    update_content_plan,
)


class FakeStore:
    def __init__(self):
        self.owner_key = "verified-owner-hash"
        self.records = {}
        self.requests = []

    def _request(self, method, path, *, params=None, payload=None, prefer=None):
        self.requests.append({
            "method": method,
            "path": path,
            "params": params or {},
            "payload": payload,
            "prefer": prefer,
        })
        params = params or {}
        if method == "GET":
            record_type = params.get("record_type", "").removeprefix("eq.")
            record_key = params.get("record_key", "").removeprefix("eq.")
            if record_key:
                item = self.records.get((record_type, record_key))
                return [item] if item else []
            rows = [
                row for (kind, _), row in self.records.items()
                if kind == record_type
            ]
            stage = params.get("payload->>stage")
            if stage:
                expected = stage.removeprefix("eq.")
                rows = [row for row in rows if row["payload"].get("stage") == expected]
            return rows[:int(params.get("limit", "100"))]
        if method == "POST":
            row = dict(payload)
            self.records[(row["record_type"], row["record_key"])] = {
                "record_key": row["record_key"],
                "payload": row["payload"],
                "created_at": row.get("created_at"),
                "updated_at": row.get("updated_at"),
            }
            return []
        if method == "PATCH":
            record_type = params["record_type"].removeprefix("eq.")
            record_key = params["record_key"].removeprefix("eq.")
            row = self.records[(record_type, record_key)]
            row["payload"] = payload["payload"]
            row["updated_at"] = payload["updated_at"]
            return []
        raise AssertionError(f"Unexpected method: {method}")


class ContentFactoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()

    def test_save_and_list_content_plan_is_owner_scoped_and_persistent(self):
        result = save_content_plan(
            self.store,
            {
                "title": "Build an AI job search assistant",
                "target_format": "long",
                "stage": "ready_for_review",
                "script": "Complete narration draft.",
                "storyboard": [{"scene": 1, "visual_prompt": "Dashboard animation"}],
                "thumbnail_brief": "One clear visual promise.",
                "metadata_package": {"title": "Build an AI Job Search Assistant"},
                "research_sources": [{"title": "Source", "url": "https://example.com/source"}],
                "drive_folder_url": "https://drive.google.com/drive/folders/example",
            },
        )
        self.assertTrue(result["saved"])
        self.assertEqual(result["stage"], "ready_for_review")
        self.assertEqual(result["owner_review_status"], "not_reviewed")

        listed = list_content_plans(self.store, limit=10)
        self.assertEqual(listed["returned"], 1)
        plan = listed["plans"][0]
        self.assertEqual(plan["title"], "Build an AI job search assistant")
        self.assertEqual(plan["script"], "Complete narration draft.")
        self.assertEqual(plan["storyboard"][0]["scene"], 1)
        self.assertEqual(plan["owner_review_status"], "not_reviewed")
        list_request = next(item for item in self.store.requests if item["method"] == "GET")
        self.assertEqual(list_request["params"]["owner_key"], "eq.verified-owner-hash")

    def test_existing_plan_can_be_updated_without_losing_previous_assets(self):
        saved = save_content_plan(
            self.store,
            {
                "title": "AI workflow tutorial",
                "target_format": "long",
                "script": "First script",
                "stage": "scripting",
            },
        )
        plan_id = saved["id"]
        result = update_content_plan(
            self.store,
            plan_id,
            {"script": "Revised script", "thumbnail_brief": "New thumbnail direction"},
        )
        self.assertTrue(result["updated"])
        row = self.store.records[("production_pipeline", plan_id)]["payload"]
        self.assertEqual(row["script"], "Revised script")
        self.assertEqual(row["title"], "AI workflow tutorial")
        self.assertEqual(row["thumbnail_brief"], "New thumbnail direction")
        self.assertEqual(row["owner_review_status"], "not_reviewed")

    def test_gemini_cannot_set_owner_approval_or_published_stages(self):
        with self.assertRaises(ContentFactoryValidationError):
            save_content_plan(
                self.store,
                {"title": "Unsafe", "stage": "published"},
            )
        with self.assertRaises(ContentFactoryValidationError):
            save_content_plan(
                self.store,
                {"title": "Unsafe", "owner_review_status": "approved_to_upload"},
            )
        with self.assertRaises(ContentFactoryValidationError):
            update_content_plan(
                self.store,
                "missing-plan",
                {"stage": "approved_to_upload"},
            )

    def test_invalid_urls_and_missing_title_are_rejected(self):
        with self.assertRaises(ContentFactoryValidationError):
            save_content_plan(self.store, {"notes": "No title"})
        with self.assertRaises(ContentFactoryValidationError):
            save_content_plan(
                self.store,
                {
                    "title": "Bad link",
                    "drive_folder_url": "javascript:alert(1)",
                },
            )
        with self.assertRaises(ContentFactoryValidationError):
            save_research_source(
                self.store,
                title="Untrusted scheme",
                source_url="http://example.com",
                category="ai",
                summary="Not accepted.",
            )

    def test_research_sources_are_deduplicated_by_source_url(self):
        first = save_research_source(
            self.store,
            title="New model release",
            source_url="https://example.com/model-release",
            category="model_release",
            summary="A verified release note.",
            source_date="2026-12-30",
            channel_relevance="Potential tutorial topic.",
            video_angles=[{"angle": "Hands-on walkthrough"}],
        )
        second = save_research_source(
            self.store,
            title="New model release update",
            source_url="https://example.com/model-release",
            category="model_release",
            summary="Updated source summary.",
        )
        self.assertEqual(first["id"], second["id"])
        self.assertFalse(first["updated"])
        self.assertTrue(second["updated"])
        listed = list_research_sources(self.store, limit=10)
        self.assertEqual(listed["returned"], 1)
        self.assertEqual(listed["sources"][0]["summary"], "Updated source summary.")
        self.assertEqual(listed["sources"][0]["source_type"], "gemini_research")

    def test_gemini_cannot_edit_after_owner_approval_or_upload(self):
        saved = save_content_plan(
            self.store,
            {"title": "Owner reviewed plan", "stage": "ready_for_review"},
        )
        row = self.store.records[("production_pipeline", saved["id"])]
        row["payload"]["stage"] = "approved_to_upload"
        row["payload"]["owner_review_status"] = "approved_to_upload"

        with self.assertRaises(ContentFactoryValidationError):
            update_content_plan(self.store, saved["id"], {"script": "Changed after approval"})
        with self.assertRaises(ContentFactoryValidationError):
            save_content_plan(
                self.store,
                {"title": "Changed after approval", "stage": "scripting"},
                plan_id=saved["id"],
            )

    def test_limits_are_bounded(self):
        with self.assertRaises(ContentFactoryValidationError):
            list_content_plans(self.store, limit=1000)
        with self.assertRaises(ContentFactoryValidationError):
            list_research_sources(self.store, limit=0)


if __name__ == "__main__":
    unittest.main()
