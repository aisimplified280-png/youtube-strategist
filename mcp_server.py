"""Owner-only Model Context Protocol server for AI Simplified Lab's YouTube Strategist.

The service runs independently from Streamlit and calls the existing owner-scoped
Supabase store, encrypted YouTube OAuth vault and metadata validation layer.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
from datetime import date
from urllib.parse import urlsplit

import requests
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token as google_id_token
from googleapiclient.discovery import build
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import AnyHttpUrl
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

import youtube_analytics_connector as connector
from core.metadata.resource import _validate_resource, fetch_video_resource
from core.mcp_auth import GoogleOwnerOAuthProvider, load_youtube_credentials
from core.persistent_store import SupabasePersistentStore
from core.content_factory_store import (
    list_content_plans as _list_content_plans,
    save_content_plan as _save_content_plan,
    update_content_plan as _update_content_plan,
    list_research_sources as _list_research_sources,
    save_research_source as _save_research_source,
)


log = logging.getLogger("youtube-strategist-mcp")
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
NATIVE_ANALYTICS_METRICS = (
    "views,estimatedMinutesWatched,averageViewDuration,likes,comments,"
    "shares,subscribersGained,subscribersLost"
)


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"MCP service configuration is missing {name}.")
    return value


def _derived_metrics_allowed() -> bool:
    return os.getenv("STRATEGY_DERIVED_METRICS_ALLOWED", "").strip().lower() == "true"


def _youtube_duration_seconds(duration: str | None) -> int | None:
    """Convert a YouTube ISO-8601 duration into whole seconds."""
    if not isinstance(duration, str):
        return None
    match = re.fullmatch(
        r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?",
        duration,
    )
    if not match:
        return None
    days, hours, minutes, seconds = match.groups()
    return int(
        (int(days or 0) * 86400)
        + (int(hours or 0) * 3600)
        + (int(minutes or 0) * 60)
        + float(seconds or 0)
    )


def _validate_video_id(video_id: str) -> str:
    value = str(video_id or "").strip()
    if not VIDEO_ID_RE.fullmatch(value):
        raise ValueError("Provide a valid 11-character YouTube video ID.")
    return value


def build_metadata_proposal(before: dict, changes: dict) -> tuple[dict, list[str]]:
    """Apply only explicitly supplied title, description and tags to a writable snapshot."""
    if not isinstance(before, dict) or not isinstance(before.get("snippet"), dict):
        raise ValueError("The current YouTube metadata snapshot is incomplete.")
    if not isinstance(changes, dict) or not changes:
        raise ValueError("Provide at least one metadata field to change.")
    allowed = {"title", "description", "tags"}
    unexpected = set(changes) - allowed
    if unexpected:
        raise ValueError(
            "Only title, description, and tags can be drafted: "
            + ", ".join(sorted(unexpected))
            + "."
        )

    proposed = copy.deepcopy(before)
    snippet = proposed.setdefault("snippet", {})
    before_snippet = before["snippet"]
    changed = []
    for key, value in changes.items():
        if key == "tags":
            if not isinstance(value, list) or any(not isinstance(tag, str) for tag in value):
                raise ValueError("tags must be a list of strings.")
            value = [tag.strip() for tag in value]
        elif not isinstance(value, str):
            raise ValueError(f"{key} must be text.")
        if value != before_snippet.get(key):
            snippet[key] = value
            changed.append(key)
    if not changed:
        raise ValueError("The proposed metadata is identical to the current YouTube metadata.")

    # Keep the localized entry for the declared default language aligned with
    # the default snippet. Other translations are preserved exactly; the MCP
    # service must not invent translations or silently overwrite them.
    if any(field in changes for field in ("title", "description")):
        default_language = before_snippet.get("defaultLanguage")
        localizations = proposed.get("localizations")
        if isinstance(default_language, str) and isinstance(localizations, dict):
            default_locale = localizations.get(default_language)
            if isinstance(default_locale, dict):
                synchronized_locale = copy.deepcopy(default_locale)
                synchronized_locale["title"] = snippet.get("title", "")
                synchronized_locale["description"] = snippet.get("description", "")
                if synchronized_locale != default_locale:
                    localizations[default_language] = synchronized_locale
                    changed.append(f"localizations.{default_language}")

    connector._validate_metadata(
        {
            "title": snippet.get("title", ""),
            "description": snippet.get("description", ""),
            "tags": snippet.get("tags") or [],
        }
    )
    _validate_resource(proposed)
    return proposed, changed


class StrategistBackend:
    """Thin adapter over existing owner-scoped application services."""

    def _store(self) -> SupabasePersistentStore:
        token = get_access_token()
        if token is None:
            raise PermissionError("A verified Google owner sign-in is required.")
        owner_email = _required_env("MCP_OWNER_EMAIL").casefold()
        claims = token.claims or {}
        if str(claims.get("email") or "").casefold() != owner_email:
            raise PermissionError("This Google identity is not authorized for the configured YouTube channel.")
        subject = str(token.subject or "").strip()
        if not subject:
            raise PermissionError("The authenticated Google identity has no stable subject.")
        store = SupabasePersistentStore.worker_client(
            _required_env("SUPABASE_URL"),
            _required_env("SUPABASE_SERVICE_ROLE_KEY"),
        )
        # SupabasePersistentStore uses SHA-256(OpenID sub) as its owner key.
        store.owner_key = hashlib.sha256(subject.encode("utf-8")).hexdigest()
        return store

    def _youtube_clients(self):
        store = self._store()
        credentials = load_youtube_credentials(
            store,
            store.owner_key,
            _required_env("YOUTUBE_STRATEGIST_STATE_SECRET"),
        )
        youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
        channels = youtube.channels().list(part="id", mine=True, maxResults=50).execute()
        owned_ids = {row.get("id") for row in channels.get("items") or []}
        if connector.CHANNEL_ID not in owned_ids:
            raise PermissionError("The connected Google account does not own the configured YouTube channel.")
        return store, youtube, credentials

    def get_channel_overview(self) -> dict:
        store, youtube, _ = self._youtube_clients()
        response = youtube.channels().list(
            part="snippet,statistics",
            id=connector.CHANNEL_ID,
            maxResults=1,
        ).execute()
        rows = response.get("items") or []
        if not rows:
            raise RuntimeError("The configured YouTube channel could not be read.")
        channel = rows[0]
        stats = channel.get("statistics") or {}
        latest = store.list_strategy_runs(limit=1)
        return {
            "channel_id": connector.CHANNEL_ID,
            "channel_title": (channel.get("snippet") or {}).get("title"),
            "subscriber_count": int(stats["subscriberCount"]) if stats.get("subscriberCount") else None,
            "view_count": int(stats["viewCount"]) if stats.get("viewCount") else None,
            "video_count": int(stats["videoCount"]) if stats.get("videoCount") else None,
            "subscriber_count_hidden": stats.get("hiddenSubscriberCount") is True,
            "latest_strategy_run": {
                key: latest[0].get(key)
                for key in ("id", "cadence", "status", "started_at", "finished_at", "model_name")
            } if latest else None,
            "pending_strategy_proposals": store.count_pending_strategy_actions(),
            "pending_metadata_reviews": store.count_pending_metadata_editor_audits(),
            "data_source": "YouTube Data API v3 and owner-scoped Strategist records",
        }

    def get_latest_strategy_runs(self, limit: int = 5, cadence: str | None = None) -> dict:
        if cadence and cadence not in {"daily", "weekly", "monthly"}:
            raise ValueError("cadence must be daily, weekly, monthly, or omitted.")
        rows = self._store().list_strategy_runs(limit=max(1, min(int(limit), 10)), cadence=cadence)
        derived_allowed = _derived_metrics_allowed()
        runs = []
        for row in rows:
            item = {
                "id": row.get("id"),
                "cadence": row.get("cadence"),
                "status": row.get("status"),
                "trigger_source": row.get("trigger_source"),
                "started_at": row.get("started_at"),
                "finished_at": row.get("finished_at"),
                "model_name": row.get("model_name"),
                "error": row.get("error"),
            }
            # Do not send Analytics/Reporting-derived run payloads to an external
            # AI client until the existing YouTube approval gate is enabled.
            if derived_allowed:
                item["strategy_report"] = row.get("strategy_report")
                item["metrics_snapshot"] = row.get("metrics_snapshot")
            runs.append(item)
        return {
            "runs": runs,
            "derived_metrics_approval_enabled": derived_allowed,
            "policy_note": (
                "Native Analytics/Reporting evidence and strategy payloads are withheld from this AI client "
                "while YouTube's additional derived-metrics approval gate is disabled."
                if not derived_allowed else
                "YouTube's additional derived-metrics approval flag is enabled for this API client. "
                "Only native supplied metrics are exposed; this service does not calculate new scores."
            ),
        }

    def get_pending_review_queue(self, limit: int = 10) -> dict:
        store = self._store()
        bounded_limit = max(1, min(int(limit), 20))
        strategy = store.list_strategy_actions(status="pending_review", limit=bounded_limit)
        metadata = store.list_metadata_editor_audits(
            status="pending_review", limit=bounded_limit, include_metadata=True
        )
        derived_allowed = _derived_metrics_allowed()
        strategy_rows = []
        for row in strategy:
            item = {
                key: row.get(key)
                for key in (
                    "id", "video_id", "video_title", "priority", "action_type",
                    "classification", "status", "cadence", "confidence", "model_name",
                    "created_at", "proposed_metadata",
                )
            }
            if derived_allowed:
                item.update({
                    key: row.get(key)
                    for key in ("diagnosis", "reason", "evidence")
                })
            strategy_rows.append(item)
        return {
            "strategy_proposals": strategy_rows,
            "metadata_editor_drafts": [
                {
                    key: row.get(key)
                    for key in (
                        "id", "video_id", "video_title", "updated_parts", "status",
                        "before_metadata", "proposed_metadata", "created_at", "updated_at",
                    )
                }
                for row in metadata
            ],
            "derived_metrics_approval_enabled": derived_allowed,
            "note": "These are review items only. No proposal has been approved or published by this tool.",
        }

    def list_channel_videos(self, page_token: str | None = None, page_size: int = 50) -> dict:
        """List one page from the configured channel's owner-authorized uploads playlist."""
        if isinstance(page_size, bool):
            raise ValueError("page_size must be an integer between 1 and 50.")
        try:
            page_size = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ValueError("page_size must be an integer between 1 and 50.") from exc
        if not 1 <= page_size <= 50:
            raise ValueError("page_size must be between 1 and 50.")

        if page_token is not None and not isinstance(page_token, str):
            raise ValueError("page_token must be the opaque token returned by a previous catalog page.")
        token = page_token.strip() if page_token else None
        if token and (len(token) > 4096 or token != page_token):
            raise ValueError("page_token is invalid. Pass the exact token returned by the previous page.")

        _, youtube, _ = self._youtube_clients()
        channel_response = youtube.channels().list(
            part="contentDetails",
            id=connector.CHANNEL_ID,
            maxResults=1,
        ).execute()
        channel_rows = channel_response.get("items") or []
        if not channel_rows:
            raise RuntimeError("The configured YouTube channel could not be loaded.")
        uploads_playlist_id = (
            (channel_rows[0].get("contentDetails") or {})
            .get("relatedPlaylists", {})
            .get("uploads")
        )
        if not uploads_playlist_id:
            raise RuntimeError("YouTube did not return the configured channel's uploads playlist.")

        playlist_args = {
            "part": "contentDetails,snippet",
            "playlistId": uploads_playlist_id,
            "maxResults": page_size,
        }
        if token:
            playlist_args["pageToken"] = token
        playlist_page = youtube.playlistItems().list(**playlist_args).execute()
        playlist_items = playlist_page.get("items") or []

        video_ids = []
        invalid_playlist_item_count = 0
        for item in playlist_items:
            video_id = ((item.get("contentDetails") or {}).get("videoId"))
            if not video_id:
                invalid_playlist_item_count += 1
                continue
            try:
                valid_id = _validate_video_id(video_id)
            except ValueError:
                invalid_playlist_item_count += 1
                continue
            if valid_id not in video_ids:
                video_ids.append(valid_id)

        video_rows_by_id = {}
        not_owned_video_ids = []
        if video_ids:
            details_response = youtube.videos().list(
                part="snippet,contentDetails,statistics,status",
                id=",".join(video_ids),
                maxResults=50,
            ).execute()
            for row in details_response.get("items") or []:
                video_id = row.get("id")
                snippet = row.get("snippet") or {}
                if not video_id:
                    continue
                # Fail closed even though IDs came from the owner's uploads playlist.
                if snippet.get("channelId") != connector.CHANNEL_ID:
                    not_owned_video_ids.append(video_id)
                    continue
                video_rows_by_id[video_id] = row

        unavailable_video_ids = [
            video_id for video_id in video_ids
            if video_id not in video_rows_by_id and video_id not in not_owned_video_ids
        ]
        videos = []
        for video_id in video_ids:
            row = video_rows_by_id.get(video_id)
            if row is None:
                continue
            snippet = row.get("snippet") or {}
            details = row.get("contentDetails") or {}
            statistics = row.get("statistics") or {}
            status = row.get("status") or {}
            tags_present = "tags" in snippet
            tags = snippet.get("tags") if isinstance(snippet.get("tags"), list) else []
            duration = details.get("duration")
            videos.append({
                "video_id": video_id,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "title": snippet.get("title"),
                "published_at": snippet.get("publishedAt"),
                "duration": duration,
                "duration_seconds": _youtube_duration_seconds(duration),
                "view_count": int(statistics["viewCount"]) if statistics.get("viewCount") is not None else None,
                "like_count": int(statistics["likeCount"]) if statistics.get("likeCount") is not None else None,
                "comment_count": int(statistics["commentCount"]) if statistics.get("commentCount") is not None else None,
                "privacy_status": status.get("privacyStatus"),
                "category_id": snippet.get("categoryId"),
                "default_language": snippet.get("defaultLanguage"),
                "description_length": len(str(snippet.get("description") or "")),
                "tags_field_returned": tags_present,
                "tags": tags,
                "channel_id": snippet.get("channelId"),
            })

        next_page_token = playlist_page.get("nextPageToken")
        page_info = playlist_page.get("pageInfo") or {}
        return {
            "channel_id": connector.CHANNEL_ID,
            "uploads_playlist_id": uploads_playlist_id,
            "total_results": page_info.get("totalResults"),
            "results_per_page": page_info.get("resultsPerPage"),
            "playlist_items_seen": len(playlist_items),
            "videos_returned": len(videos),
            "invalid_playlist_item_count": invalid_playlist_item_count,
            "unavailable_video_ids": unavailable_video_ids,
            "not_owned_video_ids": not_owned_video_ids,
            "videos": videos,
            "next_page_token": next_page_token,
            "is_last_page": not bool(next_page_token),
            "pagination_note": (
                "Continue calling list_channel_videos with next_page_token unchanged until it is null. "
                "Declare the catalog complete only after every page has been processed and the cumulative "
                "unique video IDs have been compared with total_results."
            ),
            "data_source": "Owner-authorized YouTube uploads playlist and YouTube Data API v3",
        }

    def get_video_metadata(self, video_id: str) -> dict:
        video_id = _validate_video_id(video_id)
        _, youtube, _ = self._youtube_clients()
        metadata = fetch_video_resource(youtube, video_id)
        return {
            "video_id": video_id,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "metadata": metadata,
        }

    def get_video_analytics(self, video_id: str, start_date: str, end_date: str) -> dict:
        if not _derived_metrics_allowed():
            raise PermissionError(
                "Private YouTube Analytics/Reporting metrics are not exposed to external AI clients "
                "until YouTube approves the additional derived-metrics use case and the existing "
                "STRATEGY_DERIVED_METRICS_ALLOWED flag is enabled."
            )
        video_id = _validate_video_id(video_id)
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except (TypeError, ValueError) as exc:
            raise ValueError("Dates must use YYYY-MM-DD format.") from exc
        if end < start:
            raise ValueError("end_date must be on or after start_date.")
        if (end - start).days > 364:
            raise ValueError("The requested range cannot exceed 365 days.")
        if end > date.today():
            raise ValueError("end_date cannot be in the future.")

        _, youtube, credentials = self._youtube_clients()
        fetch_video_resource(youtube, video_id)
        analytics = build("youtubeAnalytics", "v2", credentials=credentials, cache_discovery=False)
        response = analytics.reports().query(
            ids="channel==MINE",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics=NATIVE_ANALYTICS_METRICS,
            dimensions="day",
            filters=f"video=={video_id}",
            sort="day",
            maxResults=366,
        ).execute()
        return {
            "video_id": video_id,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "column_headers": response.get("columnHeaders") or [],
            "rows": response.get("rows") or [],
            "row_count": len(response.get("rows") or []),
            "metric_note": "Native YouTube Analytics values returned as supplied. No derived scores or causal claims calculated.",
        }

    def create_metadata_review_proposal(
        self,
        video_id: str,
        title: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
    ) -> dict:
        video_id = _validate_video_id(video_id)
        changes = {}
        if title is not None:
            changes["title"] = title
        if description is not None:
            changes["description"] = description
        if tags is not None:
            changes["tags"] = tags
        if not changes:
            raise ValueError("Supply at least one of title, description, or tags.")

        store, youtube, _ = self._youtube_clients()
        before = fetch_video_resource(youtube, video_id)
        proposed, changed_fields = build_metadata_proposal(before, changes)
        digest = connector.metadata_proposal_digest(video_id, before, proposed)
        existing = store.list_metadata_editor_audits(
            status="pending_review", video_id=video_id, limit=10, include_metadata=False
        )
        for row in existing:
            if row.get("approval_digest") == digest:
                return {
                    "draft_id": row.get("id"),
                    "video_id": video_id,
                    "status": "pending_review",
                    "updated_fields": changed_fields,
                    "duplicate": True,
                    "published": False,
                    "message": "The identical proposal is already waiting for owner review.",
                }

        created = store.create_metadata_editor_audit(
            {
                "video_id": video_id,
                "video_title": (proposed.get("snippet") or {}).get("title", ""),
                "before_metadata": before,
                "proposed_metadata": proposed,
                "updated_parts": (
                    ["snippet", "localizations"]
                    if proposed.get("localizations") != before.get("localizations")
                    else ["snippet"]
                ),
                "approval_digest": digest,
                "status": "pending_review",
                "result": {
                    "source": "gemini_mcp",
                    "staging_note": "Draft created for explicit owner review. No YouTube metadata was changed.",
                },
            }
        )
        return {
            "draft_id": created.get("id"),
            "video_id": video_id,
            "status": "pending_review",
            "updated_fields": changed_fields,
            "duplicate": False,
            "published": False,
            "message": "Saved to the existing Metadata Editor review queue. Owner approval is required before publishing.",
        }


    def list_content_roadmap(self, limit: int = 50, stage: str | None = None) -> dict:
        """Read this owner's persistent production roadmap."""
        return _list_content_plans(self._store(), limit=limit, stage=stage)

    def save_content_plan(
        self,
        title: str,
        target_format: str = "long",
        notes: str = "",
        hook_text: str = "",
        script: str = "",
        storyboard: list[dict] | None = None,
        visual_direction: str = "",
        voiceover_language: str = "en",
        thumbnail_brief: str = "",
        metadata_package: dict | None = None,
        research_sources: list[dict] | None = None,
        drive_folder_url: str | None = None,
        drive_script_url: str | None = None,
        drive_assets_url: str | None = None,
        drive_video_url: str | None = None,
        planned_publish_date: str = "",
        estimated_duration_seconds: int | None = None,
        stage: str = "idea",
        plan_id: str | None = None,
    ) -> dict:
        """Save or update a researched production brief. Never approves or publishes."""
        fields = {
            "title": title,
            "target_format": target_format,
            "notes": notes,
            "hook_text": hook_text,
            "script": script,
            "storyboard": storyboard,
            "visual_direction": visual_direction,
            "voiceover_language": voiceover_language,
            "thumbnail_brief": thumbnail_brief,
            "metadata_package": metadata_package,
            "research_sources": research_sources,
            "drive_folder_url": drive_folder_url,
            "drive_script_url": drive_script_url,
            "drive_assets_url": drive_assets_url,
            "drive_video_url": drive_video_url,
            "planned_publish_date": planned_publish_date,
            "estimated_duration_seconds": estimated_duration_seconds,
            "stage": stage,
        }
        return _save_content_plan(
            self._store(),
            {key: value for key, value in fields.items() if value is not None},
            plan_id=plan_id,
        )

    def update_content_plan(self, plan_id: str, fields: dict) -> dict:
        """Update an existing pre-publication content plan without changing owner approvals."""
        return _update_content_plan(self._store(), plan_id, fields)

    def list_research_radar(self, limit: int = 50) -> dict:
        """Read saved Gemini research sources."""
        return _list_research_sources(self._store(), limit=limit)

    def save_research_radar_source(
        self,
        title: str,
        source_url: str,
        category: str,
        summary: str,
        source_date: str = "",
        channel_relevance: str = "",
        video_angles: list[dict] | None = None,
    ) -> dict:
        """Save a dated, source-linked research note to the persistent Research Radar."""
        return _save_research_source(
            self._store(),
            title=title,
            source_url=source_url,
            category=category,
            summary=summary,
            source_date=source_date,
            channel_relevance=channel_relevance,
            video_angles=video_angles,
        )


