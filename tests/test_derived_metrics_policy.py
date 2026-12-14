import unittest
from unittest.mock import patch

from core.derived_metrics_policy import (
    derived_metrics_allowed,
    metadata_only_strategy_snapshot,
    raw_metrics_only_strategy_snapshot,
)


class DerivedMetricsPolicyTests(unittest.TestCase):
    def test_gate_defaults_to_disabled(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(derived_metrics_allowed())

    def test_gate_requires_explicit_truthy_approval(self):
        with patch.dict("os.environ", {"STRATEGY_DERIVED_METRICS_ALLOWED": "true"}, clear=True):
            self.assertTrue(derived_metrics_allowed())
        with patch.dict("os.environ", {"STRATEGY_DERIVED_METRICS_ALLOWED": "false"}, clear=True):
            self.assertFalse(derived_metrics_allowed())

    def test_raw_metrics_only_prompt_snapshot_preserves_raw_api_values(self):
        snapshot = {
            "derived_metrics_allowed": False,
            "catalogue": {"uploads_found": 100, "videos_with_analytics": 80, "catalogue_limit": 2000},
            "channel_metrics": {"views": 500},
            "previous_channel_metrics": {"views": 600},
            "period_deltas_percent": {"views": -16.7},
            "benchmarks": {"median_ctr_percent": 4.2},
            "opportunities": [{"video_id": "abcdefghijk", "opportunity_score": 8}],
            "top_videos_by_subscriber_conversion": [{"video_id": "abcdefghijk"}],
            "daily_trend": [{"day": "2026-12-01", "views": 50}],
            "traffic_sources": [{"source": "YT_SEARCH", "views": 20}],
            "growth_evidence": {"status": "available", "channel": {"devices": {"rows": []}}},
            "video_rows": [{
                "video_id": "abcdefghijk",
                "title": "A metadata-only video",
                "current_metadata": {"title": "A metadata-only video", "description": "Source"},
                "views": 50,
                "subscribers_per_1000_views": 10,
                "opportunity_score": 8,
                "ctr_percent": 1.2,
                "creator_content_type": "SHORTS",
            }],
            "rag_metadata_context": [{"source_id": "abcdefghijk", "text": "Related metadata"}],
        }

        safe = raw_metrics_only_strategy_snapshot(snapshot)

        self.assertEqual(safe["channel_metrics"], {"views": 500})
        self.assertEqual(safe["catalogue"], {"uploads_found": 100, "videos_with_analytics": 80, "catalogue_limit": 2000})
        self.assertEqual(safe["period_deltas_percent"], {})
        self.assertEqual(safe["benchmarks"], {})
        self.assertEqual(safe["opportunities"], [])
        self.assertEqual(safe["growth_evidence"], {})
        self.assertEqual(safe["daily_trend"], snapshot["daily_trend"])
        self.assertEqual(safe["traffic_sources"], snapshot["traffic_sources"])
        self.assertEqual(len(safe["video_rows"]), 1)
        self.assertEqual(safe["video_rows"][0]["video_id"], "abcdefghijk")
        self.assertEqual(safe["video_rows"][0]["views"], 50)
        self.assertNotIn("subscribers_per_1000_views", safe["video_rows"][0])
        self.assertNotIn("opportunity_score", safe["video_rows"][0])
        self.assertEqual(safe["rag_metadata_context"], snapshot["rag_metadata_context"])

    def test_raw_metrics_only_snapshot_preserves_api_values_and_strips_custom_derivations(self):
        snapshot = {
            "derived_metrics_allowed": False,
            "catalogue": {"uploads_found": 100, "videos_with_analytics": 80, "catalogue_limit": 2000, "custom_count": 9},
            "channel_metrics": {"views": 500, "estimatedMinutesWatched": 120, "subscribersGained": 4},
            "previous_channel_metrics": {"views": 600, "estimatedMinutesWatched": 140},
            "period_deltas_percent": {"views": -16.7},
            "benchmarks": {"median_ctr_percent": 4.2},
            "opportunities": [{"video_id": "abcdefghijk", "opportunity_score": 8}],
            "top_videos_by_views": [{"video_id": "abcdefghijk", "views": 50, "subscribers_per_1000_views": 10}],
            "top_videos_by_subscriber_conversion": [{"video_id": "abcdefghijk"}],
            "daily_trend": [{"day": "2026-12-01", "views": 50}],
            "traffic_sources": [{"source": "YT_SEARCH", "views": 20}],
            "growth_evidence": {"status": "available"},
            "video_rows": [{
                "video_id": "abcdefghijk", "title": "Raw metrics video",
                "views": 50, "watch_time_minutes": 18, "subscribers_gained": 2,
                "average_view_percentage": 42.5, "impressions": 1000, "ctr_percent": 3.2,
                "subscribers_per_1000_views": 40, "opportunity_score": 8,
                "diagnosis": "conversion", "current_metadata": {"title": "Raw metrics video"},
            }],
        }

        safe = raw_metrics_only_strategy_snapshot(snapshot)

        self.assertEqual(safe["channel_metrics"], snapshot["channel_metrics"])
        self.assertEqual(safe["previous_channel_metrics"], snapshot["previous_channel_metrics"])
        self.assertEqual(safe["daily_trend"], snapshot["daily_trend"])
        self.assertEqual(safe["traffic_sources"], snapshot["traffic_sources"])
        self.assertEqual(safe["top_videos_by_views"][0]["views"], 50)
        self.assertNotIn("subscribers_per_1000_views", safe["top_videos_by_views"][0])
        self.assertNotIn("subscribers_per_1000_views", safe["video_rows"][0])
        self.assertNotIn("opportunity_score", safe["video_rows"][0])
        self.assertNotIn("diagnosis", safe["video_rows"][0])
        self.assertEqual(safe["period_deltas_percent"], {})
        self.assertEqual(safe["benchmarks"], {})
        self.assertEqual(safe["opportunities"], [])
        self.assertEqual(safe["growth_evidence"], {})
        self.assertEqual(safe["catalogue"], {"uploads_found": 100, "videos_with_analytics": 80, "catalogue_limit": 2000})


if __name__ == "__main__":
    unittest.main()
