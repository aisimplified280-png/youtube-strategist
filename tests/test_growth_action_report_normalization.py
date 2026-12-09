"""Integration tests for deterministic prioritization in the strategy report path."""

import json
import unittest

from core.channel_strategy_agent import (
    _normalize_strategy_report,
    _strategy_prompt_instructions,
)


class GrowthActionReportNormalizationTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
