"""Tests for the read-only growth experiment measurement summary."""

import unittest

from core.growth_experiment_measurement import summarize_growth_experiments


def evaluation(action_id, days, outcome):
    pairs = {
        "improved": (
            {"impressions": 100, "ctr_percent": 2.0, "views": 20, "average_view_percentage": 40.0},
            {"impressions": 150, "ctr_percent": 2.8, "views": 30, "average_view_percentage": 45.0},
        ),
        "declined": (
            {"impressions": 100, "ctr_percent": 3.0, "views": 30, "average_view_percentage": 45.0},
            {"impressions": 80, "ctr_percent": 2.0, "views": 20, "average_view_percentage": 38.0},
        ),
        "inconclusive": (
            {"impressions": 10, "ctr_percent": 2.0, "views": 2, "average_view_percentage": 40.0},
            {"impressions": 12, "ctr_percent": 2.1, "views": 3, "average_view_percentage": 41.0},
        ),
    }
    baseline, post = pairs[outcome]
    return {
        "action_id": action_id,
        "video_id": "abcdefghijk",
        "observation_days": days,
        "baseline_metrics": baseline,
        "post_metrics": post,
        "metric_deltas": {
            "ctr_delta_absolute": post["ctr_percent"] - baseline["ctr_percent"],
            "views_growth_percent": ((post["views"] - baseline["views"]) / baseline["views"]) * 100,
            "avp_delta_absolute": post["average_view_percentage"] - baseline["average_view_percentage"],
        },
        "outcome": outcome,
        "evaluated_at": f"2026-12-{days:02d}T00:00:00+00:00",
    }


def action(action_id, status="approved_published", diagnosis="packaging"):
    return {
        "id": action_id,
        "video_id": "abcdefghijk",
        "status": status,
        "diagnosis": diagnosis,
        "action_type": "metadata_optimization",
        "before_metadata": {"title": "Old title"},
        "proposed_metadata": {"title": "New title"},
    }


class GrowthExperimentMeasurementTests(unittest.TestCase):
    def test_overlapping_windows_count_as_one_action(self):
        summary = summarize_growth_experiments(
            [evaluation("a1", 7, "improved"), evaluation("a1", 14, "improved")],
            [action("a1")],
        )
        self.assertEqual(summary["observation_rows"], 2)
        self.assertEqual(summary["distinct_actions"], 1)
        self.assertEqual(summary["eligible_actions"], 1)
        self.assertEqual(summary["outcomes"]["improved"], 1)
        self.assertEqual(summary["actions"][0]["observation_windows"], [7, 14])

    def test_conflicting_windows_remain_inconclusive(self):
        summary = summarize_growth_experiments(
            [evaluation("a1", 7, "improved"), evaluation("a1", 14, "declined")],
            [action("a1")],
        )
        self.assertEqual(summary["outcomes"]["inconclusive"], 1)
        self.assertEqual(summary["actions"][0]["reason_code"], "conflicting_observation_windows")

    def test_shadow_pending_failed_and_rollback_actions_are_excluded(self):
        rollback = action("a4")
        rollback["rollback_of"] = "a0"
        evaluations = [
            evaluation("a1", 14, "improved"),
            evaluation("a2", 14, "improved"),
            evaluation("a3", 14, "improved"),
            evaluation("a4", 14, "improved"),
        ]
        actions = [
            action("a1", "shadow"),
            action("a2", "pending_review"),
            action("a3", "failed"),
            rollback,
        ]
        summary = summarize_growth_experiments(evaluations, actions)
        self.assertEqual(summary["eligible_actions"], 0)
        self.assertEqual(summary["excluded_actions"], 4)
        self.assertEqual(summary["outcomes"]["improved"], 0)

    def test_missing_action_metadata_is_not_misreported_as_a_success(self):
        summary = summarize_growth_experiments(
            [evaluation("missing-action", 14, "improved")],
            [],
        )
        self.assertEqual(summary["unmatched_actions"], 1)
        self.assertEqual(summary["eligible_actions"], 0)
        self.assertEqual(summary["outcomes"]["improved"], 0)

    def test_family_summary_separates_diagnosis_and_changed_fields(self):
        a1 = action("a1", diagnosis="packaging")
        a2 = action("a2", diagnosis="retention")
        a2["before_metadata"] = {"title": "Old", "description": "Old"}
        a2["proposed_metadata"] = {"title": "New", "description": "New"}
        summary = summarize_growth_experiments(
            [evaluation("a1", 14, "improved"), evaluation("a2", 14, "declined")],
            [a1, a2],
        )
        self.assertEqual(len(summary["families"]), 2)
        self.assertEqual(summary["families"][0]["actions"], 1)
        self.assertEqual(
            {row["diagnosis"] for row in summary["families"]},
            {"packaging", "retention"},
        )

    def test_inconclusive_reason_and_metrics_are_exposed(self):
        summary = summarize_growth_experiments(
            [evaluation("a1", 14, "inconclusive")],
            [action("a1")],
        )
        row = summary["actions"][0]
        self.assertEqual(row["outcome"], "inconclusive")
        self.assertTrue(row["reason"])
        self.assertIn("ctr_delta_absolute", row)
        self.assertEqual(summary["outcomes"]["inconclusive"], 1)


if __name__ == "__main__":
    unittest.main()
