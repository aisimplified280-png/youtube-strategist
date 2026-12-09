"""Regression tests for sample-aware strategy action evaluation and learning feedback."""

import unittest

from core.strategy_learning import (
    classify_evaluation_with_diagnostics,
    compute_metric_deltas,
    format_learning_feedback_for_prompt,
)


def evaluate_pair(baseline, post):
    deltas = compute_metric_deltas(baseline, post)
    return classify_evaluation_with_diagnostics(baseline, post, deltas)


class EvaluationClassifierTests(unittest.TestCase):
    def test_low_volume_stays_inconclusive_and_explains_why(self):
        baseline = {
            "impressions": 14,
            "ctr_percent": 2.0,
            "views": 1,
            "average_view_percentage": 45.0,
        }
        post = {
            "impressions": 7,
            "ctr_percent": 3.0,
            "views": 2,
            "average_view_percentage": 70.0,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "inconclusive")
        self.assertEqual(
            diagnostics["reason_code"],
            "insufficient_reach_and_view_sample",
        )
        self.assertNotIn("retention", diagnostics["eligible_signals"])

    def test_ctr_improvement_requires_minimum_impressions_in_both_windows(self):
        baseline = {
            "impressions": 100,
            "ctr_percent": 2.0,
            "views": 20,
            "average_view_percentage": 40.0,
        }
        post = {
            "impressions": 120,
            "ctr_percent": 2.4,
            "views": 22,
            "average_view_percentage": 42.0,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "improved")
        self.assertEqual(diagnostics["reason_code"], "performance_improved")
        self.assertIn("ctr", diagnostics["positive_signals"])

    def test_ctr_delta_alone_cannot_override_an_under_sampled_baseline(self):
        baseline = {
            "impressions": 25,
            "ctr_percent": 1.0,
            "views": 20,
            "average_view_percentage": 40.0,
        }
        post = {
            "impressions": 120,
            "ctr_percent": 3.0,
            "views": 21,
            "average_view_percentage": 41.0,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "no_change")
        self.assertNotIn("ctr", diagnostics["eligible_signals"])
        self.assertNotIn("ctr", diagnostics["positive_signals"])

    def test_view_decline_requires_comparable_minimum_view_counts(self):
        baseline = {
            "impressions": 100,
            "ctr_percent": 3.0,
            "views": 20,
            "average_view_percentage": 45.0,
        }
        post = {
            "impressions": 100,
            "ctr_percent": 3.0,
            "views": 15,
            "average_view_percentage": 45.0,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "declined")
        self.assertIn("views", diagnostics["negative_signals"])

    def test_retention_can_be_a_signal_when_both_windows_have_enough_views(self):
        baseline = {
            "impressions": 10,
            "ctr_percent": 2.0,
            "views": 25,
            "average_view_percentage": 40.0,
        }
        post = {
            "impressions": 12,
            "ctr_percent": 2.0,
            "views": 25,
            "average_view_percentage": 46.0,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "improved")
        self.assertIn("retention", diagnostics["positive_signals"])

    def test_impression_growth_is_a_separately_sampled_reach_signal(self):
        baseline = {
            "impressions": 100,
            "ctr_percent": 2.0,
            "views": 12,
            "average_view_percentage": 40.0,
        }
        post = {
            "impressions": 130,
            "ctr_percent": 2.0,
            "views": 13,
            "average_view_percentage": 40.0,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "improved")
        self.assertIn("impressions", diagnostics["positive_signals"])

    def test_subscriber_gain_delta_requires_twenty_views_in_both_windows(self):
        baseline = {
            "impressions": 10,
            "ctr_percent": 2.0,
            "views": 25,
            "average_view_percentage": 40.0,
            "subscribers_gained": 0,
        }
        post = {
            "impressions": 12,
            "ctr_percent": 2.0,
            "views": 25,
            "average_view_percentage": 40.0,
            "subscribers_gained": 1,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "improved")
        self.assertIn("subscriber_gains", diagnostics["positive_signals"])

    def test_subscriber_gain_delta_is_not_used_with_under_sampled_views(self):
        baseline = {
            "impressions": 10,
            "ctr_percent": 2.0,
            "views": 2,
            "average_view_percentage": 40.0,
            "subscribers_gained": 0,
        }
        post = {
            "impressions": 12,
            "ctr_percent": 2.0,
            "views": 3,
            "average_view_percentage": 40.0,
            "subscribers_gained": 3,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "inconclusive")
        self.assertNotIn("subscriber_gains", diagnostics["eligible_signals"])

    def test_conflicting_eligible_signals_remain_inconclusive(self):
        baseline = {
            "impressions": 100,
            "ctr_percent": 2.0,
            "views": 30,
            "average_view_percentage": 40.0,
        }
        post = {
            "impressions": 110,
            "ctr_percent": 2.5,
            "views": 20,
            "average_view_percentage": 40.0,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "inconclusive")
        self.assertEqual(diagnostics["reason_code"], "mixed_performance_signals")
        self.assertIn("ctr", diagnostics["positive_signals"])
        self.assertIn("views", diagnostics["negative_signals"])

    def test_no_change_requires_at_least_one_eligible_comparison(self):
        baseline = {
            "impressions": 100,
            "ctr_percent": 3.0,
            "views": 20,
            "average_view_percentage": 40.0,
        }
        post = {
            "impressions": 105,
            "ctr_percent": 3.1,
            "views": 21,
            "average_view_percentage": 42.0,
        }

        outcome, diagnostics = evaluate_pair(baseline, post)

        self.assertEqual(outcome, "no_change")
        self.assertEqual(diagnostics["reason_code"], "stable_with_sufficient_sample")

    def test_missing_metrics_are_not_treated_as_zero(self):
        outcome, diagnostics = evaluate_pair({}, {})

        self.assertEqual(outcome, "inconclusive")
        self.assertEqual(
            diagnostics["reason_code"],
            "reach_and_view_data_unavailable",
        )

    def test_metric_deltas_keep_existing_supported_fields(self):
        baseline = {
            "ctr_percent": 2.0,
            "impressions": 100,
            "views": 10,
            "average_view_percentage": 40.0,
            "subscribers_gained": 1,
        }
        post = {
            "ctr_percent": 2.5,
            "impressions": 120,
            "views": 12,
            "average_view_percentage": 45.0,
            "subscribers_gained": 2,
        }

        deltas = compute_metric_deltas(baseline, post)

        self.assertEqual(deltas["ctr_delta_absolute"], 0.5)
        self.assertEqual(deltas["impressions_delta"], 20)
        self.assertEqual(deltas["views_delta"], 2)
        self.assertEqual(deltas["avp_delta_absolute"], 5.0)
        self.assertEqual(deltas["subs_delta"], 1)


