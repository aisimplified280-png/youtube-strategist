import unittest
from unittest.mock import patch

from core.derived_metrics_policy import (
    derived_metrics_allowed,
    metadata_only_strategy_snapshot,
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

    def test_metadata_only_prompt_snapshot_removes_analytics_and_derived_fields(self):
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

        safe = metadata_only_strategy_snapshot(snapshot)

        self.assertEqual(safe["channel_metrics"], {})
        self.assertEqual(safe["catalogue"], {"uploads_found": 100, "catalogue_limit": 2000})
        self.assertEqual(safe["period_deltas_percent"], {})
        self.assertEqual(safe["benchmarks"], {})
        self.assertEqual(safe["opportunities"], [])
        self.assertEqual(safe["growth_evidence"], {})
        self.assertEqual(len(safe["video_rows"]), 1)
        self.assertEqual(safe["video_rows"][0]["video_id"], "abcdefghijk")
        self.assertNotIn("views", safe["video_rows"][0])
        self.assertNotIn("subscribers_per_1000_views", safe["video_rows"][0])
        self.assertEqual(safe["rag_metadata_context"], snapshot["rag_metadata_context"])


if __name__ == "__main__":
    unittest.main()
