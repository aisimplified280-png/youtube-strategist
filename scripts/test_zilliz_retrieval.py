"""Manual English/Telugu semantic-retrieval smoke test for the owner channel."""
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
from metadata_snapshot_worker import resolve_channel_owner
from worker import _cipher

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("youtube-rag-retrieval-smoke")


def main() -> None:
    store = SupabasePersistentStore.worker_client(
        os.environ["SUPABASE_URL"],
        os.environ["SUPABASE_SERVICE_ROLE_KEY"],
    )
    cipher = _cipher(os.environ["YOUTUBE_STRATEGIST_STATE_SECRET"])
    owner_key, _youtube = resolve_channel_owner(store, cipher, connector.CHANNEL_ID)

    queries = [
        ("english", os.getenv("RAG_TEST_QUERY_EN", "AI tools and tutorials for students")),
        ("telugu", os.getenv("RAG_TEST_QUERY_TE", "విద్యార్థుల కోసం AI tools మరియు tutorials")),
    ]
    report = {
        "status": "success",
        "collection": "youtube_channel_knowledge",
        "owner_filter_applied": True,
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
        raise RuntimeError("No owner-scoped video metadata was returned by either retrieval smoke query.")
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log.error("Zilliz retrieval smoke test failed (%s): %s", type(exc).__name__, str(exc)[:240])
        raise
