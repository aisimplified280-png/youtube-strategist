"""GitHub Actions entry point for the 30-day evening synthetic model benchmark."""

from __future__ import annotations

import logging
import os

from core.ai_benchmark_campaign import config_from_environment, run_campaign_session

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("youtube-strategist.model-benchmark")


def main() -> int:
    start_campaign = os.getenv("AI_BENCHMARK_START_CAMPAIGN", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }
    outcome = run_campaign_session(
        config_from_environment(),
        start_campaign=start_campaign,
    )
    if not outcome.get("available"):
        log.info(
            "%s",
            outcome.get("message") or "No active model benchmark campaign; no model requests sent.",
        )
        return 0

    summary = outcome.get("summary") or {}
    log.info(
        "Model benchmark session %s/%s status=%s succeeded=%s failed=%s skipped=%s "
        "schema_pass_rate=%s tokens=%s",
        outcome.get("session_number"),
        outcome.get("max_sessions") or 28,
        outcome.get("status"),
        summary.get("succeeded"),
        summary.get("failed"),
        summary.get("skipped"),
        summary.get("schema_pass_rate"),
        summary.get("actual_tokens"),
    )
    for item in outcome.get("attempts") or []:
        log.info(
            "benchmark task=%s provider=%s model=%s status=%s schema_pass=%s latency_ms=%s tokens=%s error_type=%s error=%s",
            item.get("task"),
            item.get("provider"),
            item.get("model_id"),
            item.get("status"),
            item.get("schema_pass"),
            item.get("latency_ms"),
            item.get("actual_tokens"),
            item.get("error_type") or "none",
            str(item.get("error_message") or "none")[:700],
        )

    if outcome.get("status") != "completed":
        log.error(
            "Benchmark session %s was recorded as %s; treating this workflow run as failed so partial "
            "or schema-invalid sessions cannot appear green. Later scheduled sessions will continue.",
            outcome.get("session_number"),
            outcome.get("status"),
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
