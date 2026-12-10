"""Central policy gate for custom metrics derived from YouTube API Data.

Keep this disabled until the API client's additional-metrics use case has
received the required YouTube approval. Raw Analytics/Reporting metrics remain
separate from custom ratios, peer comparisons, scores, and experiment outcomes.
"""
from __future__ import annotations

import os
from typing import Any


_TRUE_VALUES = {"1", "true", "yes", "approved", "on", "enabled"}


def derived_metrics_allowed(value: Any = None) -> bool:
    """Return whether custom derived-metric processing is explicitly approved."""
    if value is None:
        value = os.getenv("STRATEGY_DERIVED_METRICS_ALLOWED", "false")
    return str(value or "").strip().casefold() in _TRUE_VALUES


def derived_metrics_disabled_message() -> str:
    return (
        "Custom performance scoring and empirical metric learning are disabled "
        "until this YouTube API client's additional derived-metrics use case is approved."
    )
