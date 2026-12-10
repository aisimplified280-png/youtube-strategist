"""Tests for policy-bounded YouTube metadata RAG preparation and embeddings."""
import unittest
from unittest.mock import Mock

from core.rag_embeddings import EMBEDDING_DIMENSION, embed_passages, embed_query
from core.youtube_metadata_rag import (
    embed_metadata_rows,
    prepare_video_metadata,
)
from scripts.ingest_channel_metadata_to_zilliz import _safe_video_limit, MAX_INDEX_VIDEOS


OWNER_KEY = "a" * 64
VIDEO = {
    "video_id": "abcdefghijk",
    "title": "Build an AI assistant with free tools",
    "description": "A practical guide to building an AI assistant.",
    "tags": ["AI", "Python", "Free tools"],
    "category_id": "27",
    "published_at": "2026-01-01T00:00:00Z",
}


class FakeEmbedder:
    def __init__(self):
        self.received = []

    def embed(self, texts, batch_size=8):
        self.received.extend(list(texts))
        for _ in self.received[-len(texts):]:
            yield [0.0] * EMBEDDING_DIMENSION


class MetadataRagTests(unittest.TestCase):
    def test_rag_ingestion_limit_covers_full_channel_not_25_video_pilot(self):
        self.assertEqual(_safe_video_limit(MAX_INDEX_VIDEOS), MAX_INDEX_VIDEOS)
        self.assertEqual(_safe_video_limit(323), 323)
        self.assertEqual(_safe_video_limit(MAX_INDEX_VIDEOS + 1), MAX_INDEX_VIDEOS)
        self.assertEqual(MAX_INDEX_VIDEOS, 2000)

    def test_prepares_owner_scoped_metadata_only(self):
        rows = prepare_video_metadata(
            VIDEO, owner_key=OWNER_KEY, refreshed_at="2026-12-08T00:00:00Z"
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["source_type"], "youtube_video_metadata")
        self.assertEqual(row["source_id"], "abcdefghijk")
        self.assertEqual(row["owner_key"], OWNER_KEY)
        self.assertIn("Video title:", row["text"])
        self.assertIn("Free tools", row["text"])
        self.assertNotIn("transcript", row)
        self.assertNotIn("views", row)
        self.assertNotIn("ctr", row)
        self.assertNotIn("analytics", row)
        self.assertNotIn("comments", row)

    def test_long_description_splits_into_stable_chunk_ids(self):
        long_video = {**VIDEO, "description": "Useful creator education. " * 300}
        first = prepare_video_metadata(
            long_video, owner_key=OWNER_KEY, refreshed_at="2026-12-08T00:00:00Z"
        )
        second = prepare_video_metadata(
            long_video, owner_key=OWNER_KEY, refreshed_at="2026-12-09T00:00:00Z"
        )
        self.assertGreater(len(first), 1)
        self.assertEqual([r["chunk_id"] for r in first], [r["chunk_id"] for r in second])
        self.assertEqual(first[0]["content_hash"], second[0]["content_hash"])

    def test_content_hash_changes_when_metadata_changes(self):
        before = prepare_video_metadata(
            VIDEO, owner_key=OWNER_KEY, refreshed_at="2026-12-08T00:00:00Z"
        )
        after = prepare_video_metadata(
            {**VIDEO, "description": "A changed description."},
            owner_key=OWNER_KEY,
            refreshed_at="2026-12-08T00:00:00Z",
        )
        self.assertNotEqual(before[0]["content_hash"], after[0]["content_hash"])

    def test_chunk_primary_keys_are_isolated_between_owners(self):
        other_owner = "b" * 64
        first = prepare_video_metadata(
            VIDEO, owner_key=OWNER_KEY, refreshed_at="2026-12-08T00:00:00Z"
        )
        second = prepare_video_metadata(
            VIDEO, owner_key=other_owner, refreshed_at="2026-12-08T00:00:00Z"
        )
        self.assertNotEqual(first[0]["chunk_id"], second[0]["chunk_id"])
        self.assertTrue(first[0]["chunk_id"].startswith(OWNER_KEY + ":"))
        self.assertTrue(second[0]["chunk_id"].startswith(other_owner + ":"))
        self.assertLessEqual(len(first[0]["chunk_id"]), 128)

    def test_invalid_video_id_rejected(self):
        with self.assertRaises(ValueError):
            prepare_video_metadata(
                {**VIDEO, "video_id": "not-a-video!"},
                owner_key=OWNER_KEY,
                refreshed_at="2026-12-08T00:00:00Z",
            )

    def test_invalid_owner_scope_rejected(self):
        with self.assertRaises(ValueError):
            prepare_video_metadata(VIDEO, owner_key="raw-google-id", refreshed_at="now")

    def test_embed_passages_uses_passage_prefix_and_checks_dimension(self):
        embedder = FakeEmbedder()
        vectors = embed_passages(["title and description"], model=embedder)
        self.assertEqual(len(vectors), 1)
        self.assertEqual(len(vectors[0]), EMBEDDING_DIMENSION)
        self.assertEqual(embedder.received, ["passage: title and description"])

    def test_embed_query_uses_query_prefix(self):
        embedder = FakeEmbedder()
        vector = embed_query("Videos about Python for beginners", model=embedder)
        self.assertEqual(len(vector), EMBEDDING_DIMENSION)
        self.assertEqual(embedder.received, ["query: Videos about Python for beginners"])

    def test_empty_embedding_inputs_rejected(self):
        with self.assertRaises(ValueError):
            embed_passages([""], model=FakeEmbedder())
        with self.assertRaises(ValueError):
            embed_query("   ", model=FakeEmbedder())

    def test_embedding_attaches_vector_without_mutating_source(self):
        rows = prepare_video_metadata(
            VIDEO, owner_key=OWNER_KEY, refreshed_at="2026-12-08T00:00:00Z"
        )
        enriched = embed_metadata_rows(rows, embedder=FakeEmbedder())
        self.assertIn("embedding", enriched[0])
        self.assertNotIn("embedding", rows[0])


if __name__ == "__main__":
    unittest.main()
