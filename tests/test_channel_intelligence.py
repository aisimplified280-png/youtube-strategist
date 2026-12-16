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
    recommend_schedule_changes,
)


class ChannelIntelligenceTests(unittest.TestCase):
    def test_ai_schedule_change_requires_private_and_more_than_48_hours_lead(self):
        from core.metadata.resource import validate_schedule_recommendation
        from youtube_analytics_connector import MetadataValidationError

        now = datetime(2026, 12, 1, 0, tzinfo=timezone.utc)
        valid = {"status": {
            "privacyStatus": "private",
            "publishAt": "2026-12-04T12:00:00Z",
        }}
        parsed = validate_schedule_recommendation(valid, now=now)
        self.assertEqual(parsed, datetime(2026, 12, 4, 12, tzinfo=timezone.utc))

        too_soon = {"status": {
            "privacyStatus": "private",
            "publishAt": "2026-12-02T12:00:00Z",
        }}
        with self.assertRaises(MetadataValidationError):
            validate_schedule_recommendation(too_soon, now=now)

        not_private = {"status": {
            "privacyStatus": "public",
            "publishAt": "2026-12-04T12:00:00Z",
        }}
        with self.assertRaises(MetadataValidationError):
            validate_schedule_recommendation(not_private, now=now)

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

    def test_derived_metrics_are_disabled_without_explicit_approval(self):
        from unittest.mock import patch
        from core.channel_intelligence import collect_channel_intelligence

        with (
            patch("core.channel_intelligence.fetch_daily_video_activity", return_value=[
                {"video": "abcdefghijk", "day": "2026-11-20", "views": 12}
            ]),
            patch("core.channel_intelligence.persist_intelligence_history", return_value={
                "daily_rows": 1, "metadata_revisions": 1, "scheduled_uploads": 0
            }),
            patch("core.channel_intelligence.enrich_upload_timing") as enrich,
        ):
            result = collect_channel_intelligence(
                reporting=object(), credentials=object(), store=object(), owner_key="owner",
                video_rows=[{
                    "video_id": "abcdefghijk",
                    "published_at": "2026-11-10T12:00:00Z",
                    "current_metadata": {"title": "A title", "description": "", "tags": []},
                }],
                all_video_ids=["abcdefghijk"],
                scheduled_uploads=[],
                today=date(2026, 12, 1),
            )
        self.assertEqual(result["derived_metrics_status"], "disabled_pending_youtube_approval")
        self.assertEqual(result["patterns"]["status"], "disabled_pending_youtube_approval")
        self.assertEqual(result["enriched_video_rows"], [])
        enrich.assert_not_called()

    def test_schedule_recommendation_requires_minimum_same_format_samples_and_uplift(self):
        now = datetime(2026, 12, 1, 0, tzinfo=timezone.utc)
        scheduled = [{
            "video_id": "abcdefghijk",
            "title": "Scheduled long-form",
            "publish_at": "2026-12-04T12:00:00Z",
            "privacy_status": "private",
            "duration_seconds": 480,
            "format_group": "Standard videos (>180 sec)",
            "creator_content_type": None,
            "has_live_stream_details": False,
        }]
        patterns = {
            "timing_by_weekday_and_window": [
                {
                    "format_group": "Standard videos (>180 sec)",
                    "weekday": "Friday",
                    "time_window": "evening",
                    "sample_size": 5,
                    "median_first_7d_views": 100,
                    "median_publish_hour_local": 18,
                    "median_publish_minute_local": 0,
                },
                {
                    "format_group": "Standard videos (>180 sec)",
                    "weekday": "Saturday",
                    "time_window": "evening",
                    "sample_size": 6,
                    "median_first_7d_views": 140,
                    "median_publish_hour_local": 18,
                    "median_publish_minute_local": 30,
                },
            ]
        }
        result = recommend_schedule_changes(scheduled, patterns, now=now)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["recommended_slot"]["weekday"], "Saturday")
        self.assertEqual(result[0]["evidence"]["observed_median_view_difference_percent"], 40.0)
        self.assertTrue(result[0]["requires_owner_approval"])
        self.assertIn("not proof", result[0]["rationale"])

    def test_schedule_recommendation_skips_short_duration_unconfirmed_upload(self):
        now = datetime(2026, 12, 1, 0, tzinfo=timezone.utc)
        scheduled = [{
            "video_id": "abcdefghijk",
            "title": "Short-duration candidate",
            "publish_at": "2026-12-04T12:00:00Z",
            "privacy_status": "private",
            "duration_seconds": 55,
            "format_group": "Format unconfirmed",
            "creator_content_type": None,
        }]
        patterns = {
            "timing_by_weekday_and_window": [
                {
                    "format_group": "Shorts",
                    "weekday": "Saturday",
                    "time_window": "evening",
                    "sample_size": 20,
                    "median_first_7d_views": 1000,
                    "median_publish_hour_local": 18,
                    "median_publish_minute_local": 0,
                }
            ]
        }
        self.assertEqual(recommend_schedule_changes(scheduled, patterns, now=now), [])

    def test_schedule_recommendation_skips_when_target_is_too_close_to_another_upload(self):
        now = datetime(2026, 12, 1, 0, tzinfo=timezone.utc)
        scheduled = [
            {
                "video_id": "abcdefghijk",
                "title": "Scheduled long-form",
                "publish_at": "2026-12-04T12:00:00Z",
                "privacy_status": "private",
                "duration_seconds": 480,
                "format_group": "Standard videos (>180 sec)",
                "has_live_stream_details": False,
            },
            {
                "video_id": "bcdefghijkl",
                "title": "Existing upload",
                "publish_at": "2026-12-05T13:00:00Z",
                "privacy_status": "private",
                "duration_seconds": 900,
                "format_group": "Standard videos (>180 sec)",
            },
        ]
        patterns = {
            "timing_by_weekday_and_window": [
                {"format_group": "Standard videos (>180 sec)", "weekday": "Friday",
                 "time_window": "evening", "sample_size": 5, "median_first_7d_views": 100,
                 "median_publish_hour_local": 18, "median_publish_minute_local": 0},
                {"format_group": "Standard videos (>180 sec)", "weekday": "Saturday",
                 "time_window": "evening", "sample_size": 6, "median_first_7d_views": 150,
                 "median_publish_hour_local": 18, "median_publish_minute_local": 30},
            ]
        }
        self.assertEqual(recommend_schedule_changes(scheduled, patterns, now=now), [])

    def test_reporting_api_daily_report_is_aggregated_by_video_and_day(self):
        from unittest.mock import patch

        csv_payload = (
            "date,video_id,views,watch_time_minutes,average_view_duration_seconds,"
            "average_view_duration_percentage,likes,comments,shares,subscribers_gained,"
            "subscribers_lost,live_or_on_demand,subscribed_status,country_code\n"
            "2026-11-01,abcdefghijk,10,15,60,40,2,1,0,1,0,ON_DEMAND,SUBSCRIBED,IN\n"
            "2026-11-01,abcdefghijk,20,25,90,50,4,2,1,2,0,ON_DEMAND,UNSUBSCRIBED,US\n"
        ).encode("utf-8")
        response = MagicMock()
        response.content = csv_payload
        session = MagicMock()
        session.get.return_value = response
        with (
            patch("core.channel_intelligence._get_activity_report_job",
                  return_value=({"id": "job-1"}, False)),
            patch("core.channel_intelligence._reporting_items",
                  return_value=[{"downloadUrl": "https://reports.example/daily.csv"}]),
            patch("core.channel_intelligence.AuthorizedSession", return_value=session),
        ):
            rows = fetch_daily_video_activity(
                MagicMock(), object(), date(2026, 11, 1), date(2026, 11, 30),
                video_ids=["abcdefghijk"],
            )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["views"], 30.0)
        self.assertEqual(rows[0]["estimatedMinutesWatched"], 40.0)
        self.assertAlmostEqual(rows[0]["averageViewDuration"], 80.0)
        self.assertAlmostEqual(rows[0]["averageViewPercentage"], 46.6666667, places=5)


    def test_reporting_api_download_retries_429_and_honors_retry_after(self):
        from unittest.mock import patch
        from core.channel_intelligence import _download_reporting_payload

        throttled = MagicMock()
        throttled.status_code = 429
        throttled.headers = {"Retry-After": "0"}
        throttled.json.return_value = {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}
        throttled.content = b""
        success = MagicMock()
        success.status_code = 200
        success.headers = {}
        success.content = b"csv-data"
        session = MagicMock()
        session.get.side_effect = [throttled, success]

        with (
            patch("core.channel_intelligence.time.sleep"),
            patch("core.channel_intelligence._LAST_REPORT_DOWNLOAD_AT", 0.0),
        ):
            payload = _download_reporting_payload(
                session, {"id": "report-429", "downloadUrl": "https://example.invalid/report"}
            )

        self.assertEqual(payload, b"csv-data")
        self.assertEqual(session.get.call_count, 2)

    def test_reporting_api_download_retries_403_resource_exhausted(self):
        from unittest.mock import patch
        from core.channel_intelligence import _download_reporting_payload

        throttled = MagicMock()
        throttled.status_code = 403
        throttled.headers = {}
        throttled.json.return_value = {
            "error": {"errors": [{"reason": "RESOURCE_EXHAUSTED"}]}
        }
        success = MagicMock()
        success.status_code = 200
        success.headers = {}
        success.content = b"csv-data"
        session = MagicMock()
        session.get.side_effect = [throttled, success]

        with (
            patch("core.channel_intelligence.time.sleep"),
            patch("core.channel_intelligence._LAST_REPORT_DOWNLOAD_AT", 0.0),
        ):
            payload = _download_reporting_payload(
                session, {"id": "report-403", "downloadUrl": "https://example.invalid/report"}
            )

        self.assertEqual(payload, b"csv-data")
        self.assertEqual(session.get.call_count, 2)

    def test_reporting_api_download_uses_persisted_rows_when_report_is_already_claimed(self):
        from unittest.mock import patch

        store = MagicMock()
        store._request.return_value = [{
            "video_id": "abcdefghijk", "metric_date": "2026-11-01", "views": 12,
            "watch_time_minutes": 3, "average_view_duration_seconds": 15,
            "average_view_percentage": 50, "likes": 1, "comments": 0,
            "shares": 0, "subscribers_gained": 1, "subscribers_lost": 0,
        }]
        session = MagicMock()

        with (
            patch("core.channel_intelligence._get_activity_report_job", return_value=({"id": "job-1"}, False)),
            patch("core.channel_intelligence._reporting_items", return_value=[{
                "id": "report-already-downloaded", "downloadUrl": "https://example.invalid/report"
            }]),
            patch("core.channel_intelligence._claim_reporting_download", return_value=False),
            patch("core.channel_intelligence.AuthorizedSession", return_value=session),
        ):
            rows = fetch_daily_video_activity(
                MagicMock(), object(), date(2026, 11, 1), date(2026, 11, 1),
                video_ids=["abcdefghijk"], store=store, owner_key="owner-hash",
            )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["views"], 12.0)
        session.get.assert_not_called()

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
        self.assertEqual(store._request.call_count, 4)
        self.assertTrue(any(
            call.args[1] == "rpc/record_channel_video_metadata_revisions"
            for call in store._request.call_args_list
        ))
        self.assertTrue(any(
            call.args[1] == "rpc/prune_channel_intelligence_history"
            for call in store._request.call_args_list
        ))


    def test_history_persistence_deduplicates_every_upsert_conflict_key(self):
        store = MagicMock()
        video = {
            "video_id": "abcdefghijk",
            "title": "Test",
            "current_metadata": {"title": "Test", "description": "Body", "tags": []},
            "published_at": "2026-11-01T00:00:00Z",
            "creator_content_type": "VIDEO_ON_DEMAND",
            "duration_seconds": 300,
        }
        daily = {
            "video": "abcdefghijk",
            "day": "2026-11-02",
            "views": 25,
            "estimatedMinutesWatched": 60,
        }
        scheduled = {
            "video_id": "lmnopqrstuv",
            "title": "Scheduled",
            "publish_at": "2026-12-04T12:00:00+00:00",
            "privacy_status": "private",
        }

        result = persist_intelligence_history(
            store,
            "owner-hash",
            video_rows=[video, dict(video)],
            daily_rows=[daily, dict(daily)],
            scheduled_uploads=[scheduled, dict(scheduled)],
        )

        self.assertEqual(result["daily_rows"], 1)
        self.assertEqual(result["metadata_revisions"], 1)
        self.assertEqual(result["scheduled_uploads"], 1)
        calls = {
            call.args[1]: call.kwargs.get("payload")
            for call in store._request.call_args_list
            if len(call.args) > 1
        }
        self.assertEqual(len(calls["channel_video_daily_metrics"]), 1)
        self.assertEqual(len(calls["rpc/record_channel_video_metadata_revisions"]["p_revisions"]), 1)
        self.assertEqual(len(calls["channel_scheduled_video_state"]), 1)

    def test_daily_metric_dates_are_canonicalized_before_conflict_deduplication(self):
        store = MagicMock()
        daily_rows = [
            {"video": "abcdefghijk", "day": "2026-11-02", "views": 25},
            {"video": "abcdefghijk", "day": "20261102", "views": 30},
        ]
        result = persist_intelligence_history(
            store, "owner-hash",
            video_rows=[],
            daily_rows=daily_rows,
            scheduled_uploads=[],
        )
        self.assertEqual(result["daily_rows"], 1)
        daily_call = next(
            call for call in store._request.call_args_list
            if call.args[1] == "channel_video_daily_metrics"
        )
        self.assertEqual(len(daily_call.kwargs["payload"]), 1)
        self.assertEqual(daily_call.kwargs["payload"][0]["metric_date"], "2026-11-02")
        self.assertEqual(daily_call.kwargs["payload"][0]["views"], 30)

if __name__ == "__main__":
    unittest.main()
