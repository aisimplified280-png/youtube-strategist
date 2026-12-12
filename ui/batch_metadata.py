"""Non-chat spreadsheet and instruction-based metadata batch workspace."""
from __future__ import annotations

import hashlib

import streamlit as st

import core.batch_metadata as batch_metadata
import core.batch_instructions as batch_instructions
import youtube_analytics_connector as connector
from strategist_chat import _render_persistent_batch_jobs


def _queue_batch(store, parsed_batch: dict, instruction: str, source_type: str) -> dict:
    rows = parsed_batch.get("rows") or []
    if source_type == "text":
        # Defense in depth: even if a caller bypasses the parser UI, malformed
        # natural-language plans must never become durable worker jobs.
        batch_metadata.validate_text_batch_for_queue(parsed_batch)
    if not rows:
        raise ValueError("No valid video rows were found in this batch.")
    if len(rows) > batch_metadata.BATCH_MAX_ROWS:
        raise ValueError(
            f"A batch can contain at most {batch_metadata.BATCH_MAX_ROWS} videos. "
            "Split this request into smaller batches."
        )
    return store.enqueue_batch(
        None,
        instruction or parsed_batch.get("file_name") or "Metadata batch",
        parsed_batch,
        source_type=source_type,
    )


def render_batch_metadata(youtube, persistent_store, owner_subject: str, secrets: dict | None = None):
    """Queue metadata batch work without a chat composer or conversation history."""
    st.header("Batch Metadata")
    st.caption(
        "Apply metadata changes to multiple owner-channel videos using a spreadsheet "
        "or plain-language instructions. Each video is validated independently and "
        "published automatically only when every safety check passes."
    )
    if youtube is None:
        st.info("Connect the channel owner's YouTube account before preparing a metadata batch.")
        return
    if persistent_store is None:
        st.error("Persistent storage is unavailable. Batch jobs cannot be queued safely.")
        return

    input_mode = st.radio(
        "Batch input",
        ["Spreadsheet", "Text instructions"],
        horizontal=True,
        key="metadata_batch_input_mode",
    )

    if input_mode == "Spreadsheet":
        uploaded = st.file_uploader(
            "Upload a CSV, TSV or Excel spreadsheet",
            type=["csv", "tsv", "xlsx"],
            accept_multiple_files=False,
            key="metadata_batch_spreadsheet",
            help="Include a Video URL or Video ID column. Optional Title, Description and Tags columns can contain exact values or be left blank for AI preparation.",
        )
        if st.button(
            "Queue spreadsheet",
            type="primary",
            disabled=uploaded is None,
            key="metadata_batch_queue_spreadsheet",
        ):
            try:
                payload = uploaded.getvalue()
                parsed = batch_metadata.parse_metadata_file(uploaded.name, payload)
                parsed["file_name"] = uploaded.name
                instruction = f"Metadata spreadsheet: {uploaded.name}"
                fingerprint = hashlib.sha256(
                    uploaded.name.encode("utf-8") + b"\0" + payload
                ).hexdigest()
                if st.session_state.get("_metadata_batch_last_queued_fingerprint") == fingerprint:
                    st.warning(
                        "This exact spreadsheet was already queued in this app session. "
                        "Change the file before queuing another copy."
                    )
                else:
                    job = _queue_batch(
                        persistent_store, parsed, instruction, "spreadsheet"
                    )
                    st.session_state["_metadata_batch_last_queued_fingerprint"] = fingerprint
                    st.success(
                        f"Queued {len(parsed.get('rows') or [])} video row(s) "
                        f"for background preparation (job {str(job.get('id', ''))[:8]}). "
                        "The worker will validate and publish safe changes automatically; any failed rows will be reported separately."
                    )
                    st.rerun()
            except Exception as error:
                st.error(f"Could not queue this spreadsheet: {type(error).__name__}: {str(error)[:350]}")

    else:
        instruction = st.text_area(
            "Describe the videos and changes",
            key="metadata_batch_text_instruction",
            height=160,
            placeholder=(
                "Example: For these video URLs, improve the titles and descriptions, "
                "preserve existing tags, and keep every claim grounded in the video."
            ),
            help="Include YouTube URLs or video IDs. A batch can contain up to 25 videos.",
        )
        if st.button(
            "Parse and queue instructions",
            type="primary",
            disabled=not instruction.strip(),
            key="metadata_batch_queue_text",
        ):
            try:
                with st.spinner("Resolving owner uploads and preparing the batch plan..."):
                    channel_videos = connector.get_owner_channel_videos(youtube, limit=200)
                    plan = batch_instructions.parse_batch_instructions(
                        instruction,
                        channel_videos=channel_videos,
                        secrets=secrets or {},
                        require_llm=True,
                    )
                    parsed = batch_metadata.create_batch_from_text_plan(plan)
                    parsed["file_name"] = "Pasted batch instructions"
                    job = _queue_batch(
                        persistent_store, parsed, instruction.strip(), "text"
                    )
                st.success(
                    f"Queued {len(parsed.get('rows') or [])} video row(s) "
                    f"for background preparation (job {str(job.get('id', ''))[:8]}). "
                    "Safe rows are published automatically after validation; failed rows are isolated for attention."
                )
                st.rerun()
            except Exception as error:
                st.error(f"Could not prepare this batch: {type(error).__name__}: {str(error)[:350]}")

    st.divider()
    st.subheader("Batch jobs and results")
    st.caption(
        "Each queued batch requests a background worker immediately. An independent "
        "Supabase watchdog retries missed worker starts every two minutes. Every video "
        "is checked against live YouTube metadata before publishing and verified afterward."
    )
    _render_persistent_batch_jobs(youtube, owner_subject)
