import unittest

from core.growth_evidence import collect_growth_evidence, compact_growth_evidence


VIDEO_A = {
    "video_id": "video000001",
    "title": "First AI tools video",
    "views": 120,
    "subscribers_per_1000_views": 4.2,
    "creator_content_type": "VIDEO_ON_DEMAND",
}
VIDEO_B = {
    "video_id": "video000002",
    "title": "Second AI tools video",
    "views": 80,
    "subscribers_per_1000_views": 2.1,
    "creator_content_type": "SHORTS",
}
VIDEO_C = {
    "video_id": "video000003",
    "title": "Third AI tools video",
    "views": 60,
    "subscribers_per_1000_views": 1.1,
    "creator_content_type": "SHORTS",
}
VIDEO_D = {
    "video_id": "video000004",
    "title": "Fourth AI tools video",
    "views": 30,
    "subscribers_per_1000_views": 0.5,
    "creator_content_type": "VIDEO_ON_DEMAND",
}


class GrowthEvidenceCollectionTests(unittest.TestCase):
    def _query(self, calls, *, empty_dimensions=None, fail_dimensions=None):
        def query(metrics, **kwargs):
            calls.append((metrics, kwargs))
            dimensions = kwargs.get("dimensions")
            if dimensions == fail_dimensions:
                return [], "unavailable: HttpError (HTTP 429)"
            if dimensions == empty_dimensions:
                return [], "available"
            row = {"views": 10, "estimatedMinutesWatched": 5}
            if dimensions == "insightTrafficSourceDetail":
                row["insightTrafficSourceDetail"] = "gemini ai tools"
            elif dimensions == "insightTrafficSourceType":
                row["insightTrafficSourceType"] = "YT_SEARCH"
            elif dimensions in {"ageGroup,gender"}:
                row.update({"ageGroup": "age18-24", "gender": "female", "viewerPercentage": 42.5})
            elif dimensions == "country":
                row["country"] = "IN"
            elif dimensions == "deviceType":
                row["deviceType"] = "MOBILE"
            elif dimensions == "subscribedStatus":
                row["subscribedStatus"] = "SUBSCRIBED"
            return [row], "available"
        return query

    def test_queries_four_channel_reports_and_four_reports_per_shortlisted_video(self):
        calls = []
        evidence = collect_growth_evidence(
            self._query(calls),
            [VIDEO_A, VIDEO_B, VIDEO_C, VIDEO_D],
            opportunities=[VIDEO_B, VIDEO_A],
            derived_metrics_allowed=True,
            period={"current_start": "2026-11-01", "current_end": "2026-11-28"},
        )
        self.assertEqual(len(calls), 16)
        self.assertEqual(
            [video["video_id"] for video in evidence["videos"]],
            ["video000002", "video000001", "video000003"],
        )
        self.assertEqual(evidence["video_scope_count"], 3)
        self.assertEqual(evidence["status"], "available")

    def test_disabled_approval_skips_audience_and_discovery_api_calls(self):
        calls = []
        evidence = collect_growth_evidence(
            self._query(calls),
            [VIDEO_A, VIDEO_B, VIDEO_C],
            opportunities=[VIDEO_B],
            max_videos=2,
        )
        self.assertEqual(evidence["status"], "disabled_pending_approval")
        self.assertEqual(evidence["videos"], [])
        self.assertEqual(calls, [])

    def test_search_term_queries_are_youtube_search_only_sorted_and_capped(self):
        calls = []
        evidence = collect_growth_evidence(
            self._query(calls),
            [VIDEO_A],
            opportunities=[VIDEO_A],
            max_videos=1,
            derived_metrics_allowed=True,
        )
        search_calls = [
            (metrics, kwargs)
            for metrics, kwargs in calls
            if kwargs.get("dimensions") == "insightTrafficSourceDetail"
        ]
        self.assertEqual(len(search_calls), 1)
        metrics, kwargs = search_calls[0]
        self.assertEqual(kwargs["traffic_source_type"], "YT_SEARCH")
        self.assertEqual(kwargs["sort"], "-views")
        self.assertEqual(kwargs["max_results"], 25)
        self.assertEqual(kwargs["video_id"], "video000001")
        self.assertEqual(evidence["videos"][0]["reports"]["search_terms"]["rows"][0]["insightTrafficSourceDetail"], "gemini ai tools")

    def test_empty_report_is_no_rows_not_zero(self):
        calls = []
        evidence = collect_growth_evidence(
            self._query(calls, empty_dimensions="country"),
            [VIDEO_A],
            opportunities=[VIDEO_A],
            max_videos=1,
            derived_metrics_allowed=True,
        )
        report = evidence["channel"]["geography"]
        self.assertEqual(report["status"], "no_rows")
        self.assertEqual(report["rows"], [])
        self.assertIn("not zero", report["note"].lower())

    def test_one_report_failure_does_not_abort_other_evidence(self):
        calls = []
        evidence = collect_growth_evidence(
            self._query(calls, fail_dimensions="deviceType"),
            [VIDEO_A],
            opportunities=[VIDEO_A],
            max_videos=1,
            derived_metrics_allowed=True,
        )
        self.assertEqual(evidence["channel"]["devices"]["status"], "unavailable")
        self.assertEqual(evidence["channel"]["geography"]["status"], "available")
        self.assertEqual(len(calls), 8)

    def test_no_valid_video_candidates_skips_video_detail_requests(self):
        calls = []
        evidence = collect_growth_evidence(
            self._query(calls),
            [{"video_id": "invalid-id", "views": 10}],
            derived_metrics_allowed=True,
        )
        self.assertEqual(evidence["video_scope_count"], 0)
        self.assertEqual(len(calls), 4)

    def test_compaction_caps_rows_and_shortlisted_videos(self):
        calls = []
        evidence = collect_growth_evidence(
            self._query(calls),
            [VIDEO_A, VIDEO_B, VIDEO_C, VIDEO_D],
            opportunities=[VIDEO_A, VIDEO_B, VIDEO_C, VIDEO_D],
            derived_metrics_allowed=True,
        )
        for report in evidence["channel"].values():
            report["rows"] = [{"views": index, "country": "IN", "ignored": "x"} for index in range(20)]
        compact = compact_growth_evidence(evidence)
        self.assertEqual(len(compact["videos"]), 3)
        self.assertEqual(len(compact["channel"]["geography"]["rows"]), 8)
        self.assertNotIn("ignored", compact["channel"]["geography"]["rows"][0])

    def test_strict_compaction_reduces_growth_rows_and_video_count(self):
        calls = []
        evidence = collect_growth_evidence(
            self._query(calls),
            [VIDEO_A, VIDEO_B, VIDEO_C],
            opportunities=[VIDEO_A, VIDEO_B, VIDEO_C],
            derived_metrics_allowed=True,
        )
        compact = compact_growth_evidence(evidence, max_videos=1, row_limit=2)
        self.assertEqual(len(compact["videos"]), 1)
        self.assertEqual(len(compact["channel"]["geography"]["rows"]), 1)
        self.assertEqual(len(compact["videos"][0]["reports"]["search_terms"]["rows"]), 1)


if __name__ == "__main__":
    unittest.main()
