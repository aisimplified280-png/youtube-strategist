"""Optional Zilliz Cloud vector-store connection and collection bootstrap.

This module is deliberately isolated from production workflows. It never reads
credentials from Streamlit, never changes Supabase, and performs no network work
at import time.
"""
from __future__ import annotations

import os
from typing import Any

DEFAULT_COLLECTION = "youtube_channel_knowledge"
DEFAULT_VECTOR_DIMENSION = 384
DEFAULT_TIMEOUT_SECONDS = 10
# Leave a one-day safety margin inside YouTube's 30-calendar-day refresh/delete
# window for other authorized, non-statistical data.
COLLECTION_TTL_SECONDS = 29 * 24 * 60 * 60


class ZillizConfigurationError(RuntimeError):
    """Raised when Zilliz credentials or endpoint configuration are missing."""


def _runtime_value(name: str, explicit: str | None = None) -> str:
    value = explicit if explicit is not None else os.getenv(name, "")
    return str(value or "").strip()


def create_zilliz_client(
    *,
    uri: str | None = None,
    token: str | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    client_class: Any = None,
):
    """Create a Milvus client using server-side credentials only."""
    endpoint = _runtime_value("ZILLIZ_CLOUD_URI", uri)
    credential = _runtime_value("ZILLIZ_CLOUD_TOKEN", token)
    if not endpoint or not credential:
        raise ZillizConfigurationError(
            "Zilliz is not configured. Set ZILLIZ_CLOUD_URI and ZILLIZ_CLOUD_TOKEN."
        )
    if not endpoint.startswith("https://"):
        raise ZillizConfigurationError("ZILLIZ_CLOUD_URI must be an HTTPS endpoint.")

    if client_class is None:
        try:
            from pymilvus import MilvusClient
        except ImportError as exc:
            raise ZillizConfigurationError(
                "pymilvus is not installed. Install the project's requirements."
            ) from exc
        client_class = MilvusClient

    return client_class(
        uri=endpoint,
        token=credential,
        timeout=max(3, min(int(timeout), 30)),
    )


def ensure_knowledge_collection(
    client: Any,
    *,
    collection_name: str = DEFAULT_COLLECTION,
    dimension: int = DEFAULT_VECTOR_DIMENSION,
) -> dict:
    """Create/validate the collection and enforce automatic metadata expiry."""
    name = str(collection_name or "").strip()
    dims = int(dimension)
    if not name or dims < 1 or dims > 4096:
        raise ValueError("A collection name and vector dimension between 1 and 4096 are required.")

    created = False
    if client.has_collection(collection_name=name):
        description = client.describe_collection(collection_name=name)
        fields = description.get("fields", []) if isinstance(description, dict) else []
        vector_field = next(
            (field for field in fields if field.get("name") == "embedding"), None
        )
        if vector_field is not None:
            params = vector_field.get("params", {}) or {}
            existing_dim = params.get("dim")
            if existing_dim is not None and int(existing_dim) != dims:
                raise ValueError(
                    f"Existing collection '{name}' uses embedding dimension {existing_dim}; "
                    f"requested dimension is {dims}. No changes were made."
                )
    else:
        from pymilvus import DataType

        schema = client.create_schema(auto_id=False, enable_dynamic_field=True)
        schema.add_field(
            field_name="chunk_id", datatype=DataType.VARCHAR,
            is_primary=True, max_length=128,
        )
        schema.add_field(
            field_name="text", datatype=DataType.VARCHAR, max_length=8192,
        )
        schema.add_field(
            field_name="source_type", datatype=DataType.VARCHAR, max_length=64,
        )
        schema.add_field(
            field_name="source_id", datatype=DataType.VARCHAR, max_length=256,
        )
        schema.add_field(
            field_name="embedding", datatype=DataType.FLOAT_VECTOR, dim=dims,
        )
        index_params = client.prepare_index_params()
        index_params.add_index(
            field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE"
        )
        client.create_collection(
            collection_name=name,
            schema=schema,
            index_params=index_params,
            consistency_level="Bounded",
            properties={"collection.ttl.seconds": str(COLLECTION_TTL_SECONDS)},
        )
        created = True

    # The collection was originally bootstrapped without TTL. Apply the same
    # managed-collection expiry setting to it before any new data is written.
    if not created:
        try:
            client.alter_collection_properties(
                collection_name=name,
                properties={"collection.ttl.seconds": str(COLLECTION_TTL_SECONDS)},
            )
        except Exception as exc:
            raise RuntimeError(
                "Zilliz did not accept the required 29-day collection TTL. "
                "Ingestion is blocked to avoid retaining YouTube metadata without automatic expiry."
            ) from exc

    return {
        "collection": name,
        "created": created,
        "dimension": dims,
        "ttl_seconds": COLLECTION_TTL_SECONDS,
    }


def check_zilliz_connection(*, collection_name: str = DEFAULT_COLLECTION) -> dict:
    """Verify credentials, connectivity and safe collection bootstrap."""
    import time

    started = time.monotonic()
    client = create_zilliz_client()
    try:
        collections = client.list_collections()
        collection = ensure_knowledge_collection(client, collection_name=collection_name)
        return {
            "connected": True,
            "collection": collection["collection"],
            "collection_created": collection["created"],
            "collection_count": len(collections or []),
            "ttl_seconds": collection["ttl_seconds"],
            "latency_ms": round((time.monotonic() - started) * 1000),
        }
    finally:
        client.close()
