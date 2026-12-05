"""Owner-scoped YouTube playlist inventory, recommendation validation and guarded writes.

AI categorization is deliberately a separate, policy-gated operation. Playlist reads and
explicit owner-initiated playlist edits remain available without that approval.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, timedelta
from typing import Any

from youtube_analytics_connector import CHANNEL_ID


VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
ALLOWED_ACTIONS = {
    "add_to_playlist",
    "move_between_playlists",
    "remove_from_playlist",
    "create_playlist",
    "rename_playlist",
    "update_playlist_description",
    "reorder_playlist",
}
PRIVACY_STATES = {"private", "unlisted", "public"}


def _pages(resource, item_key: str, **params) -> list[dict[str, Any]]:
    """Read every page returned by a YouTube list resource."""
    items: list[dict[str, Any]] = []
    token = None
    while True:
        request_params = dict(params)
        if token:
            request_params["pageToken"] = token
        response = resource.list(**request_params).execute()
        items.extend(response.get(item_key) or [])
        token = response.get("nextPageToken")
        if not token:
            return items


def _duration_seconds(value: str) -> int | None:
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", str(value or ""))
    if not match:
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _format_label(duration_seconds: int | None, creator_content_type: str | None = None) -> str:
    content_type = str(creator_content_type or "").strip().upper()
    if content_type == "SHORTS":
        return "YouTube Short (Analytics-confirmed)"
    if content_type == "VIDEO_ON_DEMAND":
        if duration_seconds is None:
            return "Video on demand (Analytics-confirmed; duration unavailable)"
        if duration_seconds > 180:
            return "Long-form video (Analytics-confirmed)"
        return "Standard video under 3 minutes (Analytics-confirmed)"
    if content_type == "LIVE_STREAM":
        return "Live stream (Analytics-confirmed)"
    if content_type == "STORY":
        return "Story (Analytics-confirmed)"
    if duration_seconds is None:
        return "Format unavailable"
    if duration_seconds > 180:
        return "Long-form by duration; content type unavailable"
    return "Under 3 minutes (Shorts status unconfirmed)"


def _fetch_creator_content_types(analytics, video_ids: list[str]) -> tuple[dict[str, str], str]:
    """Use the owner's raw Analytics dimension to distinguish Shorts from VOD uploads."""
    if analytics is None or not video_ids:
        return {}, "Analytics client unavailable; short-format classification is unconfirmed."
    from youtube_analytics_connector import _query_analytics

    today = date.today()
    end = today - timedelta(days=1)
    start = end - timedelta(days=364)
    result: dict[str, str] = {}
    try:
        for offset in range(0, len(video_ids), 500):
            batch = video_ids[offset:offset + 500]
            rows = _query_analytics(
                analytics,
                start.isoformat(),
                end.isoformat(),
                "views",
                video_ids=batch,
                dimensions="video,creatorContentType",
                max_results=500,
            )
            for row in rows:
                video_id = str(row.get("video") or "")
                content_type = str(row.get("creatorContentType") or "").strip().upper()
                if video_id in batch and content_type:
                    result[video_id] = content_type
        return result, f"Creator content type returned for {len(result)} of {len(video_ids)} uploads."
    except Exception as error:
        return result, f"Analytics format classification unavailable: {type(error).__name__}."


