"""Streamlit workspace for owner-controlled playlist organization."""
from __future__ import annotations

import os

import streamlit as st

from core.playlist_intelligence import (
    apply_playlist_action,
    collect_playlist_snapshot,
    estimate_action_quota,
    generate_playlist_recommendations,
    validate_recommendation_plan,
)


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "accepted"}


def _categorization_approval_enabled(secrets) -> bool:
    """Require an explicit configuration flag after the YouTube amendment is accepted."""
    policy = secrets.get("youtube_policy", {}) if hasattr(secrets, "get") else {}
    return any((
        _truthy(policy.get("analytics_reporting_amendment_accepted")),
        _truthy(secrets.get("YOUTUBE_ANALYTICS_REPORTING_AMENDMENT_ACCEPTED")),
        _truthy(os.getenv("YOUTUBE_ANALYTICS_REPORTING_AMENDMENT_ACCEPTED")),
    ))


def _video_label(video):
    title = str(video.get("title") or "Untitled video")
    fmt = str(video.get("format_label") or "Format unavailable")
    return f"{title[:90]} · {fmt}"


def _playlist_label(snapshot, playlist_id):
    return next(
        (row.get("title", "Unknown playlist") for row in snapshot.get("playlists", [])
         if row.get("playlist_id") == playlist_id),
        "Unknown playlist",
    )


def _action_heading(action, snapshot):
    kind = action.get("action")
    count = len(action.get("video_ids") or [])
    destination = _playlist_label(snapshot, action.get("playlist_id"))
    source = _playlist_label(snapshot, action.get("source_playlist_id"))
    if kind == "create_playlist":
        return f"Create playlist: {action.get('title')}"
    if kind == "add_to_playlist":
        return f"Add {count} video(s) to {destination}"
    if kind == "move_between_playlists":
        return f"Move {count} video(s): {source} → {destination}"
    if kind == "remove_from_playlist":
        return f"Remove {count} video(s) from {destination}"
    if kind == "rename_playlist":
        return f"Rename {source if action.get('source_playlist_id') else destination}"
    if kind == "update_playlist_description":
        return f"Update description: {destination}"
    if kind == "reorder_playlist":
        return f"Reorder playlist: {destination}"
    return "Playlist action"


def _video_titles(snapshot, video_ids):
    by_id = {row["video_id"]: row for row in snapshot.get("videos", [])}
    return [
        f"• {by_id[video_id]['title']}"
        for video_id in video_ids
        if video_id in by_id
    ]


def _apply_and_refresh(youtube, action, snapshot):
    """Re-read the live inventory, revalidate the exact action, then apply it."""
    fresh = collect_playlist_snapshot(youtube)
    st.session_state["_playlist_intel_snapshot"] = fresh
    checked = validate_recommendation_plan(
        {"summary": "Owner-approved playlist action", "actions": [action]},
        fresh,
    )
    if not checked["actions"]:
        kind = str(action.get("action") or "")
        if kind == "remove_from_playlist":
            message = "No write sent: this video is already absent from the selected playlist. The inventory has been refreshed."
        elif kind == "add_to_playlist":
            message = "No write sent: this video is already in the selected playlist. The inventory has been refreshed."
        else:
            message = "No write sent: the requested change is already complete in the live playlist state."
        st.session_state["_playlist_intel_notice"] = message
        return False, message
    result = apply_playlist_action(youtube, checked["actions"][0], fresh)
    if isinstance(result, dict) and result.get("already_absent_video_ids"):
        result["notice"] = (
            f"Removed {len(result.get('removed_video_ids') or [])} existing playlist entry/entries. "
            f"Skipped {len(result['already_absent_video_ids'])} video(s) that were already absent."
        )
    return True, result