backend = StrategistBackend()
PUBLIC_BASE_URL = os.getenv("MCP_PUBLIC_BASE_URL", "http://localhost:8080").strip().rstrip("/")
RESOURCE_URL = f"{PUBLIC_BASE_URL}/mcp"
OWNER_EMAIL = os.getenv("MCP_OWNER_EMAIL", "").strip().casefold()
SCOPES = ["channel.read", "metadata.draft", "content.plan"]

oauth_provider = GoogleOwnerOAuthProvider(
    base_url=PUBLIC_BASE_URL,
    resource_url=RESOURCE_URL,
    google_client_id=os.getenv("MCP_GOOGLE_CLIENT_ID", ""),
    google_client_secret=os.getenv("MCP_GOOGLE_CLIENT_SECRET", ""),
    owner_email=OWNER_EMAIL,
    token_signing_secret=os.getenv("MCP_TOKEN_SIGNING_SECRET", ""),
)
auth_settings = AuthSettings(
    issuer_url=AnyHttpUrl(PUBLIC_BASE_URL),
    resource_server_url=AnyHttpUrl(RESOURCE_URL),
    required_scopes=["channel.read"],
    scopes_supported=SCOPES,
    client_registration_options=ClientRegistrationOptions(
        enabled=True,
        valid_scopes=SCOPES,
        default_scopes=SCOPES,
    ),
    validate_token_resource=True,
)