def fetch_owner_uploads(youtube, analytics=None) -> tuple[str, str, list[dict[str, Any]], str]:
    """Fetch the complete uploads playlist and owner video metadata."""
    if youtube is None:
        raise ValueError("Connect the owner YouTube account before scanning uploads.")
    channel_response = youtube.channels().list(
        part="contentDetails", id=CHANNEL_ID, maxResults=1
    ).execute()
    channels = channel_response.get("items") or []
    if not channels or channels[0].get("id") != CHANNEL_ID:
        raise RuntimeError("The connected account did not resolve to the configured owner channel.")
    uploads_id = (
        (channels[0].get("contentDetails") or {})
        .get("relatedPlaylists", {})
        .get("uploads")
    )
    if not uploads_id:
        raise RuntimeError("YouTube did not return the configured channel's uploads playlist.")

    upload_items = _pages(
        youtube.playlistItems(),
        "items",
        part="contentDetails",
        playlistId=uploads_id,
        maxResults=50,
    )
    video_ids = list(dict.fromkeys(
        str((item.get("contentDetails") or {}).get("videoId") or "")
        for item in upload_items
        if VIDEO_ID_RE.fullmatch(str((item.get("contentDetails") or {}).get("videoId") or ""))
    ))
    details: dict[str, dict[str, Any]] = {}
    for offset in range(0, len(video_ids), 50):
        batch = video_ids[offset:offset + 50]
        response = youtube.videos().list(
            part="snippet,contentDetails,status",
            id=",".join(batch),
            maxResults=50,
        ).execute()
        for item in response.get("items") or []:
            snippet = item.get("snippet") or {}
            if item.get("id") and snippet.get("channelId") == CHANNEL_ID:
                details[str(item["id"])] = item

    creator_types, classification_status = _fetch_creator_content_types(analytics, video_ids)
    videos = []
    for video_id in video_ids:
        item = details.get(video_id)
        if not item:
            continue
        snippet = item.get("snippet") or {}
        duration = _duration_seconds((item.get("contentDetails") or {}).get("duration", ""))
        creator_content_type = creator_types.get(video_id)
        videos.append({
            "video_id": video_id,
            "title": str(snippet.get("title") or "Untitled video"),
            "description": str(snippet.get("description") or ""),
            "tags": [str(tag) for tag in (snippet.get("tags") or []) if str(tag).strip()],
            "category_id": str(snippet.get("categoryId") or ""),
            "published_at": str(snippet.get("publishedAt") or ""),
            "duration_seconds": duration,
            "creator_content_type": creator_content_type,
            "format_label": _format_label(duration, creator_content_type),
            "url": f"https://www.youtube.com/watch?v={video_id}",
        })
    return CHANNEL_ID, str(uploads_id), videos, classification_status