def _render_inventory(snapshot):
    videos = snapshot.get("videos") or []
    playlists = snapshot.get("playlists") or []
    st.markdown("### Current playlist structure")
    if playlists:
        st.dataframe(
            [{
                "Playlist": item.get("title"),
                "Visibility": item.get("privacy_status"),
                "Items": item.get("item_count"),
                "External videos preserved": (snapshot.get("external_items") or {}).get(item["playlist_id"], 0),
                "Description": item.get("description", "")[:160],
            } for item in playlists],
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("No owner-created playlists were returned for this channel.")

    if playlists:
        selected_id = st.selectbox(
            "Inspect playlist contents",
            options=[item["playlist_id"] for item in playlists],
            format_func=lambda value: _playlist_label(snapshot, value),
            key="playlist_intel_inspect_playlist",
        )
        selected_items = (snapshot.get("playlist_items") or {}).get(selected_id, [])
        video_map = {item["video_id"]: item for item in videos}
        rows = []
        for item in sorted(selected_items, key=lambda row: row.get("position", 0)):
            video = video_map.get(item["video_id"])
            rows.append({
                "Position": item["position"] + 1,
                "Video": (video or {}).get("title") or item.get("title") or "Unavailable / external video",
                "Format": (video or {}).get("format_label") or "External / not in owner uploads",
                "YouTube": (video or {}).get("url") or f"https://www.youtube.com/watch?v={item['video_id']}",
            })
        if rows:
            st.dataframe(
                rows,
                use_container_width=True,
                hide_index=True,
                column_config={"YouTube": st.column_config.LinkColumn("Open video")},
            )
        else:
            st.caption("This playlist has no items.")

    assigned = {video["video_id"] for video in videos if video.get("playlist_ids")}
    unassigned = [video for video in videos if video["video_id"] not in assigned]
    st.markdown("### Uploads without an owner-playlist assignment")
    st.caption(
        f"{len(unassigned)} of {len(videos)} owner uploads have no membership in the playlists scanned above. "
        "A video may belong to several playlists; this is not automatically a problem."
    )
    if unassigned:
        st.dataframe(
            [{
                "Video": item["title"],
                "Format": item["format_label"],
                "Published": item["published_at"][:10],
                "YouTube": item["url"],
            } for item in unassigned],
            use_container_width=True,
            hide_index=True,
            column_config={"YouTube": st.column_config.LinkColumn("Open video")},
        )


def _render_manual_controls(youtube, snapshot):
    videos = snapshot.get("videos") or []
    playlists = snapshot.get("playlists") or []
    if not videos:
        return
    st.markdown("### Manual playlist actions")
    st.caption(
        "These actions write directly to YouTube only after your explicit confirmation. "
        "Removing an entry removes it from the playlist, not from the channel."
    )

    video_map = {item["video_id"]: item for item in videos}
    # Rotate widget identities after any playlist action, resetting stale selections
    # and confirmations without mutating an already-rendered widget's session state.
    form_version = int(st.session_state.get("_playlist_intel_form_version", 0) or 0)
    if playlists:
        left, right = st.columns(2)
        playlist_ids = [item["playlist_id"] for item in playlists]
        video_ids = list(video_map)

        with left:
            with st.container(border=True):
                st.markdown("**Add a video or Short**")
                add_video = st.selectbox(
                    "Owner upload",
                    video_ids,
                    format_func=lambda value: _video_label(video_map[value]),
                    key=f"playlist_manual_add_video_{form_version}",
                )
                add_playlist = st.selectbox(
                    "Destination",
                    playlist_ids,
                    format_func=lambda value: _playlist_label(snapshot, value),
                    key=f"playlist_manual_add_target_{form_version}",
                )
                confirm_add = st.checkbox(
                    "I approve this addition.",
                    key=f"playlist_manual_add_confirm_{form_version}",
                )
                if st.button(
                    "Add to playlist",
                    disabled=not confirm_add,
                    key="playlist_manual_add_button",
                    use_container_width=True,
                ):
                    try:
                        ok, result = _apply_and_refresh(
                            youtube,
                            {"action": "add_to_playlist", "playlist_id": add_playlist,
                             "video_ids": [add_video]},
                            snapshot,
                        )
                        if ok:
                            added_ids = result.get("added_video_ids", []) if isinstance(result, dict) else []
                            if added_ids:
                                st.success("Added the video and verified it on YouTube.")
                            else:
                                st.info("The video was already in this playlist; no duplicate entry was created.")
                            st.session_state["_playlist_intel_form_version"] = form_version + 1
                            st.session_state.pop("_playlist_intel_notice", None)
                            st.session_state.pop("_playlist_intel_snapshot", None)
                            st.rerun()
                        else:
                            st.session_state["_playlist_intel_form_version"] = form_version + 1
                            st.rerun()
                    except Exception as error:
                        st.error(f"Playlist action was not verified: {type(error).__name__}: {str(error)[:400]}")

        with right:
            with st.container(border=True):
                st.markdown("**Remove an entry**")
                remove_playlist = st.selectbox(
                    "Source playlist",
                    playlist_ids,
                    format_func=lambda value: _playlist_label(snapshot, value),
                    key=f"playlist_manual_remove_source_{form_version}",
                )
                owner_video_ids = [
                    row["video_id"]
                    for row in (snapshot.get("playlist_items") or {}).get(remove_playlist, [])
                    if row["video_id"] in video_map
                ]
                if owner_video_ids:
                    remove_video = st.selectbox(
                        "Video to remove",
                        owner_video_ids,
                        format_func=lambda value: _video_label(video_map[value]),
                        key=f"playlist_manual_remove_video_{remove_playlist}_{form_version}",
                    )
                    confirm_remove = st.checkbox(
                        "I understand this removes only the playlist entry.",
                        key=f"playlist_manual_remove_confirm_{form_version}",
                    )
                    if st.button(
                        "Remove from playlist",
                        disabled=not confirm_remove,
                        key="playlist_manual_remove_button",
                        use_container_width=True,
                    ):
                        try:
                            ok, result = _apply_and_refresh(
                                youtube,
                                {"action": "remove_from_playlist", "playlist_id": remove_playlist,
                                 "video_ids": [remove_video]},
                                snapshot,
                            )
                            if ok:
                                message = result.get("notice") if isinstance(result, dict) else None
                                st.success(message or "Removed the entry and verified the result.")
                                st.session_state["_playlist_intel_form_version"] = form_version + 1
                                st.session_state.pop("_playlist_intel_notice", None)
                                st.session_state.pop("_playlist_intel_snapshot", None)
                                st.rerun()
                            else:
                                st.session_state["_playlist_intel_form_version"] = form_version + 1
                                st.rerun()
                        except Exception as error:
                            st.error(f"Playlist action was not verified: {type(error).__name__}: {str(error)[:400]}")
                else:
                    st.caption("No owner uploads are in this playlist. External items are untouched.")

        with st.expander("Rename a playlist or update its description"):
            with st.form("playlist_manual_edit_form"):
                edit_id = st.selectbox(
                    "Playlist to edit",
                    playlist_ids,
                    format_func=lambda value: _playlist_label(snapshot, value),
                )
                current = next(item for item in playlists if item["playlist_id"] == edit_id)
                new_title = st.text_input("Title", value=current["title"], max_chars=150)
                new_description = st.text_area(
                    "Description", value=current.get("description", ""), max_chars=5000, height=100
                )
                confirm_edit = st.checkbox("I approve these playlist details.")
                submitted = st.form_submit_button("Save playlist details", disabled=not confirm_edit)
            if submitted:
                try:
                    if new_title.strip() != current["title"]:
                        action = {"action": "rename_playlist", "playlist_id": edit_id,
                                  "new_title": new_title.strip()}
                        _apply_and_refresh(youtube, action, snapshot)
                    if new_description.strip() != current.get("description", ""):
                        action = {"action": "update_playlist_description", "playlist_id": edit_id,
                                  "new_description": new_description.strip()}
                        _apply_and_refresh(youtube, action, snapshot)
                    st.success("Playlist details updated and verified.")
                    st.session_state.pop("_playlist_intel_snapshot", None)
                    st.rerun()
                except Exception as error:
                    st.error(f"Playlist update was not verified: {type(error).__name__}: {str(error)[:400]}")

    with st.expander("Create a new playlist", expanded=False):
        with st.form("playlist_manual_create_form"):
            title = st.text_input("Playlist title", max_chars=150)
            description = st.text_area("Playlist description", max_chars=5000, height=90)
            privacy = st.selectbox("Visibility", ["private", "unlisted", "public"], index=0)
            selected_video = st.selectbox(
                "Optionally add a first upload",
                options=[""] + list(video_map),
                format_func=lambda value: "Create empty" if not value else _video_label(video_map[value]),
            )
            confirmed = st.checkbox("I approve creating this playlist.")
            submitted = st.form_submit_button("Create playlist", disabled=not confirmed)
        if submitted:
            if not title.strip():
                st.error("Enter a playlist title.")
            else:
                action = {
                    "action": "create_playlist",
                    "title": title.strip(),
                    "description": description.strip(),
                    "privacy_status": privacy,
                    "video_ids": [selected_video] if selected_video else [],
                }
                try:
                    result = apply_playlist_action(youtube, action, snapshot)
                    st.success(f"Created the playlist. YouTube ID: {result['playlist_id']}")
                    st.session_state.pop("_playlist_intel_snapshot", None)
                    st.rerun()
                except Exception as error:
                    st.error(f"Playlist creation was not verified: {type(error).__name__}: {str(error)[:400]}")


def _render_ai_plan(youtube, snapshot, secrets, analytics=None):
    st.markdown("### AI playlist restructuring plan")
    if not _categorization_approval_enabled(secrets):
        st.warning(
            "AI-generated content grouping is locked until the YouTube API client's Analytics & Reporting "
            "amendment is accepted and the owner enables the matching approval flag in Streamlit Secrets. "
            "The live inventory and manual playlist controls remain available."
        )
        st.markdown(
            "[Review YouTube's derived-metrics and content-categorization policy]"
            "(https://developers.google.com/youtube/terms/derived-metrics-policy)"
        )
        return

    if st.button(
        "Generate AI playlist restructuring plan",
        type="primary",
        key="playlist_intel_generate",
        use_container_width=True,
    ):
        try:
            with st.spinner("Comparing your uploads with existing playlist themes..."):
                plan = generate_playlist_recommendations(snapshot, secrets)
            st.session_state["_playlist_intel_pending_plan"] = plan
            st.session_state["_playlist_intel_plan_snapshot"] = snapshot
            st.session_state["_playlist_intel_rejected"] = []
            st.success(f"Generated {len(plan.get('actions') or [])} proposed playlist actions.")
        except Exception as error:
            st.error(f"Could not generate a safe playlist plan: {type(error).__name__}: {str(error)[:500]}")

    plan = st.session_state.get("_playlist_intel_pending_plan")
    plan_snapshot = st.session_state.get("_playlist_intel_plan_snapshot")
    if not isinstance(plan, dict) or not isinstance(plan_snapshot, dict):
        st.caption("Generate a plan to review individual assignments, new playlists and cleanup suggestions.")
        return

    st.write(plan.get("summary") or "Review the proposed playlist organization.")
    st.caption(f"Model: {plan.get('provider', 'Unknown')} · {plan.get('model', 'Unknown')}")
    rejected = set(st.session_state.get("_playlist_intel_rejected") or [])
    actions = plan.get("actions") or []
    visible_actions = [
        (index, action) for index, action in enumerate(actions)
        if str(action.get("action_id") or index) not in rejected
    ]
    if not visible_actions:
        st.info("There are no pending actions in this plan.")
    for index, action in visible_actions:
        action_key = str(action.get("action_id") or index)
        title = _action_heading(action, plan_snapshot)
        with st.container(border=True):
            st.markdown(f"**{title}**")
            st.write(action.get("reason") or "No rationale supplied.")
            ids = action.get("video_ids") or []
            titles = _video_titles(plan_snapshot, ids)
            if titles:
                if action.get("action") == "reorder_playlist":
                    st.caption("Requested viewing order:")
                    st.markdown("\n".join(f"{position + 1}. {title.lstrip('• ')}" for position, title in enumerate(titles)))
                else:
                    st.markdown("\n".join(titles))
            if action.get("action") == "create_playlist":
                st.caption(
                    f"New playlist visibility: {action.get('privacy_status', 'private')} · "
                    f"Description: {action.get('description', '')}"
                )
            if action.get("action") == "rename_playlist":
                st.caption(f"New title: {action.get('new_title')}")
            if action.get("action") == "update_playlist_description":
                st.caption(f"New description: {action.get('new_description', '')}")
            st.caption(f"Estimated YouTube Data API write quota: {estimate_action_quota(action)} units")
            approve_col, reject_col = st.columns(2)
            with approve_col:
                approve = st.button(
                    "Approve & apply this action",
                    key=f"playlist_intel_approve_{action_key}",
                    type="primary",
                    use_container_width=True,
                )
            with reject_col:
                reject = st.button(
                    "Reject this action",
                    key=f"playlist_intel_reject_{action_key}",
                    use_container_width=True,
                )
            if reject:
                rejected.add(action_key)
                st.session_state["_playlist_intel_rejected"] = sorted(rejected)
                st.rerun()
            if approve:
                try:
                    with st.spinner("Rechecking live playlist state and applying your approved action..."):
                        ok, result = _apply_and_refresh(youtube, action, snapshot)
                    if ok:
                        fresh_snapshot = collect_playlist_snapshot(youtube, analytics=analytics)
                        remaining_actions = [
                            pending for pending_index, pending in enumerate(actions)
                            if pending_index != index
                        ]
                        refreshed_actions = []
                        stale_actions = []
                        for pending in remaining_actions:
                            try:
                                refreshed = validate_recommendation_plan(
                                    {"summary": plan.get("summary") or "", "actions": [pending]},
                                    fresh_snapshot,
                                )
                                refreshed_actions.extend(refreshed.get("actions") or [])
                            except Exception as stale_error:
                                stale_actions.append(
                                    f"{_action_heading(pending, plan_snapshot)}: {str(stale_error)[:180]}"
                                )
                        plan["actions"] = refreshed_actions
                        plan["unassigned_video_ids"] = [
                            video["video_id"] for video in fresh_snapshot.get("videos") or []
                            if not video.get("playlist_ids")
                        ]
                        st.session_state["_playlist_intel_pending_plan"] = plan
                        st.session_state["_playlist_intel_plan_snapshot"] = fresh_snapshot
                        st.session_state["_playlist_intel_snapshot"] = fresh_snapshot
                        st.session_state["_playlist_intel_rejected"] = [
                            action_id for action_id in rejected
                            if any(
                                str(item.get("action_id") or "") == action_id
                                for item in refreshed_actions
                            )
                        ]
                        st.success(
                            f"Approved and verified: {result}. "
                            f"{len(refreshed_actions)} other action(s) remain after live revalidation."
                        )
                        if stale_actions:
                            st.warning(
                                "These remaining actions were dropped because the fresh YouTube state no longer matched them: "
                                + " · ".join(stale_actions)
                            )
                        st.rerun()
                    else:
                        st.warning(str(result))
                except Exception as error:
                    st.error(f"Action blocked or not verified: {type(error).__name__}: {str(error)[:500]}")

    outliers = plan.get("unassigned_video_ids") or []
    if outliers:
        st.markdown("**Deliberate outliers (left unassigned)**")
        for title in _video_titles(plan_snapshot, outliers):
            st.write(title)
    if st.button("Discard this plan and rescan", key="playlist_intel_discard"):
        st.session_state.pop("_playlist_intel_pending_plan", None)
        st.session_state.pop("_playlist_intel_plan_snapshot", None)
        st.session_state.pop("_playlist_intel_snapshot", None)
        st.rerun()


def render_playlist_intelligence(youtube, secrets, analytics=None):
    st.title("Playlist Intelligence")
    st.caption(
        "See the channel's current playlist structure, inspect every upload's membership, "
        "and review owner-approved organization actions."
    )
    if youtube is None:
        st.warning("Connect or reconnect YouTube to scan the owner channel.")
        return

    refresh = st.button("Scan / refresh all playlists", type="primary", key="playlist_intel_refresh")
    if refresh:
        st.session_state.pop("_playlist_intel_pending_plan", None)
        st.session_state.pop("_playlist_intel_plan_snapshot", None)
        st.session_state.pop("_playlist_intel_snapshot", None)

    snapshot = st.session_state.get("_playlist_intel_snapshot")
    if snapshot is None:
        try:
            with st.spinner("Loading all owner uploads and playlist contents..."):
                snapshot = collect_playlist_snapshot(youtube, analytics=analytics)
            st.session_state["_playlist_intel_snapshot"] = snapshot
        except Exception as error:
            st.error(f"Could not load playlist inventory: {type(error).__name__}: {str(error)[:500]}")
            return

    metric_cols = st.columns(3)
    metric_cols[0].metric("Owner uploads scanned", len(snapshot.get("videos") or []))
    metric_cols[1].metric("Owned playlists", len(snapshot.get("playlists") or []))
    no_playlist = sum(1 for item in snapshot.get("videos") or [] if not item.get("playlist_ids"))
    metric_cols[2].metric("Uploads in no playlist", no_playlist)
    if snapshot.get("format_classification_status"):
        st.caption(snapshot["format_classification_status"])

    notice = st.session_state.pop("_playlist_intel_notice", None)
    if notice:
        st.info(notice)

    _render_inventory(snapshot)
    st.divider()
    _render_ai_plan(youtube, snapshot, secrets, analytics=analytics)
    st.divider()
    _render_manual_controls(youtube, snapshot)
