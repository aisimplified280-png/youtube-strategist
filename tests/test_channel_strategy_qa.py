"""Tests for read-only custom questions in Channel Strategist."""

import json
import unittest
from unittest.mock import patch

from core.channel_strategy_qa import (
    answer_channel_question,
    build_channel_strategy_qa_prompt,
    parse_channel_strategy_qa_response,
)

SNAPSHOT = {
    "metrics_period": {"current_start": "2026-11-10", "current_end": "2026-12-09"},
    "channel_metrics": {"views": 12000, "estimatedMinutesWatched": 8400},
    "traffic_sources": [{"insightTrafficSourceType": "YT_SEARCH", "views": 5000}],
    "traffic_sources_status": "available",
}


class ChannelStrategyQATests(unittest.TestCase):
    def test_prompt_is_grounded_and_omits_unapproved_fields(self):
        prompt = build_channel_strategy_qa_prompt(
            {**SNAPSHOT, "private_token": "do-not-send"},
            "Which traffic source should I improve?",
        )
        self.assertIn("Which traffic source should I improve?", prompt)
        self.assertIn('"views":12000', prompt)
        self.assertNotIn("do-not-send", prompt)
        self.assertIn("not live YouTube data", prompt)
        self.assertIn("advisory only", prompt)

    def test_prompt_rejects_empty_overlong_and_missing_evidence(self):
        with self.assertRaises(ValueError):
            build_channel_strategy_qa_prompt(SNAPSHOT, " ")
        with self.assertRaises(ValueError):
            build_channel_strategy_qa_prompt(SNAPSHOT, "x" * 1601)
        with self.assertRaises(ValueError):
            build_channel_strategy_qa_prompt({}, "How is my channel doing?")

    def test_prompt_carries_only_recent_answered_turns(self):
        history = [
            {"question": "older", "response": {"answer": "older answer"}},
            {"question": "recent one", "response": {"answer": "first recent answer"}},
            {"question": "recent two", "response": {"answer": "latest answer"}},
        ]
        prompt = build_channel_strategy_qa_prompt(SNAPSHOT, "Continue", history=history)
        self.assertNotIn('"older"', prompt)
        self.assertIn('"recent one"', prompt)
        self.assertIn('"recent two"', prompt)

    def test_parser_requires_answer_and_normalizes_recommendations(self):
        payload = {
            "answer": "Search contributes strongly to watch time.",
            "key_findings": [{"finding": "Search", "evidence": "5,000 views"}],
            "recommended_actions": ["Create more search-led tutorials."],
            "data_gaps": ["CTR was not in the saved snapshot."],
            "suggested_followups": ["Which search topics are strongest?"],
        }
        parsed = parse_channel_strategy_qa_response(json.dumps(payload))
        self.assertEqual(parsed["answer"], payload["answer"])
        self.assertEqual(parsed["key_findings"][0]["evidence"], "5,000 views")
        self.assertEqual(parsed["recommended_actions"][0]["action"], "Create more search-led tutorials.")
        with self.assertRaises(ValueError):
            parse_channel_strategy_qa_response('{"key_findings": []}')

    def test_answer_uses_existing_channel_strategy_router(self):
        payload = {
            "answer": "Prioritize the measured search opportunity.",
            "key_findings": [], "recommended_actions": [],
            "data_gaps": [], "suggested_followups": [],
        }
        class FakeRouter:
            def __init__(self, config, task):
                self.task = task
                self.generation = {"max_output_tokens": 2000}
            def generate(self, prompt, *, response_validator=None):
                self.asserted_task = self.task
                raw = json.dumps(payload)
                response_validator(raw)
                return raw, "Gemini", "test-free-model"
        with patch("core.channel_strategy_qa.LLMRouter", FakeRouter):
            result = answer_channel_question(
                snapshot=SNAPSHOT, question="What should I prioritize?",
                secrets={"GEMINI_API_KEY": "test-key"},
            )
        self.assertEqual(result["answer"], payload["answer"])
        self.assertEqual(result["provider"], "Gemini")
        self.assertEqual(result["model"], "test-free-model")


if __name__ == "__main__":
    unittest.main()
