"""Policy-bounded YouTube metadata document preparation for RAG."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

from core.rag_embeddings import EMBEDDING_MODEL_NAME, embed_passages

CHUNK_CHARS = 1400
CHUNK_OVERLAP = 160
MAX_DESCRIPTION_CHARS = 9000


def _clean(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def _video_id(video: dict) -> str:
    value = _clean(video.get("video_id") or video.get("id"))
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", value):
        raise ValueError("A valid 11-character owner-channel video ID is required.")
    return value


def _split_description(value: str) -> list[str]:
    text = _clean(value)[:MAX_DESCRIPTION_CHARS]
    if not text:
        return [""]
    chunks = []
    start = 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):
            boundary = text.rfind(" ", start, end)
            if boundary > start + CHUNK_CHARS // 2:
                end = boundary
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(start + 1, end - CHUNK_OVERLAP)
    return chunks or [""]


def prepare_video_metadata(video: dict, *, owner_key: str, refreshed_at: str) -> list[dict]:
    """Create deterministic chunks containing authorized metadata only.

    Deliberately excludes transcripts, comments, analytics, statistics and
    derived performance scores. YouTube metadata is refreshed and expires
    automatically through the Zilliz collection's 29-day TTL.
    """
    if not isinstance(video, dict):
        raise TypeError("Video metadata must be a dictionary.")
    video_id = _video_id(video)
    title = _clean(video.get("title"))
    description = _clean(video.get("description"))[:MAX_DESCRIPTION_CHARS]
    tags = [_clean(tag) for tag in (video.get("tags") or []) if _clean(tag)][:50]
    category_id = _clean(video.get("category_id") or video.get("categoryId"))
    published_at = _clean(video.get("published_at") or video.get("publishedAt"))

    if not title:
        raise ValueError(f"Video {video_id} has no title; skipping it.")
    if not owner_key or not re.fullmatch(r"[a-f0-9]{64}", str(owner_key)):
        raise ValueError("A SHA-256 hashed owner key is required.")

    source_text = (
        f"Video title: {title}\n"
        f"Published at: {published_at or 'Unavailable'}\n"
        f"Category ID: {category_id or 'Unavailable'}\n"
        f"Tags: {', '.join(tags) if tags else 'None'}\n"
        f"Description: {description or 'No description'}"
    )
    digest = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    description_chunks = _split_description(description)
    rows = []
    for index, description_chunk in enumerate(description_chunks):
        chunk_text = (
            f"Video title: {title}\n"
            f"Published at: {published_at or 'Unavailable'}\n"
            f"Category ID: {category_id or 'Unavailable'}\n"
            f"Tags: {', '.join(tags) if tags else 'None'}\n"
            f"Description excerpt: {description_chunk or 'No description'}"
        )
        rows.append({
            # The collection primary key must be tenant-scoped. A YouTube
            # video can be connected by more than one app owner; a global
            # video-only key would let one owner's upsert overwrite another's.
            "chunk_id": f"{owner_key}:{video_id}:metadata:{index:03d}",
            "text": chunk_text[:8000],
            "source_type": "youtube_video_metadata",
            "source_id": video_id,
            "owner_key": str(owner_key),
            "source_title": title[:500],
            "source_url": f"https://www.youtube.com/watch?v={video_id}",
            "published_at": published_at,
            "category_id": category_id,
            "content_hash": digest,
            "last_refreshed_at": refreshed_at,
            "embedding_model": EMBEDDING_MODEL_NAME,
        })
    return rows


def embed_metadata_rows(rows: list[dict], *, embedder=None) -> list[dict]:
    """Attach normalized dense vectors to prepared metadata chunks."""
    if not rows:
        return []
    texts = [str(row.get("text") or "") for row in rows]
    vectors = embed_passages(texts, model=embedder)
    return [{**row, "embedding": vector} for row, vector in zip(rows, vectors)]
