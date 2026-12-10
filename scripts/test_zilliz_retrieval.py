"""Manual English/Telugu semantic-retrieval smoke test with safe index diagnostics."""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from collections.abc import Mapping

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import youtube_analytics_connector as connector
from core.rag_embeddings import embed_query
from core.persistent_store import SupabasePersistentStore
from core.zilliz_retrieval import search_video_metadata
from core.zilliz_vector_store import DEFAULT_COLLECTION, create_zilliz_client
from metadata_snapshot_worker import resolve_channel_owner
from worker import _cipher

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("youtube-rag-retrieval-smoke")


def _probe_owner_index(owner_key: str) -> dict:
    """Check owner-filtered row visibility without logging owner IDs or video metadata."""
    client = create_zilliz_client()
    try:
        if not client.has_collection(collection_name=DEFAULT_COLLECTION):
            return {"collection_exists": False, "owner_scoped_rows": 0}
        client.load_collection(collection_name=DEFAULT_COLLECTION)
        rows = client.query(
            collection_name=DEFAULT_COLLECTION,
            filter=f'owner_key == "{owner_key}"',
            output_fields=["owner_key", "source_type", "source_id"],
            limit=100,
        )
        rows = rows if isinstance(rows, list) else []
        return {
            "collection_exists": True,
            "owner_scoped_rows": len(rows),
            "owner_key_returned_rows": sum(1 for row in rows if row.get("owner_key") == owner_key),
            "metadata_type_rows": sum(
                1 for row in rows if row.get("source_type") == "youtube_video_metadata"
            ),
            "sample_field_names": sorted(rows[0].keys()) if rows else [],
        }
    finally:
        client.close()


def _probe_vector_search(owner_key: str, query: str) -> dict:
    """Inspect raw Milvus response shape while never logging IDs, text, or owner values."""
    client = create_zilliz_client()
    try:
        client.load_collection(collection_name=DEFAULT_COLLECTION)
        response = client.search(
            collection_name=DEFAULT_COLLECTION,
            data=[embed_query(query)],
            anns_field="embedding",
            filter=f'owner_key == "{owner_key}"',
            limit=5,
            output_fields=[
                "owner_key", "text", "source_type", "source_id", "source_title",
                "source_url", "published_at", "category_id", "last_refreshed_at",
                "content_hash", "embedding_model",
            ],
            search_params={"metric_type": "COSINE", "params": {}},
        )
        report = {
            "response_type": type(response).__name__,
            "outer_count": len(response) if isinstance(response, (list, tuple)) else None,
            "outer_is_list": isinstance(response, list),
        }
        batches = response if isinstance(response, (list, tuple)) else []
        first_batch = batches[0] if batches else None
        report["first_batch_type"] = type(first_batch).__name__ if first_batch is not None else None
        report["first_batch_count"] = (
            len(first_batch) if isinstance(first_batch, (list, tuple)) else None
        )
        hits = first_batch if isinstance(first_batch, (list, tuple)) else []
        report["hit_types"] = sorted({type(hit).__name__ for hit in hits})
        first_hit = hits[0] if hits else None
        if isinstance(first_hit, Mapping):
            report["first_hit_keys"] = sorted(str(key) for key in first_hit.keys())
            entity = first_hit.get("entity")
            report["entity_type"] = type(entity).__name__ if entity is not None else None
            report["entity_keys"] = (
                sorted(str(key) for key in entity.keys())
                if isinstance(entity, Mapping) else []
            )
            report["owner_field_matches"] = (
                entity.get("owner_key") == owner_key if isinstance(entity, Mapping) else False
            )
            report["source_type_matches"] = (
                entity.get("source_type") == "youtube_video_metadata"
                if isinstance(entity, Mapping) else False
            )
        else:
            report["first_hit_keys"] = []
            report["entity_type"] = None
            report["entity_keys"] = []
            report["owner_field_matches"] = False
            report["source_type_matches"] = False
        return report
    finally:
        client.close()


def main() -> None:
    store = SupabasePersistentStore.worker_client(
        os.environ["SUPABASE_URL"],
        os.environ["SUPABASE_SERVICE_ROLE_KEY"],
    )
    cipher = _cipher(os.environ["YOUTUBE_STRATEGIST_STATE_SECRET"])
    owner_key, _youtube = resolve_channel_owner(store, cipher, connector.CHANNEL_ID)

    probe = _probe_owner_index(owner_key)
    log.info("Owner-scoped Zilliz index probe: %s", json.dumps(probe, sort_keys=True))

    queries = [
        ("english", os.getenv("RAG_TEST_QUERY_EN", "AI tools and tutorials for students")),
        ("telugu", os.getenv("RAG_TEST_QUERY_TE", "విద్యార్థుల కోసం AI tools మరియు tutorials")),
    ]
    report = {
        "status": "success",
        "collection": DEFAULT_COLLECTION,
        "owner_filter_applied": True,
        "index_probe": probe,
        "queries": [],
    }
    for language, query in queries:
        raw_probe = _probe_vector_search(owner_key, query)
        log.info(
            "Raw vector-search response diagnostics (%s): %s",
            language,
            json.dumps(raw_probe, sort_keys=True),
        )
        matches = search_video_metadata(query, owner_key=owner_key, top_k=5)
        report["queries"].append({
            "language": language,
            "query": query,
            "raw_vector_probe": raw_probe,
            "result_count": len(matches),
            "results": [
                {
                    "title": item["source_title"],
                    "video_id": item["source_id"],
                    "url": item["source_url"],
                    "cosine_score": round(item["score"], 4),
                    "refreshed_at": item["last_refreshed_at"],
                }
                for item in matches
            ],
        })
    missing_languages = [
        item["language"] for item in report["queries"] if item["result_count"] < 1
    ]
    if missing_languages:
        raise RuntimeError(
            "Owner-scoped multilingual retrieval returned no results for: "
            + ", ".join(missing_languages)
            + ". The smoke test requires at least one result for every configured language."
        )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log.error("Zilliz retrieval smoke test failed (%s): %s", type(exc).__name__, str(exc)[:300])
        raise
