"""Regression guard for the strategy worker's owner-scoped learning loop."""

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "channel_strategy_worker.py").read_text(encoding="utf-8")
RUNNER = SOURCE.split("def run_strategy_agent(", 1)[1].split("\ndef main(", 1)[0]


class StrategyWorkerOwnerScopeTests(unittest.TestCase):
    def test_verified_owner_is_bound_before_learning_queries(self):
        bind = RUNNER.index("store.owner_key = owner_key")
        gate = RUNNER.index("derived_metrics_allowed = is_derived_metrics_allowed()")
        evaluation = RUNNER.index("record_channel_evaluations(")
        feedback = RUNNER.index("format_learning_feedback_for_prompt(")
        self.assertLess(bind, gate)
        self.assertLess(gate, evaluation)
        self.assertLess(bind, feedback)

    def test_disabled_approval_uses_raw_metrics_only_prompt_snapshot(self):
        self.assertIn("raw_metrics_only_strategy_snapshot(snapshot)", RUNNER)
        self.assertIn("prompt_snapshot, gemini_key", RUNNER)
        self.assertIn('strategy_report["growth_actions"] = []', RUNNER)
        self.assertIn('proposal["decision"] = "review"', RUNNER)
        self.assertIn('proposal["auto_publish"] = False', RUNNER)


if __name__ == "__main__":
    unittest.main()
