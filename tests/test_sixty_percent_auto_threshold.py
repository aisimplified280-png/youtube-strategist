import unittest

from core.channel_strategy_agent import evaluate_autonomous_policy
from core.metadata_gatekeeper import _deterministic_precheck


class SixtyPercentAutoThresholdTests(unittest.TestCase):
    def test_sixty_percent_packaging_candidate_can_pass_policy_gates(self):
        settings = {
            "automation_mode": "autonomous",
            "emergency_pause": False,
            "min_confidence_auto_publish": 0.60,
            "max_daily_minor_publishes": 3,
            "max_weekly_publishes": 5,
        }
        decision = {
            "decision": "auto_publish",
            "confidence": 0.60,
            "cadence": "daily",
            "rationale": "Evidence-backed packaging change.",
        }
        before = {"title": "Original title", "description": "Source text", "tags": ["AI"]}
        proposed = {"title": "Improved title", "description": "Source text", "tags": ["AI"]}
        status, _, fields = evaluate_autonomous_policy(
            settings, decision, before, proposed,
            cooldown_allows_publish=True, daily_count=0, cadence_count=0,
        )
        self.assertEqual(status, "auto_publish")
        self.assertEqual(fields, ["title"])

    def test_below_sixty_percent_never_auto_publishes(self):
        settings = {
            "automation_mode": "autonomous",
            "emergency_pause": False,
            "min_confidence_auto_publish": 0.60,
            "max_daily_minor_publishes": 3,
            "max_weekly_publishes": 5,
        }
        decision = {"decision": "auto_publish", "confidence": 0.59, "cadence": "daily"}
        before = {"title": "Original title", "description": "Source text", "tags": ["AI"]}
        proposed = {"title": "Improved title", "description": "Source text", "tags": ["AI"]}
        status, _, _ = evaluate_autonomous_policy(settings, decision, before, proposed)
        self.assertEqual(status, "no_change")

    def test_field_labelled_quoted_evidence_still_requires_exact_live_excerpt(self):
        candidate = {
            "diagnosis": "packaging",
            "decision": "auto_publish",
            "confidence": 0.60,
            "impressions": 80,
            "ctr_percent": 0.0,
            "reasons": ["Thumbnail CTR is 0.00% with 80 impressions."],
            "current_metadata": {
                "title": "Original video title #Shorts",
                "description": "Detailed source description.",
                "tags": ["AI", "Tutorial"],
            },
            "factual_evidence": 'title:"Original video title #Shorts"',
            "fields_to_modify": ["title"],
        }
        before = {"title": "Original video title #Shorts", "description": "Detailed source description.", "tags": ["AI", "Tutorial"]}
        proposed = {"title": "Improved video title #Shorts", "description": "Detailed source description.", "tags": ["AI", "Tutorial"]}
        ok, reason = _deterministic_precheck(candidate, before, proposed, 0.60)
        self.assertTrue(ok, reason)

        candidate["factual_evidence"] = 'title:"Invented source wording"'
        ok, reason = _deterministic_precheck(candidate, before, proposed, 0.60)
        self.assertFalse(ok)
        self.assertIn("exact quote", reason)


if __name__ == "__main__":
    unittest.main()
