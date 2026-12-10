"""Regression tests for sample-aware strategy action evaluation and learning feedback."""

import unittest
from unittest.mock import MagicMock, patch

from core.strategy_learning import (
    _action_learning_family,
    _build_action_family_stats,
    _collapse_action_evaluations,
    _directional_action_families,
    _summarize_action_families,
    classify_evaluation_with_diagnostics,
    compute_metric_deltas,
    format_learning_feedback_for_prompt,
    record_channel_evaluations,
)


def evaluate_pair(baseline, post):
    deltas = compute_metric_deltas(baseline, post)
    return classify_evaluation_with_diagnostics(baseline, post, deltas)


def stored_evaluation(action_id, observation_days, outcome):
    pairs = {
        "improved": (
            {"impressions": 100, "ctr_percent": 2.0, "views": 20, "average_view_percentage": 40.0},
            {"impressions": 150, "ctr_percent": 2.8, "views": 30, "average_view_percentage": 45.0},
        ),
        "declined": (
            {"impressions": 100, "ctr_percent": 3.0, "views": 30, "average_view_percentage": 45.0},
            {"impressions": 80, "ctr_percent": 2.0, "views": 20, "average_view_percentage": 38.0},
        ),
        "no_change": (
            {"impressions": 100, "ctr_percent": 3.0, "views": 20, "average_view_percentage": 40.0},
            {"impressions": 105, "ctr_percent": 3.1, "views": 21, "average_view_percentage": 42.0},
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
        "observation_days": observation_days,
        "baseline_metrics": baseline,
        "post_metrics": post,
        "metric_deltas": compute_metric_deltas(baseline, post),
        "outcome": outcome,
    }


def published_action(action_id, *, diagnosis="packaging", fields=("title",), status="approved_published"):
    before = {"title": "Original title", "description": "Original description", "tags": ["AI", "tools"]}
    proposed = dict(before)
    if "title" in fields:
        proposed["title"] = "Improved title"
    if "description" in fields:
        proposed["description"] = "Improved description"
    if "tags" in fields:
        proposed["tags"] = ["AI", "tools", "new topic"]
    return {
        "id": action_id,
        "status": status,
        "diagnosis": diagnosis,
        "action_type": "metadata_optimization",
        "before_metadata": before,
        "proposed_metadata": proposed,
        "video_title": f"Video {action_id}",
    }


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


@patch.dict("os.environ", {"STRATEGY_DERIVED_METRICS_ALLOWED": "true"})
class ActionLevelLearningTests(unittest.TestCase):
    def test_overlapping_windows_for_one_action_count_as_one_result(self):
        evaluations = [
            stored_evaluation("action-1", 7, "improved"),
            stored_evaluation("action-1", 14, "improved"),
        ]

        results = _collapse_action_evaluations(evaluations)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["action_outcome"], "improved")
        self.assertEqual(results[0]["observation_days"], 14)
        self.assertEqual(results[0]["observation_windows"], [7, 14])

    def test_conflicting_conclusive_windows_make_one_action_inconclusive(self):
        evaluations = [
            stored_evaluation("action-1", 7, "improved"),
            stored_evaluation("action-1", 14, "declined"),
        ]

        results = _collapse_action_evaluations(evaluations)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["action_outcome"], "inconclusive")
        self.assertEqual(
            results[0]["action_diagnostics"]["reason_code"],
            "conflicting_observation_windows",
        )

    def test_action_family_groups_by_diagnosis_and_semantic_changed_fields(self):
        title_only = published_action("a-title", fields=("title",))
        title_and_description = published_action(
            "a-both", fields=("title", "description")
        )

        self.assertEqual(
            _action_learning_family(title_only),
            ("UNCONFIRMED", "packaging", "metadata_optimization", ("title",)),
        )
        self.assertEqual(
            _action_learning_family(title_and_description),
            ("UNCONFIRMED", "packaging", "metadata_optimization", ("title", "description")),
        )

    def test_action_learning_family_includes_only_trusted_creator_content_type(self):
        shorts = published_action("shorts")
        shorts["evidence"] = {"creator_content_type": "SHORTS"}
        long_form = published_action("long")
        long_form["evidence"] = {"creator_content_type": "VIDEO_ON_DEMAND"}
        unknown = published_action("unknown")
        unknown["evidence"] = {"creator_content_type": "MIXED"}

        self.assertEqual(_action_learning_family(shorts)[0], "SHORTS")
        self.assertEqual(_action_learning_family(long_form)[0], "VIDEO_ON_DEMAND")
        self.assertEqual(_action_learning_family(unknown)[0], "UNCONFIRMED")

    def test_tag_reordering_does_not_create_a_false_tags_strategy_family(self):
        action = published_action("a-tags", fields=())
        action["proposed_metadata"]["tags"] = ["TOOLS", "ai"]
        self.assertEqual(
            _action_learning_family(action)[3],
            (),
        )

    def test_rollback_and_shadow_actions_are_excluded_from_family_learning(self):
        action = published_action("a-rollback")
        action["rollback_of"] = "original-action"
        results = [{"action_id": "a-rollback", "action_outcome": "improved"}]

        lines = _summarize_action_families(
            results,
            {"a-rollback": action},
        )

        self.assertEqual(lines, [])

    def test_family_needs_five_distinct_actions_and_three_conclusive_outcomes(self):
        actions = {
            f"title-{index}": published_action(f"title-{index}")
            for index in range(4)
        }
        results = [
            {"action_id": action_id, "action_outcome": "improved"}
            for action_id in actions
        ]

        lines = _summarize_action_families(results, actions)

        self.assertTrue(any("4 distinct action(s)" in line for line in lines))
        self.assertTrue(any("require at least 5 distinct actions" in line for line in lines))
        # Repeating one action row does not turn four independent edits into five.
        results.append({"action_id": "title-0", "action_outcome": "improved"})
        family_stats = _build_action_family_stats(results, actions)
        self.assertEqual(next(iter(family_stats.values()))["actions"], 4)
        self.assertEqual(_directional_action_families(family_stats), set())

    def test_directional_family_requires_independent_action_majority(self):
        actions = {
            f"title-{index}": published_action(f"title-{index}")
            for index in range(5)
        }
        results = [
            {"action_id": "title-0", "action_outcome": "improved"},
            {"action_id": "title-1", "action_outcome": "improved"},
            {"action_id": "title-2", "action_outcome": "improved"},
            {"action_id": "title-3", "action_outcome": "improved"},
            {"action_id": "title-4", "action_outcome": "inconclusive"},
        ]

        lines = _summarize_action_families(results, actions)

        self.assertTrue(any("5 distinct action(s)" in line for line in lines))
        self.assertTrue(any("Preliminary positive signal only" in line for line in lines))

    def test_different_changed_field_families_are_not_combined(self):
        actions = {}
        results = []
        for index in range(5):
            action_id = f"title-{index}"
            actions[action_id] = published_action(action_id, fields=("title",))
            results.append({"action_id": action_id, "action_outcome": "improved"})
        for index in range(5):
            action_id = f"description-{index}"
            actions[action_id] = published_action(action_id, fields=("description",))
            results.append({"action_id": action_id, "action_outcome": "declined"})

        lines = _summarize_action_families(results, actions)

        self.assertTrue(any("fields=title:" in line for line in lines))
        self.assertTrue(any("fields=description:" in line for line in lines))
        self.assertEqual(
            sum("Preliminary positive signal only" in line for line in lines), 1
        )
        self.assertEqual(
            sum("Preliminary negative signal only" in line for line in lines), 1
        )

    def test_prompt_feedback_counts_one_action_not_two_overlapping_windows(self):
        evaluation_rows = [
            stored_evaluation("action-1", 7, "improved"),
            stored_evaluation("action-1", 14, "improved"),
        ]
        action = published_action("action-1")

        class StoreStub:
            def list_action_evaluations(self, *, limit):
                return evaluation_rows

            def list_strategy_actions(self, *, limit):
                return [action]

            def get_strategy_action(self, action_id):
                raise AssertionError("Bulk owner-scoped action list should be used.")

        feedback = format_learning_feedback_for_prompt(StoreStub(), "verified-owner")

        self.assertIn("2 observation window(s) across 1 distinct action(s)", feedback)
        self.assertIn("1 improved", feedback)
        self.assertIn("1 distinct action(s)", feedback)
        self.assertIn("require at least 5 distinct actions", feedback)
        self.assertNotIn("Conclusive action-level examples:", feedback)