mcp = MCPServer(
    name="ai-simplified-lab-youtube-strategist",
    title="AI Simplified Lab YouTube Strategist",
    description="Owner-only YouTube intelligence, metadata review, persistent content planning, and research tools.",
    instructions=(
        "Only use this service for AI Simplified Lab, owned by the authenticated Google account. "
        "For a complete catalog audit, call list_channel_videos repeatedly, passing each next_page_token "
        "unchanged until it is null; count unique video IDs across every page and compare with total_results. "
        "Use get_video_metadata to validate individual candidates before proposing changes. "
        "Read tools do not change YouTube. create_metadata_review_proposal writes only a pending "
        "review draft in the existing Metadata Editor; it does not approve or publish. "
        "Use save_research_radar_source and save_content_plan to persist dated research and production briefs "
        "in this owner's existing Content Factory memory; use list_research_radar and list_content_roadmap "
        "to read them. Gemini cannot set owner approval, upload, schedule, or publishing fields. "
        "Private Analytics/Reporting metrics are withheld unless the configured YouTube policy gate is enabled. "
        "There is no publishing or approval tool."
    ),
    version="1.0.0",
    auth_server_provider=oauth_provider,
    auth=auth_settings,
)

READ_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    open_world_hint=False,
)


def _require_scope(scope: str) -> None:
    token = get_access_token()
    if token is None:
        raise ToolError("A verified owner Google sign-in is required.")
    if scope not in token.scopes:
        raise ToolError(f"The {scope} permission was not granted. Reconnect and allow this permission.")


