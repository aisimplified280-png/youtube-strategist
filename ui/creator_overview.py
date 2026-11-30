"""Read-only creator overview assembled from owner-scoped Supabase records."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

import streamlit as st

from core.comments.youtube_comments import MAX_PENDING_REPLY_AGE_DAYS


_OVERVIEW_TTL_SECONDS = 30
_OVERVIEW_PAGE_SIZE = 6


def fetch_overview_snapshot(store) -> dict[str, Any]:
    """Fetch a compact owner-scoped snapshot; isolate failures per queue."""
    snapshot: dict[str, Any] = {
        "settings": {},
        "latest_run": None,
        "strategy_actions": [],
        "metadata_audits": [],
        "comment_drafts": [],
        "warnings": [],
    }
    operations = (
        ("settings", lambda: store.get_strategy_settings()),
        ("runs", lambda: store.list_strategy_runs(limit=1)),
        ("strategy_actions", lambda: store.list_strategy_actions(
            status="pending_review", limit=_OVERVIEW_PAGE_SIZE
        )),
        ("metadata_audits", lambda: store.list_metadata_editor_audits(
            status="pending_review", limit=_OVERVIEW_PAGE_SIZE, include_metadata=False
        )),
        ("comment_drafts", lambda: store.list_comment_reply_drafts(
            status="pending_review",
            limit=_OVERVIEW_PAGE_SIZE,
            created_after=(
                datetime.now(timezone.utc) - timedelta(days=MAX_PENDING_REPLY_AGE_DAYS)
            ).isoformat(),
        )),
    )
    for key, operation in operations:
        try:
            value = operation()
            if key == "settings":
                snapshot["settings"] = value or {}
            elif key == "runs":
                rows = value or []
                snapshot["latest_run"] = rows[0] if rows else None
            else:
                snapshot[key] = value or []
        except Exception as error:
            snapshot["warnings"].append(
                f"{key.replace('_', ' ').title()}: {type(error).__name__}: {str(error)[:180]}"
            )
    return snapshot


def bounded_count(items: list[dict], page_size: int = 5) -> str:
    """Format a capped list count honestly; six fetched rows means five or more."""
    count = len(items or [])
    return f"{page_size}+" if count > page_size else str(count)


def _set_active_workspace(workspace: str) -> None:
    """Streamlit callback: change the sidebar radio before the next rerun."""
    st.session_state["active_workspace"] = workspace


def _cached_snapshot(store, *, force_refresh: bool = False) -> dict[str, Any]:
    cache_key = f"_creator_overview_snapshot_{store.owner_key}"
    cached = st.session_state.get(cache_key) or {}
    now = time.monotonic()
    if (
        not force_refresh
        and cached.get("data") is not None
        and now - float(cached.get("loaded_at", 0)) < _OVERVIEW_TTL_SECONDS
    ):
        return cached["data"]
    data = fetch_overview_snapshot(store)
    st.session_state[cache_key] = {"loaded_at": now, "data": data}
    return data


def _safe_text(value: Any, limit: int = 180) -> str:
    return " ".join(str(value or "").split())[:limit]


def _format_updated_parts(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(_safe_text(part, 60) for part in value if part)
    return _safe_text(value, 120)


def _render_queue_preview(
    *,
    title: str,
    items: list[dict],
    empty_text: str,
    workspace: str,
    button_key: str,
    detail_builder,
) -> None:
    with st.container(border=True):
        st.markdown(f"### {title}")
        if not items:
            st.caption(empty_text)
        else:
            for item in items[:3]:
                label = (
                    item.get("video_title")
                    or item.get("title")
                    or item.get("comment_author_display_name")
                    or "Untitled item"
                )
                st.markdown(f"**{_safe_text(label, 90)}**")
                detail = detail_builder(item)
                if detail:
                    st.caption(_safe_text(detail, 180))
        st.button(
            f"Open {workspace}",
            key=button_key,
            use_container_width=True,
            on_click=_set_active_workspace,
            args=(workspace,),
        )


def render_creator_overview(store) -> None:
    """Render a read-only home view; all write actions remain in their workspaces."""
    st.title("Creator Overview")
    st.caption(
        "A quick view of your channel operations, review queues, and automation safeguards."
    )
    if store is None:
        st.warning(
            "The persistent owner workspace is unavailable. Reconnect the workspace to load "
            "your saved strategy, metadata, and comment-review records."
        )
        return

    refresh_col, _ = st.columns([1, 4])
    with refresh_col:
        refresh = st.button("Refresh overview", key="creator_overview_refresh")
    with st.spinner("Loading your latest workspace status..."):
        snapshot = _cached_snapshot(store, force_refresh=refresh)

    settings = snapshot.get("settings") or {}
    strategy = snapshot.get("strategy_actions") or []
    metadata = snapshot.get("metadata_audits") or []
    comments = snapshot.get("comment_drafts") or []
    latest_run = snapshot.get("latest_run")

    mode = str(settings.get("automation_mode") or "shadow").strip().lower()
    if settings.get("emergency_pause") or mode == "paused":
        st.warning(
            "Automation is paused. Scheduled publishing is blocked; existing proposals remain "
            "available for owner review."
        )
    elif mode == "autonomous":
        st.info(
            "Autonomous mode is enabled. The worker still applies confidence, cooldown, "
            "publishing-cap, metadata-quality, and emergency-pause gates."
        )
    else:
        st.caption(
            "Shadow mode: analysis can run, but scheduled metadata changes are not published."
        )

    metric_cols = st.columns(4)
    metric_cols[0].metric("Strategy approvals", bounded_count(strategy))
    metric_cols[1].metric("Metadata drafts", bounded_count(metadata))
    metric_cols[2].metric("Reply drafts", bounded_count(comments))
    run_status = str((latest_run or {}).get("status") or "No runs yet").replace("_", " ").title()
    metric_cols[3].metric("Latest strategy run", run_status)

    st.subheader("Needs attention")
    left, right = st.columns(2)
    with left:
        _render_queue_preview(
            title="Channel strategy",
            items=strategy,
            empty_text="No channel-strategy proposals are waiting for review.",
            workspace="Channel Strategist",
            button_key="overview_open_strategy",
            detail_builder=lambda item: (
                item.get("reason") or item.get("diagnosis") or item.get("action_type") or ""
            ),
        )
        _render_queue_preview(
            title="Metadata editor",
            items=metadata,
            empty_text="No full-metadata drafts are waiting for review.",
            workspace="Metadata Editor",
            button_key="overview_open_metadata",
            detail_builder=lambda item: _format_updated_parts(item.get("updated_parts")),
        )
    with right:
        _render_queue_preview(
            title="Comments inbox",
            items=comments,
            empty_text="No latest-comment reply drafts are waiting for review.",
            workspace="Comments Inbox",
            button_key="overview_open_comments",
            detail_builder=lambda item: (
                f"Reply draft for {item.get('comment_author_display_name') or 'a commenter'}"
            ),
        )
        with st.container(border=True):
            st.markdown("### Latest strategy run")
            if not latest_run:
                st.caption("No completed or recorded strategy run is available yet.")
            else:
                cadence = str(latest_run.get("cadence") or "daily").title()
                status = str(latest_run.get("status") or "unknown").replace("_", " ").title()
                when = (
                    latest_run.get("finished_at")
                    or latest_run.get("started_at")
                    or latest_run.get("created_at")
                    or ""
                )
                st.markdown(f"**{cadence} · {status}**")
                if when:
                    st.caption(_safe_text(when, 80))
                model = latest_run.get("model_name")
                if model:
                    st.caption(f"Model: {_safe_text(model, 90)}")

    for warning in snapshot.get("warnings") or []:
        st.warning(f"Some overview data could not be loaded. {warning}")

    st.caption(
        "This screen is read-only. Metadata publishing remains behind its existing approval "
        "checks, and comment replies remain latest-only and manual-approval-only."
    )
