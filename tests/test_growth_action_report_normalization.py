"""Integration tests for deterministic prioritization in the strategy report path."""

import json
import unittest

from core.channel_strategy_agent import (
    _normalize_strategy_report,
    _strategy_prompt_instructions,
)


class GrowthActionReportNormalizationTests(unittest.TestCase):
    def test_model_response_cannot_override_trusted_format_from_analytics_opportunity(self):
        opportunities = [
            {"video_id": "abcdefghijk", "creator_content_type": "SHORTS"},
            {"video_id": "abcdefghijl", "creator_content_type": "VIDEO_ON_DEMAND"},
            {"video_id": "abcdefghijm", "creator_content_type": "MIXED"},
        ]
        report = {
            "metadata_candidates": [
                {"video_id": "abcdefghijk", "creator_content_type": "VIDEO_ON_DEMAND"},
                {"video_id": "abcdefghijl", "creator_content_type": "SHORTS"},
                {"video_id": "abcdefghijm", "creator_content_type": "SHORTS"},
            ],
            "growth_actions": [],
        }

        normalized = _normalize_strategy_report(
            json.dumps(report), opportunities
        )

        by_id = {
            row["video_id"]: row["trusted_creator_content_type"]
            for row in normalized["metadata_candidates"]
        }
        self.assertEqual(by_id["abcdefghijk"], "SHORTS")
        self.assertEqual(by_id["abcdefghijl"], "VIDEO_ON_DEMAND")
        self.assertEqual(by_id["abcdefghijm"], "UNSPECIFIED")

    def test_model_priority_is_overridden_by_the_measured_evidence_rank(self):
        report = {
            "executive_summary": "Inspect measured opportunities.",
            "patterns": [],
            "growth_actions": [{
                "action": "Review the title packaging.",
                "growth_area": "packaging",
                "priority": "Low",
                "reason": "The model believes this is low priority.",
                "related_video_ids": ["abcdefghijk"],
            }],
            "content_ideas": [],
            "metadata_candidates": [],
        }
        snapshot = {
            "opportunities": [{
                "video_id": "abcdefghijk",
                "title": "AI tools tutorial",
                "diagnosis": "packaging",
                "opportunity_score": 4,
                "reasons": ["CTR is materially below the same-period peer median."],
            }],
            "period_deltas_percent": {},
            "channel_metrics_status": "available",
            "previous_metrics_status": "available",
            "derived_metrics_allowed": True,
        }

        normalized = _normalize_strategy_report(
            json.dumps(report), [], snapshot=snapshot
        )

        action = normalized["growth_actions"][0]
        self.assertEqual(action["priority"], "High")
        self.assertEqual(action["priority_tier"], "High")
        self.assertEqual(action["priority_rank"], 1)
        self.assertEqual(action["model_priority"], "Low")
        self.assertEqual(action["related_video_ids"], ["abcdefghijk"])
        self.assertEqual(action["evidence_level"], "direct_video")

    def test_missing_snapshot_does_not_promote_model_suggested_priority(self):
        report = {
            "growth_actions": [{
                "action": "Launch an AI tools series.",
                "growth_area": "content_ideation",
                "priority": "Urgent",
                "related_video_ids": [],
            }],
        }

        normalized = _normalize_strategy_report(json.dumps(report), [])

        action = normalized["growth_actions"][0]
        self.assertEqual(action["priority"], "Explore")
        self.assertEqual(action["priority_tier"], "Explore")
        self.assertEqual(action["evidence_level"], "exploratory")
        self.assertEqual(action["model_priority"], "Urgent")

    def test_growth_action_evidence_reference_attaches_exact_channel_row(self):
        snapshot = {"growth_evidence": {"status": "available", "channel": {
            "devices": {"status": "available", "rows": [{"deviceType": "MOBILE", "views": 42}]}
        }, "videos": []}}
        report = {"growth_actions": [{
            "action": "Consider a mobile-first viewing experiment.",
            "growth_area": "content_ideation",
            "audience_discovery_evidence_refs": [{"scope": "channel", "report": "devices", "row_index": 0}],
            "audience_discovery_interpretation": "Mobile accounts for the supplied 42 views.",
        }]}
        action = _normalize_strategy_report(json.dumps(report), [], snapshot=snapshot)["growth_actions"][0]
        self.assertEqual(action["audience_discovery_evidence_status"], "verified")
        self.assertEqual(action["verified_audience_discovery_evidence"][0]["row"], {"deviceType": "MOBILE", "views": 42})

    def test_video_evidence_reference_requires_exact_video_scope(self):
        snapshot = {"growth_evidence": {"status": "available", "channel": {}, "videos": [{
            "video_id": "abcdefghijk", "title": "Video A",
            "reports": {"search_terms": {"status": "available", "rows": [{"insightTrafficSourceDetail": "gemini ai", "views": 7}]}},
        }]}}
        report = {"growth_actions": [{
            "action": "Align topic framing with observed search terms.",
            "audience_discovery_evidence_refs": [{
                "scope": "video", "report": "search_terms", "video_id": "abcdefghijk", "row_index": 0,
            }],
            "audience_discovery_interpretation": "A search term was returned for Video A.",
        }]}
        action = _normalize_strategy_report(json.dumps(report), [], snapshot=snapshot)["growth_actions"][0]
        verified = action["verified_audience_discovery_evidence"][0]
        self.assertEqual(action["audience_discovery_evidence_status"], "verified")
        self.assertEqual(verified["video_id"], "abcdefghijk")
        self.assertEqual(verified["video_title"], "Video A")

    def test_unavailable_or_suppressed_report_cannot_verify_a_claim(self):
        for status in ("no_rows", "unavailable"):
            snapshot = {"growth_evidence": {"status": "available", "channel": {
                "geography": {"status": status, "rows": []}
            }, "videos": []}}
            report = {"growth_actions": [{
                "action": "Explore geographic content relevance.",
                "audience_discovery_evidence_refs": [{"scope": "channel", "report": "geography", "row_index": 0}],
                "audience_discovery_interpretation": "A country segment dominates.",
            }]}
            action = _normalize_strategy_report(json.dumps(report), [], snapshot=snapshot)["growth_actions"][0]
            self.assertEqual(action["audience_discovery_evidence_status"], "unverified")
            self.assertEqual(action["audience_discovery_interpretation"], "")
            self.assertEqual(action["verified_audience_discovery_evidence"], [])

    def test_wrong_video_id_and_out_of_range_row_are_rejected(self):
        snapshot = {"growth_evidence": {"status": "available", "channel": {}, "videos": [{
            "video_id": "abcdefghijk", "title": "Video A",
            "reports": {"traffic_sources": {"status": "available", "rows": [{"views": 5}]}},
        }]}}
        refs = [
            {"scope": "video", "report": "traffic_sources", "video_id": "zzzzzzzzzzz", "row_index": 0},
            {"scope": "video", "report": "traffic_sources", "video_id": "abcdefghijk", "row_index": 2},
            {"scope": "channel", "report": "traffic_sources", "row_index": 0},
        ]
        for ref in refs:
            report = {"growth_actions": [{
                "action": "Review discovery alignment.", "audience_discovery_evidence_refs": [ref],
                "audience_discovery_interpretation": "Unsupported report claim.",
            }]}
            action = _normalize_strategy_report(json.dumps(report), [], snapshot=snapshot)["growth_actions"][0]
            self.assertEqual(action["audience_discovery_evidence_status"], "unverified")
            self.assertEqual(action["verified_audience_discovery_evidence"], [])

    def test_freeform_audience_claim_without_structured_reference_is_discarded(self):
        report = {"growth_actions": [{
            "action": "Try a regional content series.",
            "audience_discovery_interpretation": "Most viewers are from one country.",
        }]}
        action = _normalize_strategy_report(json.dumps(report), [])["growth_actions"][0]
        self.assertEqual(action["audience_discovery_evidence_status"], "unverified")
        self.assertEqual(action["audience_discovery_interpretation"], "")
        self.assertEqual(action["verified_audience_discovery_evidence"], [])

    def test_unreferenced_growth_action_remains_valid_but_makes_no_audience_claim(self):
        report = {"growth_actions": [{"action": "Test a new content format.", "growth_area": "content_ideation"}]}
        action = _normalize_strategy_report(json.dumps(report), [])["growth_actions"][0]
        self.assertEqual(action["audience_discovery_evidence_status"], "not_claimed")
        self.assertEqual(action["audience_discovery_interpretation"], "")

    def test_prompt_adds_global_derived_metrics_restriction_when_not_approved(self):
        from core.channel_strategy_agent import _build_compact_strategy_prompt

        prompt = _build_compact_strategy_prompt(
            {"derived_metrics_allowed": False},
            cadence="daily",
            min_confidence_auto_publish=0.60,
            learning_feedback="",
            provider="gemini",
        )
        self.assertIn("ADDITIONAL DERIVED METRICS ARE NOT APPROVED", prompt)
        self.assertIn("Do not calculate or output", prompt)

    def test_growth_evidence_is_not_used_as_a_priority_source(self):
        instructions = _strategy_prompt_instructions(
            cadence="daily",
            min_confidence_auto_publish=0.60,
            learning_feedback="",
            provider="gemini",
            include_growth_evidence=True,
        )

        self.assertIn("growth_area", instructions)
        self.assertIn("The system assigns final priority from evidence", instructions)
        self.assertIn("Do not calculate custom ratios, cohorts, or scores from these new reports", instructions)
        self.assertIn("cite the exact report name", instructions)
        self.assertIn("Separate the observed report fact", instructions)
        self.assertIn("no_rows means no report rows were returned (not zero)", instructions)
        self.assertIn("Existing validated metrics remain the only priority source", instructions)
        self.assertIn("never expands eligible video IDs", instructions)
        self.assertIn("audience_discovery_evidence_refs", instructions)
        self.assertIn("application validates every reference", instructions)

    def test_growth_evidence_contract_is_shared_with_openrouter_compatible_provider(self):
        instructions = _strategy_prompt_instructions(
            cadence="daily",
            min_confidence_auto_publish=0.60,
            learning_feedback="",
            provider="openrouter",
            include_growth_evidence=True,
        )
        self.assertIn("audience_discovery_evidence_refs", instructions)
        self.assertIn("application validates every reference", instructions)

    def test_non_available_evidence_package_cannot_verify_inner_report_rows(self):
        snapshot = {"growth_evidence": {"status": "no_data", "channel": {
            "devices": {"status": "available", "rows": [{"deviceType": "MOBILE", "views": 42}]}
        }, "videos": []}}
        report = {"growth_actions": [{
            "action": "Try a mobile-first experiment.",
            "audience_discovery_evidence_refs": [{"scope": "channel", "report": "devices", "row_index": 0}],
            "audience_discovery_interpretation": "Mobile accounts for the returned views.",
        }]}
        action = _normalize_strategy_report(json.dumps(report), [], snapshot=snapshot)["growth_actions"][0]
        self.assertEqual(action["audience_discovery_evidence_status"], "unverified")
        self.assertEqual(action["verified_audience_discovery_evidence"], [])

    def test_growth_evidence_contract_is_shared_with_groq(self):
        instructions = _strategy_prompt_instructions(
            cadence="daily",
            min_confidence_auto_publish=0.60,
            learning_feedback="",
            provider="groq",
            include_growth_evidence=True,
        )
        self.assertIn("cite the exact report name", instructions)
        self.assertIn("unavailable means no conclusion can be drawn", instructions)
        self.assertIn("Do not calculate custom ratios, cohorts, or scores", instructions)
        self.assertIn("audience_discovery_evidence_refs", instructions)
        self.assertIn("application attaches verified source rows", instructions)


if __name__ == "__main__":
    unittest.main()