class LearningFeedbackTests(unittest.TestCase):
    def test_feedback_explains_inconclusive_history_without_false_success_claims(self):
        baseline = {
            "impressions": 14,
            "ctr_percent": 2.0,
            "views": 1,
            "average_view_percentage": 45.0,
        }
        post = {
            "impressions": 7,
            "ctr_percent": 3.0,
            "views": 2,
            "average_view_percentage": 70.0,
        }
        evaluation = {
            "action_id": "action-low-volume",
            "observation_days": 7,
            "baseline_metrics": baseline,
            "post_metrics": post,
            "metric_deltas": compute_metric_deltas(baseline, post),
            "outcome": "inconclusive",
        }

        class StoreStub:
            def list_action_evaluations(self, *, limit):
                self.requested_limit = limit
                return [evaluation]

            def get_strategy_action(self, action_id):
                raise AssertionError("Inconclusive evaluations must not become examples.")

        feedback = format_learning_feedback_for_prompt(StoreStub(), "verified-owner")

        self.assertIn("1 inconclusive", feedback)
        self.assertIn("insufficient_reach_and_view_sample", feedback)
        self.assertIn("not success and not failure", feedback)
        self.assertIn("not proof of causation", feedback)

    def test_legacy_success_label_without_metric_payload_is_not_used_as_learning(self):
        evaluation = {
            "action_id": "legacy-action-without-metrics",
            "observation_days": 7,
            "baseline_metrics": {},
            "post_metrics": {},
            "metric_deltas": {},
            "outcome": "improved",
        }

        class StoreStub:
            def list_action_evaluations(self, *, limit):
                return [evaluation]

            def get_strategy_action(self, action_id):
                raise AssertionError("A legacy label without metric evidence is not a win.")

        feedback = format_learning_feedback_for_prompt(StoreStub(), "verified-owner")

        self.assertIn("1 inconclusive", feedback)
        self.assertIn("missing_stored_metrics", feedback)
        self.assertNotIn("Conclusive examples:", feedback)

    def test_feedback_uses_only_sample_qualified_improvement_examples(self):
        baseline = {
            "impressions": 100,
            "ctr_percent": 2.0,
            "views": 20,
            "average_view_percentage": 40.0,
        }
        post = {
            "impressions": 120,
            "ctr_percent": 2.5,
            "views": 22,
            "average_view_percentage": 42.0,
        }
        evaluation = {
            "action_id": "action-improved",
            "observation_days": 7,
            "baseline_metrics": baseline,
            "post_metrics": post,
            "metric_deltas": compute_metric_deltas(baseline, post),
            "outcome": "improved",
        }

        class StoreStub:
            def list_action_evaluations(self, *, limit):
                return [evaluation]

            def get_strategy_action(self, action_id):
                return {
                    "video_title": "Sample-qualified video",
                    "proposed_metadata": {"title": "Evidence-based title"},
                }

        feedback = format_learning_feedback_for_prompt(StoreStub(), "verified-owner")

        self.assertIn("1 improved", feedback)
        self.assertIn("Sample-qualified video", feedback)
        self.assertIn("Evidence-based title", feedback)
        self.assertIn("only improved/declined outcomes with adequate samples", feedback.casefold())


if __name__ == "__main__":
    unittest.main()
