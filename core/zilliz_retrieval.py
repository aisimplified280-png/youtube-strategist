"""Owner-scoped semantic retrieval over the Zilliz YouTube metadata index."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from core.rag_embeddings import embed_query
from core.zilliz_vector_store import DEFAULT_COLLECTION, create_zilliz_client

OWNER_KEY_PATTERN = re.compile(r"^[a-f0-9]{64}$")
RESULT_FIELDS = [
    "owner_key",
    "text",
    "source_type",
    "source_id",
    "source_title",
    "source_url",
    "published_at",
    "category_id",
    "last_refreshed_at",
    "content_hash",
    "embedding_model",
]


class ZillizRetrievalError(RuntimeError):
    """Raised when a safe metadata retrieval cannot be completed."""


def _validate_owner_key(owner_key: str) -> str:
    value = str(owner_key or "").strip()
    if not OWNER_KEY_PATTERN.fullmatch(value):
        raise ValueError("Retrieval requires the verified SHA-256 owner key.")
    return value


def search_video_metadata(
    query: str,
    *,
    owner_key: str,
    top_k: int = 5,
    client: Any = None,
    embedder: Any = None,
    collection_name: str = DEFAULT_COLLECTION,
) -> list[dict]:
    """Search metadata chunks for one verified owner; fail closed on scope mismatch.

    The owner key is mandatory and enforced in both the vector filter and
    returned-entity validation. No unscoped/global search is exposed.
    """
    owner = _validate_owner_key(owner_key)
    cleaned_query = str(query or "").strip()
    if not cleaned_query:
        raise ValueError("A non-empty retrieval query is required.")
    if len(cleaned_query) > 2000:
        raise ValueError("Retrieval queries are limited to 2,000 characters.")
    limit = max(1, min(int(top_k), 10))
    # Search beyond top_k because long descriptions can contribute several
    # high-scoring chunks from the same upload. Return unique source videos.
    search_limit = min(30, limit * 3)
    name = str(collection_name or "").strip()
    if not name:
        raise ValueError("A collection name is required.")

    query_vector = embed_query(cleaned_query, model=embedder)
    owns_client = client is None
    active_client = client or create_zilliz_client()
    try:
        if not active_client.has_collection(collection_name=name):
            raise ZillizRetrievalError(
                f"Zilliz collection '{name}' does not exist. Run the metadata ingestion first."
            )
        active_client.load_collection(collection_name=name)
        # owner is restricted to lowercase hex above; no user-controlled syntax
        # can be injected into this Milvus filter.
        owner_filter = f'owner_key == "{owner}"'
        response = active_client.search(
            collection_name=name,
            data=[query_vector],
            anns_field="embedding",
            filter=owner_filter,
            limit=search_limit,
            output_fields=RESULT_FIELDS,
            search_params={"metric_type": "COSINE", "params": {}},
        )
    except ZillizRetrievalError:
        raise
    except Exception as exc:
        raise ZillizRetrievalError(
            f"Zilliz metadata retrieval failed ({type(exc).__name__})."
        ) from exc
    finally:
        if owns_client:
            try:
                active_client.close()
            except Exception:
                pass

    hits = response[0] if isinstance(response, (list, tuple)) and response else []
    results = []
    seen_chunk_ids = set()
    seen_source_ids = set()
    for hit in hits:
        # PyMilvus returns Hit objects that implement Mapping but are not dicts.
        if not isinstance(hit, Mapping):
            continue
        entity = hit.get("entity") or {}
        if not isinstance(entity, Mapping):
            continue
        # Defense in depth: never return cross-owner hits even if a server/filter
        # response is unexpectedly malformed.
        if entity.get("owner_key") != owner:
            continue
        if entity.get("source_type") != "youtube_video_metadata":
            continue
        source_id = str(entity.get("source_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", source_id):
            continue
        # Multiple chunks from one upload should not consume multiple result
        # slots. Search requests extra chunks above, then keep the best hit.
        if source_id in seen_source_ids:
            continue
        # Reconstruct the canonical YouTube URL from the validated source ID;
        # do not trust a URL field returned by the vector store for attribution.
        source_url = f"https://www.youtube.com/watch?v={source_id}"
        # The current PyMilvus Hit mapping exposes the primary key as chunk_id;
        # retain id as a compatibility fallback for dict-shaped/test responses.
        chunk_id = str(hit.get("chunk_id") or hit.get("id") or getattr(hit, "id", "") or "")
        expected_chunk_prefix = f"{owner}:{source_id}:metadata:"
        if (
            not chunk_id.startswith(expected_chunk_prefix)
            or chunk_id in seen_chunk_ids
        ):
            continue
        seen_chunk_ids.add(chunk_id)
        seen_source_ids.add(source_id)
        results.append({
            "chunk_id": chunk_id,
            "score": float(hit.get("distance") or 0.0),
            "text": str(entity.get("text") or "")[:8000],
            "source_type": "youtube_video_metadata",
            "source_id": source_id,
            "source_title": str(entity.get("source_title") or ""),
            "source_url": source_url,
            "published_at": str(entity.get("published_at") or ""),
            "category_id": str(entity.get("category_id") or ""),
            "last_refreshed_at": str(entity.get("last_refreshed_at") or ""),
            "content_hash": str(entity.get("content_hash") or ""),
            "embedding_model": str(entity.get("embedding_model") or ""),
        })
    return results


def format_metadata_context(results: list[dict], *, max_chunks: int = 4) -> str:
    """Format a small, source-attributed evidence block for a future AI prompt."""
    safe_limit = max(0, min(int(max_chunks), 6))
    lines = [
        "Retrieved owner-channel video metadata (use as evidence, not as verified performance data):"
    ]
    for index, item in enumerate(results[:safe_limit], start=1):
        title = str(item.get("source_title") or "Untitled video").replace("\n", " ")[:240]
        url = str(item.get("source_url") or "")
        if not re.fullmatch(r"https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}", url):
            url = ""
        text = str(item.get("text") or "").replace("\x00", "")[:2200]
        lines.append(
            f"[{index}] {title}\n"
            f"Source: {url or 'unavailable'}\n"
            f"Cosine score: {float(item.get('score') or 0.0):.4f}\n"
            f"Metadata: {text}"
        )
    if len(lines) == 1:
        lines.append("No matching owner-channel metadata was retrieved.")
    return "\n\n".join(lines)
