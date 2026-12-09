"""Tests for optional, owner-scoped Channel Strategist metadata RAG."""
import os
import unittest
from unittest.mock import patch

from core.strategy_rag import (
    build_strategy_retrieval_query,
    retrieve_strategy_metadata_context,
    strategy_rag_enabled,
)


class StrategyRagTests(unittest.TestCase):
    def test_feature_flag_defaults_to_disabled(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(strategy_rag_enabled())
            called = []
            result = retrieve_strategy_metadata_context(
                {"opportunities": [{"title": "AI assistants"}]},
                owner_key="a" * 64,
                search_fn=lambda *args, **kwargs: called.append(True) or [],
                formatter=lambda *args, **kwargs: "",
            )
        self.assertEqual(result["status"], "disabled")
        self.assertEqual(called, [])

    def test_feature_flag_accepts_explicit_true_values(self):
        for value in ("1", "true", "yes", "on", "enabled"):
            self.assertTrue(strategy_rag_enabled(value))
        with patch.dict(os.environ, {"STRATEGY_ZILLIZ_RAG_ENABLED": "false"}):
            for value in (None, "", "false", "0", "off"):
                self.assertFalse(strategy_rag_enabled(value))

    def test_query_uses_distinct_titles_without_analytics_values(self):
        snapshot = {
            "opportunities": [
                {"title": "  AI Job Search Assistant  ", "views": 999999, "ctr": 99.9},
                {"current_metadata": {"title": "AI Job Search Assistant"}},
                {"title": "Python Automation with AI", "views": 123456},
            ],
            "top_videos_by_views": [{"title": "Gemini Studio Tutorial"}],
        }
        query = build_strategy_retrieval_query(snapshot)
        self.assertIn("AI Job Search Assistant", query)
        self.assertIn("Python Automation with AI", query)
        self.assertIn("Gemini Studio Tutorial", query)
        self.assertNotIn("999999", query)
        self.assertNotIn("99.9", query)
        self.assertEqual(query.count("AI Job Search Assistant"), 1)

    def test_retrieval_deduplicates_chunks_by_source_video(self):
        hits = [
            {"source_id": "video-a", "source_type": "youtube_video_metadata", "text": "chunk 1"},
            {"source_id": "video-a", "source_type": "youtube_video_metadata", "text": "chunk 2"},
            {"source_id": "video-b", "source_type": "youtube_video_metadata", "text": "chunk 3"},
            {"source_id": "video-c", "source_type": "youtube_video_metadata", "text": "chunk 4"},
            {"source_id": "video-d", "source_type": "youtube_video_metadata", "text": "chunk 5"},
        ]
        captured = {}

        def search(query, *, owner_key, top_k):
            captured.update({"query": query, "owner_key": owner_key, "top_k": top_k})
            return hits

        def format_context(rows, *, max_chunks):
            captured["source_ids"] = [row["source_id"] for row in rows]
            return "source-attributed metadata context"

        result = retrieve_strategy_metadata_context(
            {"opportunities": [{"title": "AI tools"}]},
            owner_key="a" * 64,
            enabled=True,
            search_fn=search,
            formatter=format_context,
        )
        self.assertEqual(result["status"], "retrieved")
        self.assertEqual(result["source_count"], 3)
        self.assertEqual(captured["source_ids"], ["video-a", "video-b", "video-c"])
        self.assertEqual(captured["owner_key"], "a" * 64)
        self.assertEqual(captured["top_k"], 10)
        self.assertEqual(result["context"], "source-attributed metadata context")

    def test_retrieval_filters_unexpected_source_types(self):
        def search(*args, **kwargs):
            return [{"source_id": "other", "source_type": "comments"}]

        result = retrieve_strategy_metadata_context(
            {"opportunities": [{"title": "AI tools"}]},
            owner_key="a" * 64,
            enabled=True,
            search_fn=search,
            formatter=lambda rows, **kwargs: "should not be used",
        )
        self.assertEqual(result["status"], "no_results")
        self.assertEqual(result["context"], "")

    def test_retrieval_failure_is_non_blocking_and_does_not_leak_error_text(self):
        def search(*args, **kwargs):
            raise RuntimeError("sensitive details must not be returned")

        result = retrieve_strategy_metadata_context(
            {"opportunities": [{"title": "AI tools"}]},
            owner_key="a" * 64,
            enabled=True,
            search_fn=search,
            formatter=lambda *args, **kwargs: "",
        )
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["error_type"], "RuntimeError")
        self.assertEqual(result["context"], "")
        self.assertNotIn("sensitive", str(result))


class StrategyPromptRagEvidenceTests(unittest.TestCase):
    def test_related_metadata_is_bounded_and_explicitly_supplemental(self):
        from core.channel_strategy_agent import (
            _build_compact_strategy_evidence,
            _strategy_prompt_instructions,
        )

        evidence = _build_compact_strategy_evidence(
            {"rag_metadata_context": "R" * 100},
            opportunity_count=1,
            unscored_count=0,
            description_chars=40,
            trend_count=0,
            rag_chars=12,
        )
        self.assertEqual(evidence["related_channel_metadata"], "R" * 12)

        instructions = _strategy_prompt_instructions(
            cadence="daily",
            min_confidence_auto_publish=0.75,
            learning_feedback="",
            provider="ranked",
            include_rag_context=True,
        )
        self.assertIn("supplemental", instructions.lower())
        self.assertIn("not performance evidence", instructions.lower())
        self.assertIn("authorize candidates", instructions.lower())
        self.assertIn("create metadata_candidates", instructions.lower())


if __name__ == "__main__":
    unittest.main()
