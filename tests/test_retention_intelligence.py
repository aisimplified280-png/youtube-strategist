"""Tests for single-video YouTube audience retention retrieval and analysis."""
import unittest
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

from core.retention_intelligence import (
    _extract_json,
    build_retention_query,
    fetch_video_metadata,
    fetch_video_retention,
    normalize_retention_rows,
    transcript_context_at,
    validate_retention_insights,
)


VIDEO_ID = "AAAAAAAAAAA"


class RetentionQueryTests(unittest.TestCase):
    def test_query_uses_one_video_and_organic_audience_by_default(self):
        query = build_retention_query(
            VIDEO_ID,
            "2026-10-01",
            "2026-11-30",
        )
        self.assertEqual(query["ids"], "channel==MINE")
        self.assertEqual(query["dimensions"], "elapsedVideoTimeRatio")
        self.assertIn("audienceWatchRatio", query["metrics"])
        self.assertIn("relativeRetentionPerformance", query["metrics"])
        self.assertEqual(
            query["filters"],
            f"video=={VIDEO_ID};audienceType==ORGANIC",
        )
        self.assertEqual(query["maxResults"], 200)

    def test_query_can_request_all_audience_types(self):
        query = build_retention_query(
            VIDEO_ID,
            "2026-10-01",
            "2026-11-30",
            audience_type="ALL",
        )
        self.assertEqual(query["filters"], f"video=={VIDEO_ID}")

    def test_query_rejects_multiple_video_ids(self):
        with self.assertRaisesRegex(ValueError, "valid 11-character"):
            build_retention_query(
                f"{VIDEO_ID},BBBBBBBBBBB",
                "2026-10-01",
                "2026-11-30",
            )

    def test_query_rejects_invalid_dates_and_future_end(self):
        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            build_retention_query(VIDEO_ID, "not-a-date", "2026-11-30")
        with self.assertRaisesRegex(ValueError, "yesterday"):
            build_retention_query(
                VIDEO_ID,
                "2026-10-01",
                (date.today() + timedelta(days=1)).isoformat(),
            )

    def test_query_rejects_end_before_start(self):
        with self.assertRaisesRegex(ValueError, "earlier"):
            build_retention_query(VIDEO_ID, "2026-11-02", "2026-11-01")


class RetentionOwnershipTests(unittest.TestCase):
    def test_video_metadata_rejects_a_video_from_another_channel(self):
        youtube = MagicMock()
        youtube.videos.return_value.list.return_value.execute.return_value = {
            "items": [{
                "id": VIDEO_ID,
                "snippet": {
                    "channelId": "UC_EXTERNAL_CHANNEL",
                    "title": "Not an owner upload",
                },
                "contentDetails": {"duration": "PT1M"},
            }]
        }
        with self.assertRaisesRegex(PermissionError, "only analyses videos owned"):
            fetch_video_metadata(youtube, VIDEO_ID)

class RetentionFetchTests(unittest.TestCase):
    def test_fetch_uses_single_video_filter_and_normalizes_response(self):
        analytics = MagicMock()
        analytics.reports.return_value.query.return_value.execute.return_value = {
            "columnHeaders": [
                {"name": "elapsedVideoTimeRatio"},
                {"name": "audienceWatchRatio"},
                {"name": "relativeRetentionPerformance"},
                {"name": "startedWatching"},
                {"name": "stoppedWatching"},
                {"name": "totalSegmentImpressions"},
            ],
            "rows": [
                [0.5, 0.7, 0.1, 2, 8, 100],
                [0.0, 1.0, 0.3, 20, 1, 150],
            ],
        }
        today = date.today()
        published_day = today - timedelta(days=15)
        video = {
            "video_id": VIDEO_ID,
            "title": "Retention test",
            "published_at": f"{published_day.isoformat()}T10:00:00Z",
            "duration_seconds": 600,
        }
        result = fetch_video_retention(
            analytics,
            video,
            days=28,
            audience_type="ORGANIC",
            today=today,
        )
        params = analytics.reports.return_value.query.call_args.kwargs
        self.assertEqual(params["filters"], f"video=={VIDEO_ID};audienceType==ORGANIC")
        self.assertEqual(params["dimensions"], "elapsedVideoTimeRatio")
        self.assertEqual(params["startDate"], published_day.isoformat())
        self.assertEqual(params["endDate"], (today - timedelta(days=1)).isoformat())
        self.assertEqual(result["point_count"], 2)
        self.assertEqual(result["points"][0]["elapsedSeconds"], 0.0)
        self.assertEqual(result["points"][1]["elapsedSeconds"], 300.0)

    def test_fetch_rejects_unpublished_video(self):
        analytics = MagicMock()
        today = date.today()
        video = {
            "video_id": VIDEO_ID,
            "published_at": f"{(today + timedelta(days=1)).isoformat()}T10:00:00Z",
            "duration_seconds": 600,
        }
        with self.assertRaisesRegex(ValueError, "not been published yet"):
            fetch_video_retention(
                analytics,
                video,
                days=28,
                today=today,
            )


