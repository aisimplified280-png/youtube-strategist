"""Manual English/Telugu semantic-retrieval smoke test with safe index diagnostics."""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import youtube_analytics_connector as connector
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
        matches = search_video_metadata(query, owner_key=owner_key, top_k=5)
        report["queries"].append({
            "language": language,
            "query": query,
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
    if not any(item["result_count"] for item in report["queries"]):
        raise RuntimeError(
            "No owner-scoped semantic results. See the owner-scoped index probe above "
            "to distinguish missing owner rows from a vector-search/result-shape issue."
        )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log.error("Zilliz retrieval smoke test failed (%s): %s", type(exc).__name__, str(exc)[:300])
        raise
