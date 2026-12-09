"""Tests for deterministic evidence-based growth-action prioritization."""

import unittest

from core.growth_prioritization import prioritize_growth_actions


def opportunity(video_id, diagnosis="packaging", score=4):
    return {
        "video_id": video_id,
        "title": f"Video {video_id}",
        "diagnosis": diagnosis,
        "opportunity_score": score,
        "reasons": [f"Measured {diagnosis} signal for {video_id}."],
    }


class GrowthActionPrioritizationTests(unittest.TestCase):
    def test_high_priority_requires_a_link_to_a_matching_high_video_opportunity(self):
        actions = [{
            "action": "Review packaging for the underperforming upload.",
            "growth_area": "packaging",
            "priority": "Low",
            "related_video_ids": ["video00001a"],
        }]

        result = prioritize_growth_actions(
            actions, [opportunity("video00001a", "packaging", 4)]
        )

        self.assertEqual(result[0]["priority_tier"], "High")
        self.assertEqual(result[0]["priority_rank"], 1)
        self.assertEqual(result[0]["evidence_level"], "direct_video")
        self.assertIn("measured video opportunity", result[0]["priority_reason"])
        self.assertEqual(result[0]["model_priority"], "Low")
        self.assertEqual(result[0]["priority"], "High")

    def test_medium_priority_for_matching_review_level_video_signal(self):
        result = prioritize_growth_actions(
            [{
                "action": "Inspect the opening and pacing.",
                "growth_area": "retention",
                "related_video_ids": ["video00002a"],
            }],
            [opportunity("video00002a", "retention", 2)],
        )

        self.assertEqual(result[0]["priority_tier"], "Medium")
        self.assertEqual(result[0]["evidence_level"], "direct_video")
        self.assertIn("Validate", result[0]["priority_reason"])

    def test_wrong_diagnosis_does_not_support_the_action_priority(self):
        result = prioritize_growth_actions(
            [{
                "action": "Rewrite the title.",
                "growth_area": "packaging",
                "priority": "Urgent",
                "related_video_ids": ["video00003a"],
            }],
            [opportunity("video00003a", "retention", 8)],
        )

        self.assertEqual(result[0]["priority_tier"], "Explore")
        self.assertEqual(result[0]["related_video_ids"], [])
        self.assertEqual(result[0]["evidence_level"], "exploratory")

    def test_unlinked_action_cannot_promote_itself_using_model_priority(self):
        result = prioritize_growth_actions(
            [{
                "action": "Launch a new content series.",
                "growth_area": "content_ideation",
                "priority": "Critical",
                "related_video_ids": ["not-in-evidence"],
            }],
            [opportunity("video00004a", "packaging", 10)],
        )

        self.assertEqual(result[0]["priority_tier"], "Explore")
        self.assertEqual(result[0]["related_video_ids"], [])
        self.assertEqual(result[0]["model_priority"], "Critical")

    def test_channel_metric_decline_can_support_medium_priority(self):
        result = prioritize_growth_actions(
            [{
                "action": "Investigate the fall in channel watch time.",
                "growth_area": "channel_watch_time",
                "related_video_ids": [],
            }],
            [],
            period_deltas={"estimatedMinutesWatched": -12.5},
            channel_metrics_status="available",
            previous_metrics_status="available",
        )

        self.assertEqual(result[0]["priority_tier"], "Medium")
        self.assertEqual(result[0]["evidence_level"], "channel_trend")
        self.assertIn("declined 12.5%", result[0]["priority_reason"])
        self.assertIn("not proof", result[0]["priority_reason"])

    def test_missing_channel_report_status_does_not_create_a_trend_priority(self):
        result = prioritize_growth_actions(
            [{
                "action": "Try to improve views.",
                "growth_area": "channel_views",
                "related_video_ids": [],
            }],
            [],
            period_deltas={"views": -30.0},
            channel_metrics_status="available",
            previous_metrics_status="unavailable: HttpError",
        )

        self.assertEqual(result[0]["priority_tier"], "Explore")
        self.assertEqual(result[0]["evidence_level"], "exploratory")

    def test_positive_or_zero_channel_delta_does_not_create_a_trend_priority(self):
        for delta in (0, 8.0):
            result = prioritize_growth_actions(
                [{
                    "action": "Improve subscribers.",
                    "growth_area": "channel_subscribers",
                    "related_video_ids": [],
                }],
                [],
                period_deltas={"subscribersGained": delta},
                channel_metrics_status="available",
                previous_metrics_status="available",
            )
            self.assertEqual(result[0]["priority_tier"], "Explore")

    def test_actions_sort_by_measured_priority_not_model_priority(self):
        actions = [
            {
                "action": "Unlinked experiment",
                "growth_area": "content_ideation",
                "priority": "High",
                "related_video_ids": [],
            },
            {
                "action": "Review retention",
                "growth_area": "retention",
                "priority": "Low",
                "related_video_ids": ["video00005b"],
            },
            {
                "action": "Fix high-signal packaging",
                "growth_area": "packaging",
                "priority": "Low",
                "related_video_ids": ["video00005a"],
            },
        ]
        ranked = prioritize_growth_actions(
            actions,
            [
                opportunity("video00005a", "packaging", 4),
                opportunity("video00005b", "retention", 2),
            ],
        )

        self.assertEqual(
            [item["action"] for item in ranked],
            [
                "Fix high-signal packaging",
                "Review retention",
                "Unlinked experiment",
            ],
        )
        self.assertEqual([item["priority_rank"] for item in ranked], [1, 2, 3])

    def test_unstated_growth_area_can_be_inferred_from_one_linked_diagnosis(self):
        result = prioritize_growth_actions(
            [{
                "action": "Look at title packaging.",
                "related_video_ids": ["video00006a"],
            }],
            [opportunity("video00006a", "packaging", 4)],
        )

        self.assertEqual(result[0]["growth_area"], "packaging")
        self.assertEqual(result[0]["priority_tier"], "High")

    def test_invalid_ids_and_duplicate_ids_are_removed(self):
        result = prioritize_growth_actions(
            [{
                "action": "Packaging action",
                "growth_area": "packaging",
                "related_video_ids": ["video00007a", "missing00001", "video00007a"],
            }],
            [opportunity("video00007a", "packaging", 4)],
        )

        self.assertEqual(result[0]["related_video_ids"], ["video00007a"])
        self.assertEqual(len(result[0]["evidence_basis"]), 1)


if __name__ == "__main__":
    unittest.main()