class RetentionNormalizationTests(unittest.TestCase):
    def test_normalization_sorts_rows_and_maps_elapsed_ratio_to_video_time(self):
        points = normalize_retention_rows([
            {
                "elapsedVideoTimeRatio": "0.50",
                "audienceWatchRatio": "0.72",
                "relativeRetentionPerformance": "0.30",
                "startedWatching": "5",
                "stoppedWatching": "12",
                "totalSegmentImpressions": "80",
            },
            {
                "elapsedVideoTimeRatio": "0.10",
                "audienceWatchRatio": "1.15",
                "relativeRetentionPerformance": "-0.1",
                "startedWatching": "2",
                "stoppedWatching": "4",
                "totalSegmentImpressions": "100",
            },
            {
                "elapsedVideoTimeRatio": "0.50",
                "audienceWatchRatio": "0.70",
            },
            {
                "elapsedVideoTimeRatio": "1.2",
                "audienceWatchRatio": "0.1",
            },
            {
                "elapsedVideoTimeRatio": "bad",
                "audienceWatchRatio": "0.1",
            },
        ], duration_seconds=600)

        self.assertEqual(len(points), 2)
        self.assertEqual(points[0]["elapsedVideoTimeRatio"], 0.1)
        self.assertEqual(points[0]["elapsedSeconds"], 60.0)
        self.assertEqual(points[0]["audienceWatchRatio"], 1.15)
        self.assertEqual(points[1]["elapsedSeconds"], 300.0)

    def test_normalization_keeps_missing_metrics_as_none(self):
        points = normalize_retention_rows(
            [{"elapsedVideoTimeRatio": 0.25, "audienceWatchRatio": None}],
            duration_seconds=400,
        )
        self.assertEqual(points[0]["audienceWatchRatio"], None)
        self.assertEqual(points[0]["elapsedSeconds"], 100.0)


class RetentionInsightTests(unittest.TestCase):
    def retention_payload(self):
        return {
            "video": {"video_id": VIDEO_ID, "title": "Test"},
            "points": [
                {
                    "elapsedVideoTimeRatio": 0.0,
                    "elapsedSeconds": 0.0,
                    "audienceWatchRatio": 1.0,
                    "relativeRetentionPerformance": 0.2,
                },
                {
                    "elapsedVideoTimeRatio": 0.2,
                    "elapsedSeconds": 120.0,
                    "audienceWatchRatio": 0.68,
                    "relativeRetentionPerformance": -0.2,
                },
                {
                    "elapsedVideoTimeRatio": 0.4,
                    "elapsedSeconds": 240.0,
                    "audienceWatchRatio": 0.55,
                    "relativeRetentionPerformance": -0.1,
                },
            ],
        }

    def test_ai_findings_are_anchored_to_actual_curve_points(self):
        retention = self.retention_payload()
        result = validate_retention_insights({
            "summary": "A visible decline appears early.",
            "moments": [
                {
                    "point_index": 1,
                    "type": "sharp_drop",
                    "severity": "high",
                    "evidence": "Watch ratio is lower at this returned point.",
                    "interpretation": "Potential opening-to-explanation pacing issue.",
                    "editor_action": "Test a shorter explanation before the example.",
                },
                {
                    "point_index": 99,
                    "type": "sharp_drop",
                    "severity": "high",
                },
                {
                    "point_index": 1.5,
                    "type": "sharp_drop",
                    "severity": "high",
                },
            ],
        }, retention)
        self.assertEqual(len(result["moments"]), 1)
        self.assertEqual(result["moments"][0]["timestamp_seconds"], 120.0)
        self.assertEqual(result["moments"][0]["elapsed_ratio"], 0.2)
        self.assertIn("audienceWatchRatio=0.68", result["moments"][0]["source_evidence"])
        self.assertIn("not the percentage of viewers", result["limitations"][1])

    def test_transcript_context_is_limited_to_the_selected_time_window(self):
        transcript = [
            {"start": 0.0, "text": "Opening line"},
            {"start": 30.0, "text": "Main explanation"},
            {"start": 45.0, "text": "The example begins"},
            {"start": 120.0, "text": "Later unrelated section"},
        ]
        excerpt = transcript_context_at(transcript, 40, before_seconds=15, after_seconds=15)
        self.assertIn("Main explanation", excerpt)
        self.assertIn("The example begins", excerpt)
        self.assertNotIn("Later unrelated section", excerpt)

    def test_json_parser_accepts_fenced_json(self):
        payload = _extract_json(
            'Here is the result:\n```json\n{"summary":"ok","moments":[]}\n```'
        )
        self.assertEqual(payload["summary"], "ok")


if __name__ == "__main__":
    unittest.main()
