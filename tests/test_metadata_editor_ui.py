import os
import unittest

from unittest.mock import patch

from ui.metadata_editor import (
    _changed_parts, _loaded_retention_evidence, _metadata_growth_review, _parse_video_id,
)


class MetadataEditorUITests(unittest.TestCase):
    def test_parse_video_id_accepts_id_watch_shorts_and_short_links(self):
        video_id = "abcdefghijk"
        self.assertEqual(_parse_video_id(video_id), video_id)
        self.assertEqual(
            _parse_video_id(f"https://www.youtube.com/watch?v={video_id}&feature=share"),
            video_id,
        )
        self.assertEqual(
            _parse_video_id(f"https://youtube.com/shorts/{video_id}"),
            video_id,
        )
        self.assertEqual(_parse_video_id(f"https://youtu.be/{video_id}"), video_id)

    def test_parse_video_id_rejects_untrusted_or_invalid_references(self):
        self.assertIsNone(_parse_video_id("not a video"))
        self.assertIsNone(_parse_video_id("https://example.com/watch?v=abcdefghijk"))
        self.assertIsNone(_parse_video_id("https://youtube.com/watch?v=too-short"))

    def test_metadata_growth_review_checks_youtube_limits_and_field_quality(self):
        resource = {
            "snippet": {
                "title": "A" * 105,
                "description": "A useful opening.\n\nMore detail.",
                "tags": ["ai", "chatgpt"],
            }
        }
        review = _metadata_growth_review(resource)
        self.assertEqual(review["title_length"], 105)
        self.assertTrue(any(level == "Fix" for level, _, _ in review["recommendations"]))
        self.assertTrue(any("opening" in heading.lower() for _, heading, _ in review["recommendations"]))

    def test_growth_review_uses_utf8_byte_and_quoted_tag_budgets(self):
        description = "తెలుగు" * 300
        tags = [f"topic {index}" for index in range(54)]
        review = _metadata_growth_review({
            "snippet": {
                "title": "Telugu metadata byte test",
                "description": description,
                "tags": tags,
            }
        })
        self.assertLess(review["description_length"], 5000)
        self.assertGreater(review["description_bytes"], 5000)
        self.assertGreater(review["tag_characters"], 500)
        self.assertGreater(review["tag_bytes"], 500)
        fixes = [heading.lower() for level, heading, _ in review["recommendations"] if level == "Fix"]
        self.assertTrue(any("utf-8 bytes" in heading or "characters /" in heading for heading in fixes))
        self.assertTrue(any("tags use" in heading for heading in fixes))

    def test_changed_parts_returns_only_modified_resource_parts(self):
        before = {
            "snippet": {"title": "Before"},
            "status": {"privacyStatus": "public"},
            "localizations": {"te": {"title": "పాత"}},
        }
        draft = {
            "snippet": {"title": "After"},
            "status": {"privacyStatus": "public"},
            "localizations": {"te": {"title": "పాత"}},
        }
        self.assertEqual(_changed_parts(before, draft), ["snippet"])

    def test_metadata_editor_routes_approval_to_central_review_queue(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "ui", "metadata_editor.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("central Review & Publishing queue", source)
        self.assertNotIn("_render_pending_review(", source)


    def test_metadata_health_has_generate_and_stage_optimization_flow(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "ui", "metadata_editor.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('"Generate optimizations"', source)
        self.assertIn('"Stage optimization for review"', source)
        self.assertIn("generate_metadata_optimization", source)
        self.assertIn("Nothing has been published", source)


    def test_metadata_editor_uses_persistent_section_tabs(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "ui", "metadata_editor.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("st.tabs(SECTIONS)", source)
        self.assertNotIn('st.segmented_control(\\n        "Metadata section"', source)
        for section in ("Core", "Localization", "Status", "Recording", "Advanced"):
            self.assertIn(section, source)

    def test_loaded_retention_evidence_requires_policy_and_same_video(self):
        video_id = "abcdefghijk"
        retention = {
            "video": {"video_id": video_id, "duration_seconds": 600},
            "period_start": "2026-10-01",
            "period_end": "2026-10-28",
            "audience_type": "ORGANIC",
            "points": [
                {"elapsedSeconds": 0, "elapsedVideoTimeRatio": 0.0, "audienceWatchRatio": 1.0},
                {"elapsedSeconds": 30, "elapsedVideoTimeRatio": 0.05, "audienceWatchRatio": 0.8},
                {"elapsedSeconds": 60, "elapsedVideoTimeRatio": 0.1, "audienceWatchRatio": 0.7},
            ],
        }
        state = {
            "_retention_intel_retention": retention,
            "_retention_intel_retention_key": (video_id, 28, "ORGANIC"),
            "_retention_intel_insights": {"moments": [{
                "timestamp_seconds": 30, "type": "sharp_drop", "severity": "medium",
                "source_evidence": "watch ratio fell", "model_observation": "drop in the segment",
                "interpretation": "A possible explanation transition issue.",
                "editor_action": "Try shortening the setup.", "transcript_excerpt": "Here is the setup.",
            }], "limitations": ["No causation"]},
            "_retention_intel_insight_key": (video_id, "2026-10-01", "2026-10-28", "ORGANIC"),
        }
        with patch("ui.metadata_editor.st.session_state", state), patch(
            "ui.metadata_editor._derived_metrics_approval_enabled", return_value=True
        ):
            result, status = _loaded_retention_evidence({}, video_id)
        self.assertIsNotNone(result)
        self.assertEqual(result["video_id"], video_id)
        self.assertEqual(result["point_count"], 3)
        self.assertEqual(result["editorial_findings"][0]["timestamp_seconds"], 30)
        self.assertIn("not the percentage of viewers", result["metric_semantics"]["audienceWatchRatio"])
        self.assertIn("available", status.lower())

    def test_loaded_retention_evidence_is_ignored_without_policy_approval_or_for_other_video(self):
        video_id = "abcdefghijk"
        state = {
            "_retention_intel_retention": {
                "video": {"video_id": video_id}, "period_start": "2026-10-01",
                "period_end": "2026-10-28", "audience_type": "ORGANIC",
                "points": [{"elapsedVideoTimeRatio": 0.0}, {"elapsedVideoTimeRatio": 1.0}],
            },
            "_retention_intel_retention_key": (video_id, 28, "ORGANIC"),
        }
        with patch("ui.metadata_editor.st.session_state", state), patch(
            "ui.metadata_editor._derived_metrics_approval_enabled", return_value=False
        ):
            denied, _ = _loaded_retention_evidence({}, video_id)
        self.assertIsNone(denied)
        with patch("ui.metadata_editor.st.session_state", state), patch(
            "ui.metadata_editor._derived_metrics_approval_enabled", return_value=True
        ):
            mismatch, status = _loaded_retention_evidence({}, "zyxwvutsrqp")
        self.assertIsNone(mismatch)
        self.assertIn("different video", status)

    def test_metadata_optimizer_receives_available_analytics_and_optional_retention(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "strategist_chat.py"), encoding="utf-8") as handle:
            prompt_source = handle.read()
        with open(os.path.join(root, "app.py"), encoding="utf-8") as handle:
            app_source = handle.read()
        self.assertIn("_fetch_metadata_performance_context(", prompt_source)
        self.assertIn("performance_context=performance_context", prompt_source)
        self.assertIn("retention_context=retention_context", prompt_source)
        self.assertIn('build(\n                            "youtubereporting", "v1"', app_source)
        self.assertIn("analytics=analytics, reporting=reporting, credentials=yt_creds", app_source)

    def test_empty_advanced_parts_do_not_create_unrelated_updates(self):
        before = {"snippet": {"title": "Title"}, "status": {"privacyStatus": "public"}}
        draft = {
            "snippet": {"title": "Title"},
            "status": {"privacyStatus": "public"},
            "brandPartner": {},
            "recordingDetails": {},
            "localizations": {},
        }
        self.assertEqual(_changed_parts(before, draft), [])


if __name__ == "__main__":
    unittest.main()