@mcp.tool(title="Get channel overview", annotations=READ_ANNOTATIONS)
def get_channel_overview() -> dict:
    """Read channel totals and pending Strategist/Metadata Editor review counts."""
    _require_scope("channel.read")
    return backend.get_channel_overview()


@mcp.tool(title="Get latest Strategist runs", annotations=READ_ANNOTATIONS)
def get_latest_strategy_runs(limit: int = 5, cadence: str | None = None) -> dict:
    """Read recent daily, weekly or monthly Channel Strategist run status."""
    _require_scope("channel.read")
    return backend.get_latest_strategy_runs(limit=limit, cadence=cadence)


@mcp.tool(title="Get pending review queue", annotations=READ_ANNOTATIONS)
def get_pending_review_queue(limit: int = 10) -> dict:
    """Read pending Channel Strategist proposals and Metadata Editor drafts."""
    _require_scope("channel.read")
    return backend.get_pending_review_queue(limit=limit)


@mcp.tool(title="List channel videos", annotations=READ_ANNOTATIONS)
def list_channel_videos(page_token: str | None = None, page_size: int = 50) -> dict:
    """List a paginated page of all owner-uploaded videos, with public metadata and statistics."""
    _require_scope("channel.read")
    return backend.list_channel_videos(page_token=page_token, page_size=page_size)