def fetch_owned_playlists(
    youtube,
    channel_id: str = CHANNEL_ID,
    *,
    exclude_playlist_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Return playlists owned by this channel only; skip system-managed upload shelves."""
    if channel_id != CHANNEL_ID:
        raise ValueError("Playlist inventory is restricted to the configured owner channel.")
    excluded = set(exclude_playlist_ids or set())
    rows = _pages(
        youtube.playlists(),
        "items",
        part="id,snippet,status,contentDetails",
        mine=True,
        maxResults=50,
    )
    result = []
    for item in rows:
        snippet = item.get("snippet") or {}
        playlist_id = str(item.get("id") or "")
        if (
            snippet.get("channelId") != channel_id
            or not playlist_id
            or playlist_id in excluded
        ):
            continue
        result.append({
            "playlist_id": playlist_id,
            "title": str(snippet.get("title") or "Untitled playlist"),
            "description": str(snippet.get("description") or ""),
            "privacy_status": str((item.get("status") or {}).get("privacyStatus") or "unknown"),
            "item_count": int((item.get("contentDetails") or {}).get("itemCount") or 0),
            "channel_id": str(snippet.get("channelId") or ""),
        })
    return result


def fetch_playlist_items(youtube, playlist_id: str) -> list[dict[str, Any]]:
    """Read all items in one playlist, retaining playlistItem IDs for safe deletion."""
    if not playlist_id:
        raise ValueError("A playlist ID is required.")
    rows = _pages(
        youtube.playlistItems(),
        "items",
        part="id,snippet,contentDetails",
        playlistId=playlist_id,
        maxResults=50,
    )
    result = []
    for item in rows:
        snippet = item.get("snippet") or {}
        resource_id = snippet.get("resourceId") or {}
        video_id = str(
            (item.get("contentDetails") or {}).get("videoId")
            or resource_id.get("videoId")
            or ""
        )
        if not item.get("id") or not video_id:
            continue
        result.append({
            "playlist_item_id": str(item["id"]),
            "playlist_id": playlist_id,
            "video_id": video_id,
            "title": str(snippet.get("title") or ""),
            "position": int(snippet.get("position") or 0),
        })
    return result


def collect_playlist_snapshot(youtube, analytics=None) -> dict[str, Any]:
    """Build a live, in-memory catalogue and playlist membership snapshot."""
    channel_id, uploads_playlist_id, videos, classification_status = fetch_owner_uploads(youtube, analytics)
    playlists = fetch_owned_playlists(
        youtube,
        channel_id,
        exclude_playlist_ids={uploads_playlist_id},
    )
    video_ids = {item["video_id"] for item in videos}
    memberships: dict[str, list[str]] = {video_id: [] for video_id in video_ids}
    playlist_items: dict[str, list[dict[str, Any]]] = {}
    external_items: dict[str, int] = {}

    for playlist in playlists:
        items = fetch_playlist_items(youtube, playlist["playlist_id"])
        playlist_items[playlist["playlist_id"]] = items
        external_items[playlist["playlist_id"]] = 0
        for item in items:
            video_id = item["video_id"]
            if video_id in video_ids:
                memberships[video_id].append(playlist["playlist_id"])
            else:
                external_items[playlist["playlist_id"]] += 1

    for video in videos:
        video["playlist_ids"] = memberships.get(video["video_id"], [])

    return {
        "channel_id": channel_id,
        "uploads_playlist_id": uploads_playlist_id,
        "format_classification_status": classification_status,
        "videos": videos,
        "playlists": playlists,
        "playlist_items": playlist_items,
        "external_items": external_items,
        "video_count": len(videos),
    }


def estimate_action_quota(action: dict[str, Any]) -> int:
    """Estimate documented YouTube Data API quota units for the proposed writes."""
    kind = str(action.get("action") or "")
    count = len(action.get("video_ids") or [])
    if kind == "create_playlist":
        return 50 + (50 * count)
    if kind == "add_to_playlist" or kind == "remove_from_playlist":
        return 50 * count
    if kind == "move_between_playlists":
        return 100 * count
    if kind == "reorder_playlist":
        return 50 * count
    if kind in {"rename_playlist", "update_playlist_description"}:
        return 50
    return 0


def _extract_json(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("The playlist assistant did not return a JSON plan.")
        text = text[start:end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("The playlist assistant returned an invalid plan.")
    return parsed


def validate_recommendation_plan(plan: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """Reject invented IDs, unsupported operations, malformed new playlists and unsafe moves."""
    if not isinstance(plan, dict):
        raise ValueError("Playlist plan must be an object.")
    videos = {str(row["video_id"]): row for row in snapshot.get("videos") or []}
    playlists = {str(row["playlist_id"]): row for row in snapshot.get("playlists") or []}
    membership = {
        str(row["video_id"]): set(row.get("playlist_ids") or [])
        for row in snapshot.get("videos") or []
    }
    # The playlist-items inventory is authoritative for add/remove actions.
    # Prefer it when present so stale per-video membership summaries cannot
    # disagree with the exact playlist entries used for deletion.
    playlist_items = snapshot.get("playlist_items") or {}
    if playlist_items:
        membership = {video_id: set() for video_id in videos}
        for playlist_id, items in playlist_items.items():
            for item in items or []:
                video_id = str(item.get("video_id") or "")
                if video_id in videos:
                    membership[video_id].add(str(playlist_id))
    raw_actions = plan.get("actions")
    if not isinstance(raw_actions, list):
        raise ValueError("Playlist plan must include an actions list.")

    actions = []
    for index, raw in enumerate(raw_actions, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"Playlist action {index} is not an object.")
        kind = str(raw.get("action") or "").strip()
        if kind not in ALLOWED_ACTIONS:
            raise ValueError(f"Playlist action {index} uses an unsupported operation.")
        action = dict(raw)
        action["action"] = kind
        action["action_id"] = str(raw.get("action_id") or f"playlist-action-{index}")
        raw_ids = raw.get("video_ids") or []
        if not isinstance(raw_ids, list):
            raise ValueError(f"Playlist action {index} has invalid video IDs.")
        ids = list(dict.fromkeys(str(value) for value in raw_ids))
        if any(not VIDEO_ID_RE.fullmatch(value) or value not in videos for value in ids):
            raise ValueError(f"Playlist action {index} references a video outside the owner catalogue.")
        action["video_ids"] = ids

        if kind == "create_playlist":
            title = " ".join(str(raw.get("title") or "").split())
            description = str(raw.get("description") or "").strip()
            privacy = str(raw.get("privacy_status") or "private").lower()
            if not title or len(title) > 150:
                raise ValueError("A new playlist needs a title of 1–150 characters.")
            if len(description) > 5000:
                raise ValueError("The proposed playlist description exceeds 5,000 characters.")
            if privacy not in PRIVACY_STATES:
                raise ValueError("New playlist visibility must be private, unlisted or public.")
            if privacy != "private":
                raise ValueError("AI-created playlists must be private; the owner can change visibility later.")
            if len(ids) < 3:
                raise ValueError("A new playlist needs at least three owner videos to justify creation.")
            if any(title.casefold() == item["title"].casefold() for item in playlists.values()):
                raise ValueError("The proposed new playlist title already exists.")
            action.update({"title": title, "description": description, "privacy_status": privacy})
        elif kind in {"add_to_playlist", "remove_from_playlist", "rename_playlist", "update_playlist_description", "reorder_playlist"}:
            playlist_id = str(raw.get("playlist_id") or "")
            if playlist_id not in playlists:
                raise ValueError(f"Playlist action {index} targets a playlist not owned by this channel.")
            action["playlist_id"] = playlist_id
            if kind == "add_to_playlist":
                action["video_ids"] = [
                    video_id for video_id in ids
                    if playlist_id not in membership.get(video_id, set())
                ]
            elif kind == "remove_from_playlist":
                present_ids = [
                    video_id for video_id in ids
                    if playlist_id in membership.get(video_id, set())
                ]
                action["already_absent_video_ids"] = [
                    video_id for video_id in ids if video_id not in present_ids
                ]
                action["video_ids"] = present_ids
            elif kind == "rename_playlist":
                new_title = " ".join(str(raw.get("new_title") or "").split())
                if not new_title or len(new_title) > 150:
                    raise ValueError("A playlist rename needs a title of 1–150 characters.")
                if any(
                    other_id != playlist_id and new_title.casefold() == row["title"].casefold()
                    for other_id, row in playlists.items()
                ):
                    raise ValueError("Another playlist already uses this title.")
                action["new_title"] = new_title
            elif kind == "update_playlist_description":
                description = str(raw.get("new_description") or "").strip()
                if len(description) > 5000:
                    raise ValueError("The proposed playlist description exceeds 5,000 characters.")
                action["new_description"] = description
            elif kind == "reorder_playlist":
                current_items = (snapshot.get("playlist_items") or {}).get(playlist_id, [])
                current_ids = [str(item.get("video_id") or "") for item in current_items]
                if any(video_id not in videos for video_id in current_ids):
                    raise ValueError("This playlist contains external videos; automated reordering is disabled to preserve them.")
                if len(current_ids) < 2 or len(ids) != len(current_ids) or set(ids) != set(current_ids):
                    raise ValueError("A reorder must specify every owner video in this playlist exactly once.")
                action["video_ids"] = ids
        elif kind == "move_between_playlists":
            source_id = str(raw.get("source_playlist_id") or "")
            target_id = str(raw.get("playlist_id") or "")
            if source_id not in playlists or target_id not in playlists or source_id == target_id:
                raise ValueError(f"Playlist action {index} has an invalid source or destination.")
            if not ids or any(source_id not in membership.get(video_id, set()) for video_id in ids):
                raise ValueError(f"Playlist action {index} tries to move a video that is not in the source playlist.")
            action["source_playlist_id"] = source_id
            action["playlist_id"] = target_id
            action["video_ids"] = [
                video_id for video_id in ids
                if target_id not in membership.get(video_id, set())
            ] or ids
        if kind in {"add_to_playlist", "remove_from_playlist", "move_between_playlists"} and not action["video_ids"]:
            continue
        action["reason"] = str(raw.get("reason") or "No explanation was supplied.")[:700]
        actions.append(action)

    unassigned = plan.get("unassigned_video_ids") or []
    if not isinstance(unassigned, list) or any(
        str(video_id) not in videos for video_id in unassigned
    ):
        raise ValueError("The plan's unassigned-video list contains an unknown video.")
    return {
        "summary": str(plan.get("summary") or "Playlist restructuring suggestions are ready.")[:1200],
        "actions": actions,
        "unassigned_video_ids": list(dict.fromkeys(str(value) for value in unassigned)),
    }


def generate_playlist_recommendations(snapshot: dict[str, Any], secrets: dict[str, Any]) -> dict[str, Any]:
    """Create owner-only editorial grouping suggestions; caller must enforce policy approval."""
    from core.llm import LLMRouter

    video_rows = []
    for row in snapshot.get("videos") or []:
        video_rows.append({
            "video_id": row["video_id"],
            "title": row["title"],
            "description": row["description"][:450],
            "tags": row["tags"][:12],
            "format": row["format_label"],
            "current_playlists": row.get("playlist_ids") or [],
        })
    playlist_rows = [{
        "playlist_id": row["playlist_id"],
        "title": row["title"],
        "description": row["description"][:450],
        "privacy": row["privacy_status"],
        "video_ids": [
            item["video_id"] for item in (snapshot.get("playlist_items") or {}).get(row["playlist_id"], [])
            if item["video_id"] in {video["video_id"] for video in video_rows}
        ],
    } for row in snapshot.get("playlists") or []]

    prompt = (
        "You are the channel's playlist information architect. Organize only the supplied "
        "owner-channel videos and playlists. This is an editorial grouping task, not a performance "
        "ranking. Do not use or invent views, watch time, retention, subscribers, or any performance "
        "score. Do not infer Shorts from duration: preserve each supplied format label exactly.\n\n"
        "Rules:\n"
        "1. Prefer a strong existing playlist when the video genuinely fits. A video may belong to "
        "more than one playlist when that helps viewers follow a topic or series.\n"
        "2. Do not force unrelated content into a playlist. Put genuine outliers in "
        "unassigned_video_ids.\n"
        "3. Create a new playlist only for a coherent group of at least three videos. Use a clear, "
        "search-friendly title and a useful viewer-facing description. New playlist visibility "
        "must default to private; the owner can change it later.\n"
        "4. Recommend moving a video only when the source playlist is clearly wrong. A move means "
        "add to the destination first, verify it, then remove from the source.\n"
        "5. Never recommend deleting a playlist or editing/removing an external video.\n"
        "6. Recommend reorder_playlist only when every playlist item belongs to this owner channel; provide the complete order.\n"
        "7. Do not invent IDs. Use only IDs supplied below.\n"
        "8. Keep recommendations concise and explain the viewer benefit.\n\n"
        "Return JSON only, in this schema: "
        "{\"summary\":\"...\",\"actions\":["
        "{\"action\":\"add_to_playlist|move_between_playlists|remove_from_playlist|create_playlist|rename_playlist|update_playlist_description|reorder_playlist\","
        "\"playlist_id\":\"existing id when relevant\",\"source_playlist_id\":\"source id for moves\","
        "\"video_ids\":[\"owner video ids\"],\"title\":\"new playlist title\","
        "\"description\":\"new playlist description\",\"privacy_status\":\"private\","
        "\"new_title\":\"rename target\",\"new_description\":\"description target\","
        "\"reason\":\"viewer-facing rationale\"}],"
        "\"unassigned_video_ids\":[\"outlier video ids\"]}.\n\n"
        "CURRENT PLAYLISTS:\n" + json.dumps(playlist_rows, ensure_ascii=False)
        + "\n\nOWNER UPLOADS:\n" + json.dumps(video_rows, ensure_ascii=False)
    )
    router = LLMRouter(secrets or {}, task="playlist")
    validated_plan: dict[str, Any] = {}

    def validate_playlist_response(raw_text: str):
        parsed_plan = validate_recommendation_plan(_extract_json(raw_text), snapshot)
        validated_plan.clear()
        validated_plan.update(parsed_plan)
        return parsed_plan

    raw, provider, model = router.generate(
        prompt, response_validator=validate_playlist_response
    )
    plan = validated_plan or validate_playlist_response(raw)
    plan["provider"] = provider
    plan["model"] = model
    return plan


def _owned_playlist_resource(youtube, playlist_id: str) -> dict[str, Any]:
    response = youtube.playlists().list(
        part="id,snippet,status,contentDetails",
        id=playlist_id,
        maxResults=1,
    ).execute()
    items = response.get("items") or []
    if not items or items[0].get("id") != playlist_id:
        raise RuntimeError("The target YouTube playlist no longer exists.")
    snippet = items[0].get("snippet") or {}
    if snippet.get("channelId") != CHANNEL_ID:
        raise RuntimeError("Refusing to edit a playlist not owned by the configured channel.")
    return items[0]


def _owned_video_ids(youtube, video_ids: list[str]) -> set[str]:
    valid = set()
    for offset in range(0, len(video_ids), 50):
        batch = video_ids[offset:offset + 50]
        if not batch:
            continue
        response = youtube.videos().list(
            part="snippet",
            id=",".join(batch),
            maxResults=50,
        ).execute()
        for item in response.get("items") or []:
            if item.get("id") in batch and (item.get("snippet") or {}).get("channelId") == CHANNEL_ID:
                valid.add(item["id"])
    if valid != set(video_ids):
        raise RuntimeError("One or more videos are unavailable or are no longer owned by this channel.")
    return valid


def _insert_playlist_video(youtube, playlist_id: str, video_id: str) -> dict[str, Any]:
    """Send exactly one playlist insertion request and return YouTube's response."""
    response = youtube.playlistItems().insert(
        part="snippet",
        body={
            "snippet": {
                "playlistId": playlist_id,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            }
        },
    ).execute()
    return response if isinstance(response, dict) else {}


def _verify_playlist_video_membership(
    youtube,
    playlist_id: str,
    video_id: str,
    *,
    attempts: int = 3,
    initial_delay_seconds: float = 0.5,
) -> bool:
    """Verify one exact playlist/video membership, retrying only the read."""
    request = youtube.playlistItems()
    for attempt in range(max(1, min(int(attempts), 5))):
        response = request.list(
            part="id,snippet,contentDetails",
            playlistId=playlist_id,
            videoId=video_id,
            maxResults=50,
        ).execute()
        for item in response.get("items") or []:
            snippet = item.get("snippet") or {}
            resource_id = snippet.get("resourceId") or {}
            returned_video_id = str(
                (item.get("contentDetails") or {}).get("videoId")
                or resource_id.get("videoId")
                or ""
            )
            returned_playlist_id = str(snippet.get("playlistId") or "")
            if returned_video_id == video_id and returned_playlist_id == playlist_id:
                return True
        if attempt < max(1, min(int(attempts), 5)) - 1:
            time.sleep(max(0.0, min(float(initial_delay_seconds) * (attempt + 1), 2.0)))
    return False


def _insert_and_verify_playlist_video(youtube, playlist_id: str, video_id: str) -> None:
    """Insert once, then poll the exact membership read endpoint without repeating the write."""
    _insert_playlist_video(youtube, playlist_id, video_id)
    if not _verify_playlist_video_membership(youtube, playlist_id, video_id):
        raise RuntimeError(
            f"YouTube accepted the addition request for video {video_id}, but the new playlist "
            "entry did not appear in three verification checks. The addition may still have "
            "succeeded. Check the playlist in YouTube Studio before trying again; the app did "
            "not repeat the insert request."
        )


def apply_playlist_action(youtube, action: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """Apply one explicitly approved playlist action with live ownership and stale checks."""
    if youtube is None:
        raise ValueError("YouTube is not connected.")
    kind = str(action.get("action") or "")
    if kind not in ALLOWED_ACTIONS:
        raise ValueError("Unsupported YouTube playlist action.")
    ids = list(dict.fromkeys(str(value) for value in action.get("video_ids") or []))
    snapshot_video_ids = {str(row.get("video_id") or "") for row in snapshot.get("videos") or []}
    if any(not VIDEO_ID_RE.fullmatch(value) for value in ids):
        raise ValueError("A playlist action contains an invalid video ID.")
    if ids:
        _owned_video_ids(youtube, ids)

    if kind == "create_playlist":
        title = " ".join(str(action.get("title") or "").split())
        description = str(action.get("description") or "").strip()
        privacy = str(action.get("privacy_status") or "private").lower()
        if not title or len(title) > 150 or privacy not in PRIVACY_STATES:
            raise ValueError("The new playlist details are invalid.")
        if any(
            title.casefold() == str(row.get("title") or "").casefold()
            for row in snapshot.get("playlists") or []
        ):
            raise ValueError("A playlist with this title already exists. Choose a distinct title.")
        if len(description) > 5000:
            raise ValueError("The new playlist description exceeds 5,000 characters.")
        created = youtube.playlists().insert(
            part="snippet,status",
            body={
                "snippet": {"title": title, "description": description},
                "status": {"privacyStatus": privacy},
            },
        ).execute()
        playlist_id = str(created.get("id") or "")
        if not playlist_id:
            raise RuntimeError("YouTube did not return the created playlist ID.")
        _owned_playlist_resource(youtube, playlist_id)
        completed = []
        for video_id in ids:
            _insert_and_verify_playlist_video(youtube, playlist_id, video_id)
            completed.append(video_id)
        return {"status": "completed", "playlist_id": playlist_id, "added_video_ids": completed}

    playlist_id = str(action.get("playlist_id") or "")
    if kind in {"add_to_playlist", "remove_from_playlist", "rename_playlist", "update_playlist_description"}:
        resource = _owned_playlist_resource(youtube, playlist_id)
        if kind == "add_to_playlist":
            _owned_video_ids(youtube, ids)
            current = fetch_playlist_items(youtube, playlist_id)
            current_ids = {item["video_id"] for item in current}
            added = []
            for video_id in ids:
                if video_id in current_ids:
                    continue
                _insert_and_verify_playlist_video(youtube, playlist_id, video_id)
                current_ids.add(video_id)
                added.append(video_id)
            return {"status": "completed", "playlist_id": playlist_id, "added_video_ids": added}

        if kind == "remove_from_playlist":
            current = fetch_playlist_items(youtube, playlist_id)
            removed = []
            already_absent = list(action.get("already_absent_video_ids") or [])
            for video_id in ids:
                matching = [item for item in current if item["video_id"] == video_id]
                if not matching:
                    already_absent.append(video_id)
                    continue
                for item in matching:
                    youtube.playlistItems().delete(id=item["playlist_item_id"]).execute()
                refreshed = fetch_playlist_items(youtube, playlist_id)
                if any(item["video_id"] == video_id for item in refreshed):
                    raise RuntimeError(f"YouTube did not verify removal of video {video_id}.")
                removed.append(video_id)
                current = refreshed
            return {
                "status": "completed",
                "playlist_id": playlist_id,
                "removed_video_ids": removed,
                "already_absent_video_ids": list(dict.fromkeys(already_absent)),
            }

        snippet = resource.get("snippet") or {}
        expected = next((row for row in snapshot.get("playlists") or [] if row["playlist_id"] == playlist_id), None)
        if not expected:
            raise RuntimeError("The playlist was not present in the reviewed snapshot.")
        before_title = str(expected.get("title") or "")
        before_description = str(expected.get("description") or "")
        if str(snippet.get("title") or "") != before_title or str(snippet.get("description") or "") != before_description:
            raise RuntimeError("The playlist changed after review. Rescan before editing it.")
        if kind == "rename_playlist":
            new_title = " ".join(str(action.get("new_title") or "").split())
            if not new_title or len(new_title) > 150:
                raise ValueError("The new playlist title must be 1–150 characters.")
            snippet["title"] = new_title
        else:
            new_description = str(action.get("new_description") or "").strip()
            if len(new_description) > 5000:
                raise ValueError("The new playlist description exceeds 5,000 characters.")
            snippet["description"] = new_description
        youtube.playlists().update(
            part="snippet",
            body={"id": playlist_id, "snippet": {
                "title": snippet.get("title") or "",
                "description": snippet.get("description") or "",
            }},
        ).execute()
        verified = _owned_playlist_resource(youtube, playlist_id).get("snippet") or {}
        if verified.get("title") != snippet.get("title") or verified.get("description", "") != snippet.get("description", ""):
            raise RuntimeError("The playlist update was sent, but YouTube read-back did not match.")
        return {"status": "completed", "playlist_id": playlist_id}

    if kind == "reorder_playlist":
        _owned_playlist_resource(youtube, playlist_id)
        current_items = fetch_playlist_items(youtube, playlist_id)
        current_ids = [str(item.get("video_id") or "") for item in current_items]
        if any(video_id not in snapshot_video_ids for video_id in current_ids):
            raise RuntimeError("This playlist contains external videos; automated reordering is disabled.")
        if len(ids) < 2 or len(ids) != len(current_ids) or set(ids) != set(current_ids):
            raise RuntimeError("The playlist changed after review. Rescan and rebuild the complete order.")
        by_video_id = {item["video_id"]: item for item in current_items}
        try:
            for position, video_id in enumerate(ids):
                item = by_video_id[video_id]
                youtube.playlistItems().update(
                    part="snippet",
                    body={
                        "id": item["playlist_item_id"],
                        "snippet": {
                            "playlistId": playlist_id,
                            "resourceId": {"kind": "youtube#video", "videoId": video_id},
                            "position": position,
                        },
                    },
                ).execute()
        except Exception as error:
            if "manualSortRequired" in str(error):
                raise RuntimeError(
                    "YouTube rejected reordering because this playlist is not set to Manual order. "
                    "Change its ordering to Manual in YouTube Studio, rescan, and approve again."
                ) from error
            raise
        verified_items = sorted(
            fetch_playlist_items(youtube, playlist_id),
            key=lambda item: item["position"],
        )
        verified_ids = [item["video_id"] for item in verified_items]
        if verified_ids != ids:
            raise RuntimeError("The reorder was sent, but YouTube read-back did not match the requested order.")
        return {"status": "completed", "playlist_id": playlist_id, "ordered_video_ids": verified_ids}

    if kind == "move_between_playlists":
        source_id = str(action.get("source_playlist_id") or "")
        target_id = playlist_id
        if source_id == target_id:
            raise ValueError("A move needs different source and destination playlists.")
        _owned_playlist_resource(youtube, source_id)
        _owned_playlist_resource(youtube, target_id)
        source_items = fetch_playlist_items(youtube, source_id)
        target_items = fetch_playlist_items(youtube, target_id)
        source_video_ids = {item["video_id"] for item in source_items}
        target_video_ids = {item["video_id"] for item in target_items}
        moved = []
        for video_id in ids:
            if video_id not in source_video_ids:
                raise RuntimeError(f"Video {video_id} is no longer in the source playlist.")
            if video_id not in target_video_ids:
                _insert_and_verify_playlist_video(youtube, target_id, video_id)
                target_items = fetch_playlist_items(youtube, target_id)
            # Remove every source occurrence only after destination verification.
            source_items = fetch_playlist_items(youtube, source_id)
            for item in [row for row in source_items if row["video_id"] == video_id]:
                youtube.playlistItems().delete(id=item["playlist_item_id"]).execute()
            if any(item["video_id"] == video_id for item in fetch_playlist_items(youtube, source_id)):
                raise RuntimeError(f"Video {video_id} was added to the destination, but source removal did not verify.")
            moved.append(video_id)
        return {"status": "completed", "source_playlist_id": source_id,
                "playlist_id": target_id, "moved_video_ids": moved}

    raise ValueError("The playlist action is not supported.")
