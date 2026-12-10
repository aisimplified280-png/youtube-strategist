"""Owner-authorized YouTube metadata ingestion into Zilliz.

Pilot scope: latest 25 owner-channel videos by default. Uses the existing
encrypted Supabase OAuth grant. No transcripts, comments, analytics or
derived performance metrics are downloaded or indexed.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import youtube_analytics_connector as connector
from core.persistent_store import SupabasePersistentStore
from core.rag_embeddings import EMBEDDING_MODEL_NAME
from core.youtube_metadata_rag import embed_metadata_rows, prepare_video_metadata
from core.zilliz_vector_store import (
    DEFAULT_COLLECTION,
    DEFAULT_VECTOR_DIMENSION,
    COLLECTION_TTL_SECONDS,
    create_zilliz_client,
    ensure_knowledge_collection,
)
from metadata_snapshot_worker import resolve_channel_owner
from worker import _cipher

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("youtube-metadata-rag-ingestion")
MAX_CATALOGUE_ITEMS = 10000
# At most eight 1,400-character chunks per 9,000-character description;
# keep the owner's full chunk inventory within Milvus' bounded query limit.
MAX_INDEX_VIDEOS = 2000
QUERY_LIMIT = 16384


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _safe_video_limit(value: int) -> int:
    """Bound the full-catalogue refresh to the safe owner-inventory capacity."""
    return max(1, min(int(value), MAX_INDEX_VIDEOS))


def _list_upload_ids(youtube) -> tuple[list[str], bool]:
    """Read the full owner uploads playlist, with a hard cap and completeness flag."""
    response = youtube.channels().list(
        part="contentDetails",
        id=connector.CHANNEL_ID,
    ).execute()
    items = response.get("items") or []
    if not items or items[0].get("id") != connector.CHANNEL_ID:
        raise RuntimeError("The verified YouTube owner channel could not be revalidated.")

    playlist_id = (
        (items[0].get("contentDetails") or {})
        .get("relatedPlaylists", {})
        .get("uploads")
    )
    if not playlist_id:
        raise RuntimeError("YouTube did not return the owner's uploads playlist.")

    video_ids: list[str] = []
    page_token = None
    while len(video_ids) < MAX_CATALOGUE_ITEMS:
        page = youtube.playlistItems().list(
            part="contentDetails",
            playlistId=playlist_id,
            maxResults=50,
            pageToken=page_token,
        ).execute()
        for item in page.get("items") or []:
            video_id = str((item.get("contentDetails") or {}).get("videoId") or "")
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
                video_ids.append(video_id)
        page_token = page.get("nextPageToken")
        if not page_token:
            return list(dict.fromkeys(video_ids)), True
    # Do not prune any older vector documents when the inventory scan was capped.
    return list(dict.fromkeys(video_ids[:MAX_CATALOGUE_ITEMS])), False


def _fetch_video_metadata(youtube, video_ids: list[str]) -> list[dict]:
    rows = []
    for offset in range(0, len(video_ids), 50):
        response = youtube.videos().list(
            part="snippet",
            id=",".join(video_ids[offset:offset + 50]),
        ).execute()
        for item in response.get("items") or []:
            snippet = item.get("snippet") or {}
            video_id = str(item.get("id") or "")
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) and snippet.get("channelId") == connector.CHANNEL_ID:
                rows.append({
                    "video_id": video_id,
                    "title": snippet.get("title") or "",
                    "description": snippet.get("description") or "",
                    "tags": snippet.get("tags") or [],
                    "category_id": snippet.get("categoryId") or "",
                    "published_at": snippet.get("publishedAt") or "",
                })
    return rows


def _query_owner_chunks(client, owner_key: str) -> list[dict]:
    # owner_key is a SHA-256 hex digest, so it is safe to place in this
    # expression; no raw Google subject identifier is stored in Zilliz.
    return client.query(
        collection_name=DEFAULT_COLLECTION,
        filter=f'owner_key == "{owner_key}"',
        output_fields=["chunk_id", "source_id"],
        limit=QUERY_LIMIT,
    )


def ingest(*, max_videos: int = MAX_INDEX_VIDEOS) -> dict:
    started = time.monotonic()
    safe_limit = _safe_video_limit(max_videos)
    store = SupabasePersistentStore.worker_client(
        os.environ["SUPABASE_URL"],
        os.environ["SUPABASE_SERVICE_ROLE_KEY"],
    )
    cipher = _cipher(os.environ["YOUTUBE_STRATEGIST_STATE_SECRET"])

    # This checks all stored grants and proceeds only if exactly one active
    # OAuth grant verifies ownership of the configured channel.
    owner_key, youtube = resolve_channel_owner(store, cipher, connector.CHANNEL_ID)
    all_video_ids, catalogue_complete = _list_upload_ids(youtube)
    if len(all_video_ids) > safe_limit:
        raise RuntimeError(
            f"RAG refresh is all-or-nothing: the owner catalogue has {len(all_video_ids)} "
            f"videos but the configured safe limit is {safe_limit}. Increase RAG_MAX_VIDEOS "
            f"(maximum {MAX_INDEX_VIDEOS}) before retrying; no partial index was written."
        )
    videos = _fetch_video_metadata(youtube, all_video_ids)
    refreshed_at = _utc_now()

    prepared_rows = []
    for video in videos:
        try:
            prepared_rows.extend(
                prepare_video_metadata(video, owner_key=owner_key, refreshed_at=refreshed_at)
            )
        except (TypeError, ValueError) as exc:
            log.warning("Skipping one video metadata record: %s", str(exc)[:180])

    embedded_rows = embed_metadata_rows(prepared_rows)

    client = create_zilliz_client()
    try:
        collection = ensure_knowledge_collection(
            client,
            collection_name=DEFAULT_COLLECTION,
            dimension=DEFAULT_VECTOR_DIMENSION,
        )
        client.load_collection(collection_name=DEFAULT_COLLECTION)
        existing = _query_owner_chunks(client, owner_key)
        desired_ids = {str(row["chunk_id"]) for row in embedded_rows}
        ingested_video_ids = {str(row["video_id"]) for row in videos}

        # Upsert first, then remove stale chunk IDs for the same videos. A
        # temporary write failure therefore does not delete a previous valid copy.
        upserted = 0
        for offset in range(0, len(embedded_rows), 100):
            batch = embedded_rows[offset:offset + 100]
            if batch:
                client.upsert(collection_name=DEFAULT_COLLECTION, data=batch)
                upserted += len(batch)

        obsolete_ids = []
        for row in existing:
            chunk_id = str(row.get("chunk_id") or "")
            source_id = str(row.get("source_id") or "")
            if not chunk_id:
                continue
            if source_id in ingested_video_ids and chunk_id not in desired_ids:
                obsolete_ids.append(chunk_id)
            elif catalogue_complete and source_id and source_id not in set(all_video_ids):
                obsolete_ids.append(chunk_id)
        # Deduplicate defensively before a batch delete.
        obsolete_ids = list(dict.fromkeys(obsolete_ids))
        deleted = 0
        for offset in range(0, len(obsolete_ids), 500):
            batch = obsolete_ids[offset:offset + 500]
            if batch:
                result = client.delete(collection_name=DEFAULT_COLLECTION, ids=batch)
                deleted += int(result.get("delete_count", len(batch))) if isinstance(result, dict) else len(batch)

        # Explicitly ensure only this owner's current indexed video set is
        # reported. RAG remains disabled in production features at this phase.
        return {
            "status": "success",
            "connected": True,
            "collection": DEFAULT_COLLECTION,
            "collection_created": collection["created"],
            "collection_ttl_seconds": collection["ttl_seconds"],
            "embedding_model": EMBEDDING_MODEL_NAME,
            "embedding_dimension": DEFAULT_VECTOR_DIMENSION,
            "catalogue_video_ids_scanned": len(all_video_ids),
            "catalogue_scan_complete": catalogue_complete,
            "video_limit": safe_limit,
            "videos_with_metadata": len(videos),
            "chunks_prepared": len(prepared_rows),
            "chunks_upserted": upserted,
            "stale_chunks_deleted": deleted,
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "note": "Full owner-catalogue metadata refresh. No transcripts, comments, analytics or derived metrics were ingested.",
        }
    finally:
        client.close()


def main() -> None:
    raw_limit = os.getenv("RAG_MAX_VIDEOS", str(MAX_INDEX_VIDEOS))
    try:
        max_videos = int(raw_limit)
    except (TypeError, ValueError):
        max_videos = MAX_INDEX_VIDEOS
    try:
        result = ingest(max_videos=max_videos)
    except Exception as exc:
        # Never print connection tokens, OAuth payloads or raw API responses.
        log.error("RAG metadata ingestion failed (%s): %s", type(exc).__name__, str(exc)[:300])
        raise
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