@mcp.tool(title="Get video metadata", annotations=READ_ANNOTATIONS)
def get_video_metadata(video_id: str) -> dict:
    """Read current editable metadata for one video owned by AI Simplified Lab."""
    _require_scope("channel.read")
    return backend.get_video_metadata(video_id)


@mcp.tool(title="Get video analytics", annotations=READ_ANNOTATIONS)
def get_video_analytics(video_id: str, start_date: str, end_date: str) -> dict:
    """Read native daily YouTube Analytics metrics only when the existing policy gate allows AI use."""
    _require_scope("channel.read")
    return backend.get_video_analytics(video_id, start_date, end_date)


@mcp.tool(
    title="Create metadata review proposal",
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def create_metadata_review_proposal(
    video_id: str,
    title: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
) -> dict:
    """Stage title, description or tags in the existing owner-review queue. This tool never publishes."""
    _require_scope("metadata.draft")
    return backend.create_metadata_review_proposal(
        video_id=video_id,
        title=title,
        description=description,
        tags=tags,
    )



@mcp.tool(title="List content roadmap", annotations=READ_ANNOTATIONS)
def list_content_roadmap(limit: int = 50, stage: str | None = None) -> dict:
    """Read persistent production plans and their current owner-review stage."""
    _require_scope("channel.read")
    return backend.list_content_roadmap(limit=limit, stage=stage)


@mcp.tool(
    title="Save content production plan",
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def save_content_plan(
    title: str,
    target_format: str = "long",
    notes: str = "",
    hook_text: str = "",
    script: str = "",
    storyboard: list[dict] | None = None,
    visual_direction: str = "",
    voiceover_language: str = "en",
    thumbnail_brief: str = "",
    metadata_package: dict | None = None,
    research_sources: list[dict] | None = None,
    drive_folder_url: str | None = None,
    drive_script_url: str | None = None,
    drive_assets_url: str | None = None,
    drive_video_url: str | None = None,
    planned_publish_date: str = "",
    estimated_duration_seconds: int | None = None,
    stage: str = "idea",
    plan_id: str | None = None,
) -> dict:
    """Persist a researched script/storyboard/thumbnail/metadata brief. This tool never approves or publishes."""
    _require_scope("content.plan")
    return backend.save_content_plan(
        title=title,
        target_format=target_format,
        notes=notes,
        hook_text=hook_text,
        script=script,
        storyboard=storyboard,
        visual_direction=visual_direction,
        voiceover_language=voiceover_language,
        thumbnail_brief=thumbnail_brief,
        metadata_package=metadata_package,
        research_sources=research_sources,
        drive_folder_url=drive_folder_url,
        drive_script_url=drive_script_url,
        drive_assets_url=drive_assets_url,
        drive_video_url=drive_video_url,
        planned_publish_date=planned_publish_date,
        estimated_duration_seconds=estimated_duration_seconds,
        stage=stage,
        plan_id=plan_id,
    )


@mcp.tool(
    title="Update content production plan",
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def update_content_plan(plan_id: str, fields: dict) -> dict:
    """Update a saved pre-publication plan. Owner approval and upload fields are immutable."""
    _require_scope("content.plan")
    return backend.update_content_plan(plan_id=plan_id, fields=fields)


@mcp.tool(title="List research radar", annotations=READ_ANNOTATIONS)
def list_research_radar(limit: int = 50) -> dict:
    """Read dated, source-linked research notes saved by the content-planning workflow."""
    _require_scope("channel.read")
    return backend.list_research_radar(limit=limit)


@mcp.tool(
    title="Save research radar source",
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def save_research_radar_source(
    title: str,
    source_url: str,
    category: str,
    summary: str,
    source_date: str = "",
    channel_relevance: str = "",
    video_angles: list[dict] | None = None,
) -> dict:
    """Save a dated external source and video angles to the owner's persistent Research Radar."""
    _require_scope("content.plan")
    return backend.save_research_radar_source(
        title=title,
        source_url=source_url,
        category=category,
        summary=summary,
        source_date=source_date,
        channel_relevance=channel_relevance,
        video_angles=video_angles,
    )


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request):
    """Unauthenticated liveness endpoint; no channel data or configuration is returned."""
    return JSONResponse({"ok": True, "service": "youtube-strategist-mcp", "version": "1.0.0"})


@mcp.custom_route("/oauth/google/callback", methods=["GET"])
async def google_oauth_callback(request: Request):
    """Complete Google OIDC login for the single configured YouTube channel owner."""
    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "")
    error = request.query_params.get("error", "")
    if error or not code or not state:
        oauth_provider.discard_pending_login(state)
        return HTMLResponse(
            "Google sign-in was not completed. Close this tab and reconnect from Gemini.",
            status_code=400,
        )

    pending = oauth_provider.pending_login(state)
    if pending is None:
        return HTMLResponse(
            "This sign-in request expired or was already used. Reconnect from Gemini.",
            status_code=400,
        )

    try:
        response = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": _required_env("MCP_GOOGLE_CLIENT_ID"),
                "client_secret": _required_env("MCP_GOOGLE_CLIENT_SECRET"),
                "redirect_uri": oauth_provider.google_redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=20,
        )
        response.raise_for_status()
        token_data = response.json()
        raw_id_token = token_data.get("id_token")
        if not raw_id_token:
            raise ValueError("Google did not return an OpenID Connect ID token.")
        claims = google_id_token.verify_oauth2_token(
            raw_id_token,
            GoogleAuthRequest(),
            _required_env("MCP_GOOGLE_CLIENT_ID"),
        )
        if claims.get("nonce") != pending.get("nonce"):
            raise PermissionError("Google sign-in nonce validation failed.")
        redirect_uri = await oauth_provider.finish_google_login(state, claims)
        return RedirectResponse(redirect_uri, status_code=302)
    except Exception as exc:
        oauth_provider.discard_pending_login(state)
        # Never log OAuth codes, tokens, email addresses, or provider response bodies.
        log.warning("MCP Google OAuth callback rejected (%s).", type(exc).__name__)
        return HTMLResponse(
            "Google sign-in could not be verified for this YouTube Strategist owner. "
            "Close this tab and reconnect from Gemini.",
            status_code=403,
        )


base_host = urlsplit(PUBLIC_BASE_URL).netloc
if not base_host:
    raise RuntimeError("MCP_PUBLIC_BASE_URL must be a valid absolute URL.")
host_name = urlsplit(PUBLIC_BASE_URL).hostname or base_host
host_wildcard = f"[{host_name}]:*" if ":" in host_name else f"{host_name}:*"
allowed_origins = [
    item.strip()
    for item in os.getenv(
        "MCP_ALLOWED_ORIGINS",
        "https://gemini.google.com,https://gemini.googleusercontent.com",
    ).split(",")
    if item.strip()
]
transport_security = TransportSecuritySettings(
    allowed_hosts=[base_host, host_wildcard],
    allowed_origins=allowed_origins,
)
app = mcp.streamable_http_app(
    json_response=True,
    stateless_http=True,
    transport_security=transport_security,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Last-Event-ID",
        "Mcp-Method",
        "Mcp-Name",
        "Mcp-Protocol-Version",
        "Mcp-Session-Id",
    ],
    expose_headers=["Mcp-Session-Id", "WWW-Authenticate"],
)