class DerivedMetricsApprovalGateTests(unittest.TestCase):
    @patch("core.strategy_learning.is_derived_metrics_allowed", return_value=False)
    def test_record_channel_evaluations_makes_no_analytics_or_store_calls(self, _gate):
        store = MagicMock()
        result = record_channel_evaluations(
            store, MagicMock(), MagicMock(), MagicMock(), "owner-1"
        )
        self.assertEqual(result, [])
        store.list_strategy_actions.assert_not_called()
        store._request.assert_not_called()

    @patch("core.strategy_learning.is_derived_metrics_allowed", return_value=False)
    def test_learning_feedback_does_not_read_existing_derived_rows(self, _gate):
        store = MagicMock()
        self.assertEqual(format_learning_feedback_for_prompt(store, "owner-1"), "")
        store.list_action_evaluations.assert_not_called()
        store.list_strategy_actions.assert_not_called()


@patch.dict("os.environ", {"STRATEGY_DERIVED_METRICS_ALLOWED": "true"})
class LearningFeedbackTests(unittest.TestCase):
    def test_prompt_learning_keeps_shorts_and_long_form_outcomes_separate(self):
        evaluations = []
        actions = []
        for index in range(5):
            short_id = f"short-{index}"
            long_id = f"long-{index}"
            evaluations.append(stored_evaluation(short_id, 14, "improved"))
            evaluations.append(stored_evaluation(long_id, 14, "declined"))
            short_action = published_action(short_id)
            short_action["evidence"] = {"creator_content_type": "SHORTS"}
            long_action = published_action(long_id)
            long_action["evidence"] = {"creator_content_type": "VIDEO_ON_DEMAND"}
            actions.extend([short_action, long_action])

        class StoreStub:
            def list_action_evaluations(self, *, limit):
                return evaluations

            def list_strategy_actions(self, *, limit):
                return actions

        feedback = format_learning_feedback_for_prompt(StoreStub(), "verified-owner")

        self.assertIn("format=SHORTS / packaging / metadata_optimization / fields=title", feedback)
        self.assertIn("format=VIDEO_ON_DEMAND / packaging / metadata_optimization / fields=title", feedback)
        self.assertIn("Preliminary positive signal only", feedback)
        self.assertIn("Preliminary negative signal only", feedback)
        self.assertIn("format=SHORTS / packaging / fields=title", feedback)
        self.assertIn("format=VIDEO_ON_DEMAND / packaging / fields=title", feedback)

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
        evaluations = [
            stored_evaluation(f"action-{index}", 14, "improved")
            for index in range(5)
        ]
        actions = [
            published_action(f"action-{index}")
            for index in range(5)
        ]

        class StoreStub:
            def list_action_evaluations(self, *, limit):
                return evaluations

            def list_strategy_actions(self, *, limit):
                return actions

            def get_strategy_action(self, action_id):
                raise AssertionError("The bulk action list should satisfy the join.")

        feedback = format_learning_feedback_for_prompt(StoreStub(), "verified-owner")

        self.assertIn("5 distinct action(s)", feedback)
        self.assertIn("5 improved", feedback)
        self.assertIn("Preliminary positive signal only", feedback)
        self.assertIn("Video action-0", feedback)
        self.assertIn("only sample-qualified, action-level outcomes", feedback.casefold())



if __name__ == "__main__":
    unittest.main()
