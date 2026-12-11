import unittest

from core.growth_evidence_coverage import summarize_growth_evidence_coverage


class GrowthEvidenceCoverageTests(unittest.TestCase):
    def test_counts_channel_and_shortlist_reports_without_raw_rows(self):
        evidence = {
            "channel": {
                "audience_demographics": {"status": "available", "rows": [{"viewerPercentage": 55}]},
                "geography": {"status": "no_rows", "rows": []},
                "devices": {"status": "unavailable", "rows": []},
                "subscriber_status": {"status": "available", "rows": [{"views": 12}]},
            },
            "videos": [{
                "video_id": "abcdefghijk",
                "title": "Example",
                "reports": {
                    "traffic_sources": {"status": "available", "rows": [{"views": 4}]},
                    "search_terms": {"status": "no_rows", "rows": []},
                    "audience_demographics": {"status": "unavailable", "rows": []},
                    "subscriber_status": {"status": "available", "rows": [{"views": 3}]},
                },
            }],
        }
        result = summarize_growth_evidence_coverage(evidence)
        self.assertEqual(result["report_count"], 8)
        self.assertEqual(result["available"], 4)
        self.assertEqual(result["no_rows"], 2)
        self.assertEqual(result["unavailable"], 2)
        self.assertEqual(result["shortlisted_video_count"], 1)
        summary_text = str(result)
        self.assertNotIn("viewerPercentage", summary_text)
        self.assertNotIn("'views':", summary_text)
        self.assertEqual(result["reports"][-1]["video_id"], "abcdefghijk")

    def test_limits_video_coverage_to_three_and_ignores_unknown_shapes(self):
        evidence = {
            "channel": {},
            "videos": [{"video_id": f"video00000{i}", "reports": {}} for i in range(5)],
        }
        result = summarize_growth_evidence_coverage(evidence)
        self.assertEqual(result["shortlisted_video_count"], 3)
        self.assertEqual(result["report_count"], 16)
        self.assertEqual(result["unknown"], 16)

    def test_approval_gated_reports_are_not_misreported_as_unavailable(self):
        result = summarize_growth_evidence_coverage({
            "status": "disabled_pending_approval",
            "channel": {},
            "videos": [],
        })
        self.assertEqual(result["status"], "disabled_pending_approval")
        self.assertEqual(result["report_count"], 0)
        self.assertEqual(result["available"], 0)
        self.assertEqual(result["unavailable"], 0)
        self.assertIn("disabled", result["interpretation"].lower())

    def test_missing_report_is_unknown_not_zero(self):
        result = summarize_growth_evidence_coverage({})
        self.assertEqual(result["status"], "no_data")
        self.assertEqual(result["unknown"], 4)
        self.assertIn("not zero", result["interpretation"].lower())


if __name__ == "__main__":
    unittest.main()
