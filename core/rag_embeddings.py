"""Local, free multilingual E5 embeddings for YouTube metadata RAG.

The model runs on the GitHub Actions CPU runner through FastEmbed/ONNX. It
does not call a paid embedding API and produces the 384 dimensions already
configured in the Zilliz collection.
"""
from __future__ import annotations

import math
from functools import lru_cache
from typing import Any

EMBEDDING_MODEL_NAME = "intfloat/multilingual-e5-small"
EMBEDDING_DIMENSION = 384
MODEL_FILES = [
    "onnx/config.json",
    "onnx/sentencepiece.bpe.model",
    "onnx/special_tokens_map.json",
    "onnx/tokenizer.json",
    "onnx/tokenizer_config.json",
]


def _model_name(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("model") or "")
    return str(getattr(item, "model", "") or "")


@lru_cache(maxsize=1)
def get_embedding_model():
    """Load the multilingual E5 small ONNX model once per worker process."""
    try:
        from fastembed import TextEmbedding
        from fastembed.common.model_description import ModelSource, PoolingType
    except ImportError as exc:
        raise RuntimeError(
            "fastembed is not installed. Install the project's requirements."
        ) from exc

    registered = {_model_name(item).casefold() for item in TextEmbedding.list_supported_models()}
    if EMBEDDING_MODEL_NAME.casefold() not in registered:
        TextEmbedding.add_custom_model(
            model=EMBEDDING_MODEL_NAME,
            pooling=PoolingType.MEAN,
            normalization=True,
            sources=ModelSource(hf="intfloat/multilingual-e5-small"),
            dim=EMBEDDING_DIMENSION,
            model_file="onnx/model.onnx",
            additional_files=MODEL_FILES,
            description="Multilingual E5 small, 384-dimensional, local ONNX embeddings",
            license="mit",
            size_in_gb=0.5,
        )

    model = TextEmbedding(model_name=EMBEDDING_MODEL_NAME, threads=2)
    actual_dimension = int(model.embedding_size)
    if actual_dimension != EMBEDDING_DIMENSION:
        raise RuntimeError(
            f"Embedding model returned dimension {actual_dimension}; "
            f"Zilliz collection expects {EMBEDDING_DIMENSION}."
        )
    return model


def _validate_vectors(vectors: list[Any], expected_count: int) -> list[list[float]]:
    if len(vectors) != expected_count:
        raise RuntimeError("Embedding model returned an unexpected number of vectors.")
    result: list[list[float]] = []
    for vector in vectors:
        values = [float(value) for value in vector]
        if len(values) != EMBEDDING_DIMENSION or not all(math.isfinite(v) for v in values):
            raise RuntimeError("Embedding model returned an invalid vector.")
        result.append(values)
    return result


def embed_passages(texts: list[str], *, model: Any = None) -> list[list[float]]:
    """Embed knowledge passages using the E5 'passage:' instruction prefix."""
    cleaned = [str(text or "").strip() for text in texts]
    if not cleaned:
        return []
    if any(not text for text in cleaned):
        raise ValueError("Embedding input cannot contain empty passages.")
    active_model = model or get_embedding_model()
    vectors = list(active_model.embed([f"passage: {text}" for text in cleaned], batch_size=8))
    return _validate_vectors(vectors, len(cleaned))


def embed_query(query: str, *, model: Any = None) -> list[float]:
    """Embed a retrieval query using the E5 'query:' instruction prefix."""
    cleaned = str(query or "").strip()
    if not cleaned:
        raise ValueError("Retrieval query cannot be empty.")
    active_model = model or get_embedding_model()
    vectors = list(active_model.embed([f"query: {cleaned}"], batch_size=1))
    return _validate_vectors(vectors, 1)[0]
