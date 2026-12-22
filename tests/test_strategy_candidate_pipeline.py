"""Regression tests for review-only metadata-quality candidates."""

import unittest

from channel_strategy_worker import _metadata_candidates


class MetadataCandidatePipelineTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            "opportunities": [{
                "video_id": "abcDEF12345",
                "title": "AI tools",
                "impressions": None,
                "reasons": ["2 views in the scan period versus a 6 median."],
                "current_metadata": {
                    "title": "AI tools",
                    "description": "",
                    "tags": [],
                },
            }]
        }
        self.candidate = {
            "video_id": "abcDEF12345",
            "diagnosis": "metadata_quality",
            "decision": "review",
            "confidence": 0.78,
            "fields_to_modify": ["description"],
            "factual_evidence": "AI tools",
            "proposed_title": "AI tools",
            "proposed_description": "A proposed description grounded in the existing title.",
            "proposed_tags": [],
            "rationale": "The current description is empty.",
        }


    def test_empty_field_list_recovers_only_nonempty_changed_review_fields(self):
        candidate = {
            **self.candidate,
            "fields_to_modify": [],
            "proposed_title": "AI Tools That Actually Save Time",
            "proposed_description": "A proposed description grounded in the existing title.",
        }
        result = _metadata_candidates(
            self.snapshot,
            {"metadata_candidates": [candidate]},
            limit=3,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["fields_to_modify"], ["title", "description"])
        self.assertTrue(result[0]["fields_to_modify_repaired"])
        self.assertTrue(result[0]["metadata_audit_only"])

    def test_empty_field_list_with_no_real_difference_is_rejected(self):
        candidate = {
            **self.candidate,
            "fields_to_modify": [],
            "proposed_title": "AI tools",
            "proposed_description": "",
            "proposed_tags": [],
        }
        result = _metadata_candidates(
            self.snapshot,
            {"metadata_candidates": [candidate]},
            limit=3,
        )
        self.assertEqual(result, [])

    def test_explicit_nonempty_field_list_is_not_silently_expanded(self):
        candidate = {
            **self.candidate,
            "fields_to_modify": ["description"],
            "proposed_title": "A different title",
        }
        result = _metadata_candidates(
            self.snapshot,
            {"metadata_candidates": [candidate]},
            limit=3,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["fields_to_modify"], ["description"])
        self.assertFalse(result[0]["fields_to_modify_repaired"])

    def test_metadata_quality_candidate_can_enter_review_without_ctr(self):
        result = _metadata_candidates(
            self.snapshot,
            {"metadata_candidates": [self.candidate]},
            limit=3,
        )
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["metadata_audit_only"])
        self.assertEqual(result[0]["decision"], "review")
        self.assertEqual(result[0]["current_metadata"]["description"], "")

    def test_unconfirmed_format_can_receive_review_only_metadata_audit(self):
        snapshot = {
            "opportunities": [],
            "unscored_short_duration_uploads": [{
                "video_id": "abcDEF12345",
                "title": "AI tools",
                "current_metadata": {
                    "title": "AI tools",
                    "description": "",
                    "tags": [],
                },
            }],
        }
        result = _metadata_candidates(
            snapshot,
            {"metadata_candidates": [self.candidate]},
            limit=3,
        )
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["metadata_audit_only"])
        self.assertEqual(result[0]["decision"], "review")

    def test_metadata_quality_candidate_requires_exact_source_quote(self):
        candidate = {**self.candidate, "factual_evidence": "This phrase is not in source metadata"}
        result = _metadata_candidates(
            self.snapshot,
            {"metadata_candidates": [candidate]},
            limit=3,
        )
        self.assertEqual(result, [])

    def test_metadata_quality_candidate_cannot_be_auto_publish(self):
        candidate = {**self.candidate, "decision": "auto_publish"}
        result = _metadata_candidates(
            self.snapshot,
            {"metadata_candidates": [candidate]},
            limit=3,
        )
        self.assertEqual(result, [])

    def test_metadata_quality_candidate_requires_review_confidence_band(self):
        candidate = {**self.candidate, "confidence": 0.91}
        result = _metadata_candidates(
            self.snapshot,
            {"metadata_candidates": [candidate]},
            limit=3,
        )
        self.assertEqual(result, [])

    def test_measured_ctr_fallback_fills_remaining_slots_after_model_candidate(self):
        snapshot = {
            "opportunities": [
                {
                    "video_id": "abcDEF12345",
                    "title": "AI tools",
                    "impressions": None,
                    "reasons": ["2 views in the scan period."],
                    "current_metadata": {"title": "AI tools", "description": "", "tags": []},
                },
                *[
                    {
                        "video_id": video_id,
                        "title": f"AI tutorial {index}",
                        "impressions": 500 + index,
                        "reasons": ["Thumbnail CTR is 1.2% versus a 5.0% same-period peer median."],
                        "current_metadata": {
                            "title": f"AI tutorial {index}",
                            "description": "Source description",
                            "tags": [],
                        },
                    }
                    for index, video_id in enumerate(
                        ("secondVID001", "thirdVID000", "fourthVID00"), start=2
                    )
                ],
            ]
        }
        result = _metadata_candidates(
            snapshot,
            {"metadata_candidates": [self.candidate]},
            limit=3,
        )
        self.assertEqual(
            [item["video_id"] for item in result],
            ["abcDEF12345", "secondVID001", "thirdVID000"],
        )
        self.assertTrue(all(item["decision"] == "review" for item in result))
        self.assertTrue(all(item["diagnosis"] == "packaging" for item in result[1:]))

    def test_ctr_fallback_deduplicates_model_candidate_and_respects_limit(self):
        snapshot = {
            "opportunities": [{
                "video_id": "abcDEF12345",
                "title": "AI tools",
                "impressions": 500,
                "reasons": ["Thumbnail CTR is 1.2% versus a 5.0% peer median."],
                "current_metadata": {"title": "AI tools", "description": "", "tags": []},
            }]
        }
        result = _metadata_candidates(
            snapshot,
            {"metadata_candidates": [self.candidate]},
            limit=3,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["video_id"], "abcDEF12345")
        self.assertTrue(result[0]["metadata_audit_only"])

    def test_metadata_quality_candidate_stays_review_only_even_with_ctr_evidence(self):
        snapshot = {
            "opportunities": [{
                **self.snapshot["opportunities"][0],
                "impressions": 500,
                "reasons": ["Thumbnail CTR is 1.2% versus a 5.0% same-period peer median."],
            }]
        }
        candidate = {**self.candidate, "decision": "auto_publish"}
        result = _metadata_candidates(
            snapshot,
            {"metadata_candidates": [candidate]},
            limit=3,
        )
        # The invalid metadata-quality candidate is rejected; a separate deterministic
        # CTR fallback may still create a review-only packaging item.
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["decision"], "review")
        self.assertEqual(result[0]["diagnosis"], "packaging")


if __name__ == "__main__":
    unittest.main()
