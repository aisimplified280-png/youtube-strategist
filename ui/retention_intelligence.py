"""Owner-only audience retention inspection and policy-gated editorial review."""
from __future__ import annotations

import os
from datetime import timedelta

import pandas as pd
import streamlit as st

import youtube_analytics_connector as connector
from core.retention_intelligence import (
    fetch_timestamped_transcript,
    fetch_video_metadata,
    fetch_video_retention,
    generate_retention_insights,
)


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "accepted"}


def _derived_metrics_approval_enabled(secrets) -> bool:
    """Check for the developer's explicit YouTube Analytics & Reporting amendment flag."""
    policy = secrets.get("youtube_policy", {}) if hasattr(secrets, "get") else {}
    return any((
        _truthy(policy.get("analytics_reporting_amendment_accepted")),
        _truthy(secrets.get("YOUTUBE_ANALYTICS_REPORTING_AMENDMENT_ACCEPTED")),
        _truthy(os.getenv("YOUTUBE_ANALYTICS_REPORTING_AMENDMENT_ACCEPTED")),
    ))


def _time_label(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def _load_owner_catalogue(youtube):
    # Use the same owner-channel list helpers as the Strategist, but do not
    # swallow API failures as an empty list.
    video_ids = connector._list_recent_upload_ids(youtube, 200)
    details = connector._fetch_video_details(youtube, video_ids)
    return [
        {
            "video_id": str(video_id),
            "title": str((item.get("snippet") or {}).get("title") or "Untitled video"),
            "published_at": str((item.get("snippet") or {}).get("publishedAt") or ""),
        }
        for video_id in video_ids
        if (item := details.get(video_id))
    ]


def _retention_chart(points, metric: str, title: str, *, axis_label: str):
    values = [
        {
            "Video time": (
                _time_label(point["elapsedSeconds"])
                if isinstance(point.get("elapsedSeconds"), (int, float))
                else f"{point['elapsedVideoTimeRatio'] * 100:.1f}%"
            ),
            metric: point.get(metric),
        }
        for point in points
        if isinstance(point.get(metric), (int, float))
    ]
    if not values:
        st.caption(f"YouTube did not return {metric} for this video and reporting window.")
        return
    data = pd.DataFrame(values).set_index("Video time")
    st.markdown(f"**{title}**")
    st.line_chart(data, height=250, y_label=axis_label)


def _render_retention_curve(retention):
    points = retention.get("points") or []
    if not points:
        st.info(
            "YouTube returned no audience-retention rows for this video and date range. "
            "Try a longer window, or check whether Studio has enough audience data."
        )
        return
    _retention_chart(
        points,
        "audienceWatchRatio",
        "Audience watch ratio",
        axis_label="Ratio returned by YouTube",
    )
    _retention_chart(
        points,
        "relativeRetentionPerformance",
        "Relative retention performance",
        axis_label="Relative performance value",
    )
    st.caption(
        "Important: audience watch ratio is not the percentage of viewers still watching. "
        "A segment can be replayed, so this ratio can exceed 1.0. Relative retention performance "
        "compares the video with videos of similar length."
    )
    with st.expander("Inspect raw retention points"):
        st.dataframe(
            [{
                "Video time": _time_label(point.get("elapsedSeconds", 0)),
                "Elapsed ratio": point.get("elapsedVideoTimeRatio"),
                "Audience watch ratio": point.get("audienceWatchRatio"),
                "Relative retention performance": point.get("relativeRetentionPerformance"),
                "Started watching": point.get("startedWatching"),
                "Stopped watching": point.get("stoppedWatching"),
                "Segment impressions": point.get("totalSegmentImpressions"),
            } for point in points],
            use_container_width=True,
            hide_index=True,
        )


def _render_ai_analysis(retention, secrets):
    st.markdown("### Editorial diagnosis")
    if not _derived_metrics_approval_enabled(secrets):
        st.info(
            "The raw YouTube retention curve is available above. AI-generated hook/drop-off "
            "diagnoses are disabled until the YouTube API client's Analytics & Reporting "
            "amendment is accepted and the owner enables the matching approval flag."
        )
        st.markdown(
            "[Review YouTube's additional policies for derived metrics and data storage]"
            "(https://developers.google.com/youtube/terms/derived-metrics-policy)"
        )
        return

    st.caption(
        "Gemini will look for hook weakness, abrupt drops, replay spikes and strong sections, "
        "then attach each finding to an actual Analytics timestamp and nearby transcript text."
    )
    if st.button(
        "Generate editorial retention diagnosis",
        type="primary",
        key="retention_intel_generate",
        use_container_width=True,
    ):
        try:
            with st.spinner("Reading the curve and aligning moments with the transcript..."):
                transcript = fetch_timestamped_transcript(retention["video"]["video_id"])
                result = generate_retention_insights(retention, transcript, secrets)
            st.session_state["_retention_intel_insights"] = result
            st.session_state["_retention_intel_insight_key"] = (
                retention["video"]["video_id"],
                retention["period_start"],
                retention["period_end"],
                retention["audience_type"],
            )
            st.success(f"Found {len(result.get('moments') or [])} editor-relevant moment(s).")
        except Exception as error:
            st.error(f"Could not generate the retention diagnosis: {type(error).__name__}: {str(error)[:450]}")

    key = (
        retention["video"]["video_id"],
        retention["period_start"],
        retention["period_end"],
        retention["audience_type"],
    )
    result = st.session_state.get("_retention_intel_insights")
    if not isinstance(result, dict) or st.session_state.get("_retention_intel_insight_key") != key:
        return

    st.write(result.get("summary") or "Review the evidence-backed moments below.")
    st.caption(f"Model: {result.get('provider', 'Unknown')} · {result.get('model', 'Unknown')}")
    for moment in result.get("moments") or []:
        seconds = int(moment.get("timestamp_seconds") or 0)
        timestamp = _time_label(seconds)
        heading = str(moment.get("type") or "Retention moment").replace("_", " ").title()
        st.markdown(f"**{timestamp} · {heading} · {str(moment.get('severity') or 'medium').title()} priority**")
        video_id = (retention.get("video") or {}).get("video_id")
        if video_id:
            st.markdown(f"[Open video at {timestamp}](https://www.youtube.com/watch?v={video_id}&t={seconds}s)")
        if moment.get("source_evidence"):
            st.caption(f"YouTube source values: {moment['source_evidence']}")
        if moment.get("model_observation"):
            st.write(f"Model observation: {moment['model_observation']}")
        if moment.get("interpretation"):
            st.write(f"Editorial interpretation: {moment['interpretation']}")
        if moment.get("transcript_excerpt"):
            st.caption(f"At this moment: “{moment['transcript_excerpt']}”")
        if moment.get("editor_action"):
            st.write(f"Suggested experiment: {moment['editor_action']}")
        st.divider()
    for limitation in result.get("limitations") or []:
        st.caption(limitation)


def render_retention_intelligence(youtube, analytics, secrets):
    st.title("Retention Intelligence")
    st.caption(
        "Inspect one video's audience-retention curve at a time, then turn verified timestamps "
        "into editing experiments."
    )
    if youtube is None:
        st.warning("Connect or reconnect the owner YouTube account to load uploads.")
        return

    if st.button("Refresh upload list", key="retention_intel_refresh_uploads"):
        for key in (
            "_retention_intel_catalogue",
            "_retention_intel_retention",
            "_retention_intel_retention_key",
            "_retention_intel_insights",
            "_retention_intel_insight_key",
        ):
            st.session_state.pop(key, None)
        st.rerun()

    catalogue = st.session_state.get("_retention_intel_catalogue")
    if catalogue is None:
        with st.spinner("Loading your latest owner-channel uploads..."):
            try:
                catalogue = _load_owner_catalogue(youtube)
                st.session_state["_retention_intel_catalogue"] = catalogue
            except Exception as error:
                st.error(f"Could not load owner uploads: {type(error).__name__}: {str(error)[:400]}")
                return
    if not catalogue:
        st.info("No owner uploads were returned by YouTube.")
        return
    st.caption("The video picker loads the latest 200 owner uploads. Refresh to update the list.")
    if analytics is None:
        st.warning(
            "YouTube Analytics is unavailable in this session. You can browse uploads, "
            "but loading retention curves requires the Analytics API client."
        )

    video_by_id = {item["video_id"]: item for item in catalogue}
    video_ids = list(video_by_id)
    selected_id = st.selectbox(
        "Choose a video or Short",
        options=video_ids,
        format_func=lambda value: video_by_id[value]["title"][:110],
        key="retention_intel_video",
    )
    top_left, top_right, action = st.columns([1, 1, 1.2])
    with top_left:
        days = st.selectbox(
            "Reporting window",
            options=[28, 90, 365],
            index=1,
            format_func=lambda value: f"Last {value} days",
            key="retention_intel_days",
        )
    with top_right:
        audience_type = st.selectbox(
            "Audience",
            options=["ORGANIC", "ALL"],
            format_func=lambda value: "Organic views" if value == "ORGANIC" else "All views",
            key="retention_intel_audience",
        )
    with action:
        st.write("")
        load = st.button(
            "Load retention curve",
            type="primary",
            use_container_width=True,
            key="retention_intel_load",
        )

    current_key = (selected_id, days, audience_type)
    if load:
        st.session_state.pop("_retention_intel_retention", None)
        st.session_state.pop("_retention_intel_insights", None)
        st.session_state.pop("_retention_intel_insight_key", None)
        if analytics is None:
            st.error("The YouTube Analytics client is unavailable. Reconnect YouTube and try again.")
        else:
            try:
                with st.spinner("Requesting the selected video's retention report..."):
                    video = fetch_video_metadata(youtube, selected_id)
                    retention = fetch_video_retention(
                        analytics,
                        video,
                        days=days,
                        audience_type=audience_type,
                    )
                    st.session_state["_retention_intel_retention"] = retention
                    st.session_state["_retention_intel_retention_key"] = current_key
            except Exception as error:
                st.error(
                    "YouTube could not return this retention report: "
                    f"{type(error).__name__}: {str(error)[:500]}"
                )

    retention = st.session_state.get("_retention_intel_retention")
    if not isinstance(retention, dict) or st.session_state.get("_retention_intel_retention_key") != current_key:
        st.caption("Choose a video and reporting window, then load its retention curve.")
        return

    video = retention.get("video") or {}
    st.markdown(f"### {video.get('title') or 'Selected video'}")
    details = []
    if isinstance(video.get("duration_seconds"), (int, float)):
        details.append(f"Duration: {_time_label(video['duration_seconds'])}")
    if video.get("published_at"):
        details.append(f"Published: {str(video['published_at'])[:10]}")
    if video.get("view_count") is not None:
        details.append(f"Lifetime views (Data API): {video['view_count']:,}")
    st.caption(" · ".join(details))
    st.caption(
        f"Report: {retention['period_start']} to {retention['period_end']} · "
        f"{'Organic audience' if audience_type == 'ORGANIC' else 'All audience types'} · "
        f"{retention['point_count']} time points"
    )
    st.markdown(f"[Open video on YouTube]({video.get('url')})")
    _render_retention_curve(retention)
    st.divider()
    _render_ai_analysis(retention, secrets)

    if st.button("Clear retention data from this session", key="retention_intel_clear"):
        for key in (
            "_retention_intel_retention",
            "_retention_intel_retention_key",
            "_retention_intel_insights",
            "_retention_intel_insight_key",
        ):
            st.session_state.pop(key, None)
        st.rerun()
