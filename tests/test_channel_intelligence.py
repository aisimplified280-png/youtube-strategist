import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock

from core.channel_intelligence import (
    build_channel_patterns,
    discover_scheduled_uploads,
    enrich_upload_timing,
    enrich_with_early_performance,
    fetch_daily_video_activity,
    persist_intelligence_history,
)


class ChannelIntelligenceTests(unittest.TestCase):
    def test_upload_timestamp_is_converted_to_channel_local_time(self):
        rows = enrich_upload_timing([{
            "video_id": "abcdefghijk",
            "published_at": "2026-11-27T12:00:00Z",
        }])
        row = rows[0]
        self.assertEqual(row["published_at_local"], "2026-11-27T17:30:00+05:30")
        self.assertEqual(row["publish_weekday_local"], "Friday")
        self.assertEqual(row["publish_time_window"], "evening")

    def test_first_seven_day_metrics_are_not_emitted_for_incomplete_window(self):
        publish_at = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        from zoneinfo import ZoneInfo
        publish_day = publish_at.astimezone(ZoneInfo("America/Los_Angeles")).date()
        daily = [
            {"video": "abcdefghijk", "day": (publish_day + timedelta(days=offset)).isoformat(),
             "views": 10, "estimatedMinutesWatched": 3, "subscribersGained": 1}
            for offset in range(3)
        ]
        row = enrich_with_early_performance([{
            "video_id": "abcdefghijk", "published_at": publish_at.isoformat()
        }], daily)[0]
        self.assertFalse(row["first_7d_complete"])
        self.assertIsNone(row["first_7d_views"])

    def test_complete_first_seven_day_window_is_aggregated(self):
        publish_at = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        from zoneinfo import ZoneInfo
        publish_day = publish_at.astimezone(ZoneInfo("America/Los_Angeles")).date()
        daily = [
            {"video": "abcdefghijk", "day": (publish_day + timedelta(days=offset)).isoformat(),
             "views": 10, "estimatedMinutesWatched": 3, "subscribersGained": 1}
            for offset in range(7)
        ]
        row = enrich_with_early_performance([{
            "video_id": "abcdefghijk", "published_at": publish_at.isoformat()
        }], daily)[0]
        self.assertTrue(row["first_7d_complete"])
        self.assertEqual(row["first_7d_views"], 70)
        self.assertEqual(row["first_7d_subscribers"], 7)

    def test_pattern_strength_uses_minimum_sample_gate(self):
        rows = [{
            "video_id": f"video{i:07d}",
            "creator_content_type": "VIDEO_ON_DEMAND",
            "format_group": "Standard videos (>180 sec)",
            "publish_weekday_local": "Saturday",
            "publish_time_window": "evening",
            "publish_hour_local": 18,
            "first_7d_views": 100 + i,
            "first_7d_subscribers": 1,
            "current_metadata": {"title": f"How to build AI tools {i}"},
        } for i in range(5)]
        patterns = build_channel_patterns(rows)
        saturday = next(item for item in patterns["timing_by_weekday"] if item["group"] == "Saturday")
        self.assertEqual(saturday["sample_size"], 5)
        self.assertEqual(saturday["evidence_strength"], "provisional")
        self.assertTrue(patterns["metadata_title_features"])

    def test_only_future_private_videos_are_scheduled_candidates(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        details = {
            "abcdefghijk": {
                "snippet": {"title": "Upcoming private", "publishedAt": "2026-11-30T00:00:00Z"},
                "status": {"privacyStatus": "private", "publishAt": "2026-12-04T12:00:00Z"},
                "contentDetails": {"duration": "PT8M"},
            },
            "bcdefghijkl": {
                "snippet": {"title": "Public", "publishedAt": "2026-11-30T00:00:00Z"},
                "status": {"privacyStatus": "public", "publishAt": "2026-12-04T12:00:00Z"},
                "contentDetails": {"duration": "PT8M"},
            },
            "cdefghijklm": {
                "snippet": {"title": "Past schedule", "publishedAt": "2026-11-30T00:00:00Z"},
                "status": {"privacyStatus": "private", "publishAt": "2026-11-30T12:00:00Z"},
                "contentDetails": {"duration": "PT8M"},
            },
        }
        scheduled = discover_scheduled_uploads(details, now=now)
        self.assertEqual([item["video_id"] for item in scheduled], ["abcdefghijk"])
        self.assertEqual(scheduled[0]["privacy_status"], "private")

    def test_daily_activity_query_paginates_and_uses_confirmed_video_ids(self):
        class Request:
            def __init__(self, payload):
                self.payload = payload
            def execute(self):
                return self.payload

        class Reports:
            def __init__(self):
                self.calls = []
            def query(self, **kwargs):
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    return Request({
                        "columnHeaders": [{"name": "day"}, {"name": "video"}, {"name": "views"}],
                        "rows": [["2026-11-01", "abcdefghijk", 10]],
                        "nextPageToken": "next",
                    })
                return Request({
                    "columnHeaders": [{"name": "day"}, {"name": "video"}, {"name": "views"}],
                    "rows": [["2026-11-02", "abcdefghijk", 20]],
                })

        reports = Reports()
        analytics = MagicMock()
        analytics.reports.return_value = reports
        rows = fetch_daily_video_activity(
            analytics, ["abcdefghijk", "invalid"], date(2026, 11, 1), date(2026, 11, 30)
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(reports.calls[1]["pageToken"], "next")
        self.assertEqual(reports.calls[0]["dimensions"], "day,video")
        self.assertEqual(reports.calls[0]["filters"], "video==abcdefghijk")

    def test_history_persists_deduplicated_daily_metadata_and_schedule_records(self):
        store = MagicMock()
        result = persist_intelligence_history(
            store, "owner-hash",
            video_rows=[{
                "video_id": "abcdefghijk", "title": "Test",
                "current_metadata": {"title": "Test", "description": "Body", "tags": []},
                "published_at": "2026-11-01T00:00:00Z",
                "creator_content_type": "VIDEO_ON_DEMAND", "duration_seconds": 300,
            }],
            daily_rows=[{
                "video": "abcdefghijk", "day": "2026-11-02", "views": 25,
                "estimatedMinutesWatched": 60,
            }],
            scheduled_uploads=[{
                "video_id": "lmnopqrstuv", "title": "Scheduled",
                "publish_at": "2026-12-04T12:00:00+00:00", "privacy_status": "private",
            }],
        )
        self.assertEqual(result["daily_rows"], 1)
        self.assertEqual(result["metadata_revisions"], 1)
        self.assertEqual(result["scheduled_uploads"], 1)
        self.assertEqual(store._request.call_count, 3)


if __name__ == "__main__":
    unittest.main()
