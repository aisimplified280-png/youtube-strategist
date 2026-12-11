"""Tests for owner-scoped Zilliz semantic retrieval and context attribution."""
import unittest
from collections import UserDict
from unittest.mock import Mock

from core.rag_embeddings import EMBEDDING_DIMENSION
from core.zilliz_retrieval import (
    ZillizRetrievalError,
    format_metadata_context,
    search_video_metadata,
)

OWNER = "a" * 64
OTHER_OWNER = "b" * 64


class FakeEmbedder:
    def __init__(self):
        self.received = []

    def embed(self, texts, batch_size=8):
        self.received.extend(list(texts))
        for _ in texts:
            yield [0.01] * EMBEDDING_DIMENSION


class FakeClient:
    def __init__(self, hits=None, exists=True):
        self.hits = hits or []
        self.exists = exists
        self.loaded = []
        self.search_calls = []

    def has_collection(self, collection_name):
        return self.exists

    def load_collection(self, collection_name):
        self.loaded.append(collection_name)

    def search(self, **kwargs):
        self.search_calls.append(kwargs)
        return [self.hits]

    def close(self):
        pass


def hit(owner=OWNER, *, chunk_id=f"{OWNER}:abcdefghijk:metadata:000", source_type="youtube_video_metadata"):
    return {
        "id": chunk_id,
        "distance": 0.82,
        "entity": {
            "owner_key": owner,
            "text": "Video title: Python for beginners",
            "source_type": source_type,
            "source_id": "abcdefghijk",
            "source_title": "Python for beginners",
            "source_url": "https://www.youtube.com/watch?v=abcdefghijk",
            "published_at": "2026-01-01T00:00:00Z",
            "category_id": "27",
            "last_refreshed_at": "2026-12-08T00:00:00Z",
            "content_hash": "c" * 64,
            "embedding_model": "intfloat/multilingual-e5-small",
        },
    }


class ZillizRetrievalTests(unittest.TestCase):
    def test_search_requires_verified_hashed_owner(self):
        with self.assertRaises(ValueError):
            search_video_metadata("Python videos", owner_key="raw-user-id", client=FakeClient(), embedder=FakeEmbedder())

    def test_search_requires_query(self):
        with self.assertRaises(ValueError):
            search_video_metadata("  ", owner_key=OWNER, client=FakeClient(), embedder=FakeEmbedder())

    def test_search_filters_by_owner_and_returns_only_matching_owner(self):
        client = FakeClient(hits=[hit(), hit(OTHER_OWNER, chunk_id="different:metadata:000")])
        embedder = FakeEmbedder()
        results = search_video_metadata(
            "Python beginner tutorials",
            owner_key=OWNER,
            top_k=5,
            client=client,
            embedder=embedder,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["source_id"], "abcdefghijk")
        self.assertEqual(client.search_calls[0]["filter"], f'owner_key == "{OWNER}"')
        self.assertEqual(client.search_calls[0]["anns_field"], "embedding")
        self.assertEqual(client.search_calls[0]["limit"], 15)
        self.assertEqual(embedder.received, ["query: Python beginner tutorials"])

    def test_search_returns_unique_source_videos_and_fetches_extra_chunks(self):
        first_chunk = hit()
        duplicate_chunk = hit(chunk_id=f"{OWNER}:abcdefghijk:metadata:001")
        second_video = hit(chunk_id=f"{OWNER}:bcdefghijkl:metadata:000")
        second_video["entity"]["source_id"] = "bcdefghijkl"
        second_video["entity"]["source_title"] = "Another Python tutorial"
        second_video["entity"]["source_url"] = "https://www.youtube.com/watch?v=bcdefghijkl"
        client = FakeClient(hits=[first_chunk, duplicate_chunk, second_video])

        results = search_video_metadata(
            "Python beginner tutorials",
            owner_key=OWNER,
            top_k=2,
            client=client,
            embedder=FakeEmbedder(),
        )

        self.assertEqual([item["source_id"] for item in results], ["abcdefghijk", "bcdefghijkl"])
        self.assertEqual(client.search_calls[0]["limit"], 6)

    def test_search_accepts_pymilvus_mapping_hit_with_chunk_id(self):
        payload = hit()
        pymilvus_hit = UserDict({
            "chunk_id": payload["id"],
            "distance": payload["distance"],
            "entity": UserDict(payload["entity"]),
        })
        results = search_video_metadata(
            "Python beginner tutorials",
            owner_key=OWNER,
            client=FakeClient(hits=[pymilvus_hit]),
            embedder=FakeEmbedder(),
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["chunk_id"], f"{OWNER}:abcdefghijk:metadata:000")
        self.assertEqual(results[0]["source_id"], "abcdefghijk")

    def test_search_rejects_invalid_source_ids_and_uses_canonical_source_url(self):
        invalid = hit()
        invalid["entity"]["source_id"] = "not-a-video"
        invalid["entity"]["source_url"] = "https://evil.example/"
        client = FakeClient(hits=[invalid])
        results = search_video_metadata(
            "Python beginner tutorials", owner_key=OWNER,
            client=client, embedder=FakeEmbedder(),
        )
        self.assertEqual(results, [])

        mismatched_url = hit()
        mismatched_url["entity"]["source_url"] = "https://evil.example/"
        results = search_video_metadata(
            "Python beginner tutorials", owner_key=OWNER,
            client=FakeClient(hits=[mismatched_url]), embedder=FakeEmbedder(),
        )
        self.assertEqual(
            results[0]["source_url"],
            "https://www.youtube.com/watch?v=abcdefghijk",
        )

    def test_search_ignores_non_metadata_records(self):
        client = FakeClient(hits=[hit(source_type="other")])
        results = search_video_metadata("AI tools", owner_key=OWNER, client=client, embedder=FakeEmbedder())
        self.assertEqual(results, [])

    def test_missing_collection_fails_closed(self):
        with self.assertRaises(ZillizRetrievalError):
            search_video_metadata("AI tools", owner_key=OWNER, client=FakeClient(exists=False), embedder=FakeEmbedder())

    def test_top_k_is_bounded(self):
        client = FakeClient(hits=[hit()])
        search_video_metadata("AI", owner_key=OWNER, top_k=100, client=client, embedder=FakeEmbedder())
        self.assertEqual(client.search_calls[0]["limit"], 30)

    def test_context_includes_source_attribution(self):
        rendered = format_metadata_context([{
            **{
                "source_title": "Python for beginners",
                "source_url": "https://www.youtube.com/watch?v=abcdefghijk",
                "text": "A Python introduction.",
                "score": 0.82,
            }
        }])
        self.assertIn("Python for beginners", rendered)
        self.assertIn("https://www.youtube.com/watch?v=abcdefghijk", rendered)
        self.assertIn("0.8200", rendered)

    def test_context_does_not_emit_invalid_source_url(self):
        rendered = format_metadata_context([{
            "source_title": "Test",
            "source_url": "https://evil.example/steal",
            "text": "Example",
            "score": 0.5,
        }])
        self.assertIn("Source: unavailable", rendered)
        self.assertNotIn("evil.example", rendered)


if __name__ == "__main__":
    unittest.main()
