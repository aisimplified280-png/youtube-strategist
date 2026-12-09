"""Optional, fail-open retrieval of related channel metadata for strategy prompts.

This module is deliberately read-only. It never writes to Supabase, Zilliz, or YouTube.
The feature is disabled unless STRATEGY_ZILLIZ_RAG_ENABLED is explicitly enabled.
"""
from __future__ import annotations

import os
from typing import Any, Callable

TRUTHY = {"1", "true", "yes", "on", "enabled"}
MAX_QUERY_TITLES = 5
MAX_QUERY_TITLE_CHARS = 180
MAX_RETRIEVAL_HITS = 10
MAX_SOURCE_VIDEOS = 3
MAX_CONTEXT_CHARS = 4200


def strategy_rag_enabled(value: Any = None) -> bool:
    """Return whether optional strategy RAG is enabled; default is always off."""
    raw = os.getenv("STRATEGY_ZILLIZ_RAG_ENABLED", "false") if value is None else value
    return str(raw or "").strip().lower() in TRUTHY


def build_strategy_retrieval_query(snapshot: dict) -> str:
    """Build a small topical query using titles only (never analytics values)."""
    if not isinstance(snapshot, dict):
        return ""

    titles = []
    seen = set()
    sources = (
        snapshot.get("opportunities") or [],
        snapshot.get("top_videos_by_subscriber_conversion") or [],
        snapshot.get("top_videos_by_views") or [],
        snapshot.get("unscored_short_duration_uploads") or [],
    )
    for rows in sources:
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            metadata = row.get("current_metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            title = str(row.get("title") or metadata.get("title") or "")
            title = " ".join(title.replace("\x00", " ").split())[:MAX_QUERY_TITLE_CHARS]
            key = title.casefold()
            if not title or key in seen:
                continue
            seen.add(key)
            titles.append(title)
            if len(titles) >= MAX_QUERY_TITLES:
                break
        if len(titles) >= MAX_QUERY_TITLES:
            break

    if not titles:
        return ""
    return (
        "Find related topics and prior coverage in this channel's own videos. "
        "Current planning topics: " + " | ".join(titles)
    )[:1800]


def retrieve_strategy_metadata_context(
    snapshot: dict,
    *,
    owner_key: str,
    enabled: Any = None,
    search_fn: Callable[..., list[dict]] | None = None,
    formatter: Callable[..., str] | None = None,
) -> dict:
    """Return bounded, source-attributed metadata context without blocking strategy runs.

    The caller must supply the verified owner key returned by resolve_channel_owner.
    Owner filtering and returned-hit validation remain enforced by core.zilliz_retrieval.
    """
    is_enabled = strategy_rag_enabled(enabled)
    if not is_enabled:
        return {
            "enabled": False,
            "status": "disabled",
            "context": "",
            "source_count": 0,
            "error_type": None,
        }

    query = build_strategy_retrieval_query(snapshot)
    if not query:
        return {
            "enabled": True,
            "status": "no_query",
            "context": "",
            "source_count": 0,
            "error_type": None,
        }

    try:
        if search_fn is None or formatter is None:
            # Keep Zilliz/PyMilvus/FastEmbed imports off the default-disabled path.
            from core.zilliz_retrieval import (
                format_metadata_context,
                search_video_metadata,
            )
            search_fn = search_fn or search_video_metadata
            formatter = formatter or format_metadata_context

        hits = search_fn(
            query,
            owner_key=owner_key,
            top_k=MAX_RETRIEVAL_HITS,
        )

        # Multiple text chunks can belong to one upload. Keep only the highest-ranked
        # chunk per source video so a single long video cannot dominate the context.
        unique_sources = []
        seen_source_ids = set()
        for item in hits or []:
            if not isinstance(item, dict):
                continue
            source_id = str(item.get("source_id") or "").strip()
            if not source_id or source_id in seen_source_ids:
                continue
            if item.get("source_type") not in (None, "youtube_video_metadata"):
                continue
            seen_source_ids.add(source_id)
            unique_sources.append(item)
            if len(unique_sources) >= MAX_SOURCE_VIDEOS:
                break

        if not unique_sources:
            return {
                "enabled": True,
                "status": "no_results",
                "context": "",
                "source_count": 0,
                "error_type": None,
            }

        context = str(formatter(unique_sources, max_chunks=MAX_SOURCE_VIDEOS) or "")
        context = context[:MAX_CONTEXT_CHARS]
        if not context.strip():
            return {
                "enabled": True,
                "status": "no_results",
                "context": "",
                "source_count": 0,
                "error_type": None,
            }
        return {
            "enabled": True,
            "status": "retrieved",
            "context": context,
            "source_count": len(unique_sources),
            "error_type": None,
        }
    except Exception as exc:
        # RAG is supplemental; an unavailable/suspended free cluster must not stop
        # ordinary deterministic evidence collection or strategy generation.
        return {
            "enabled": True,
            "status": "unavailable",
            "context": "",
            "source_count": 0,
            "error_type": type(exc).__name__,
        }
