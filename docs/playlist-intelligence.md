# Playlist Intelligence

The Playlist Intelligence workspace is an owner-only channel maintenance tool. It reads the connected channel's uploads playlist, owned playlists, and item memberships; the uploads system playlist is excluded from editable playlists.

## Inventory and classification

- Scans the full uploads playlist with pagination and batches video detail reads in groups of up to 50.
- Reads owned playlists with `playlists.list(mine=true)` and reads all playlist items.
- Retains external items in the inventory and never uses them as editable channel uploads.
- Uses the Analytics API `creatorContentType` dimension where returned to distinguish `SHORTS`, `VIDEO_ON_DEMAND`, live streams and other formats. Under-three-minute uploads remain unconfirmed when Analytics does not provide a content type.
- The format classification query uses a rolling 365-day view and is held only in the active Streamlit session; it is not written to Supabase.

## Recommendation policy

AI-generated content categorization and tagging stay disabled until the YouTube API client's Analytics & Reporting use case amendment has been accepted and the owner enables:

```toml
YOUTUBE_ANALYTICS_REPORTING_AMENDMENT_ACCEPTED = "true"
```

The matching setting may also be supplied in the `youtube_policy.analytics_reporting_amendment_accepted` section. The flag is an implementation gate, not proof that YouTube has approved the API client. The owner must complete the required developer-policy acceptance and audit process first.

The model receives only owner-upload titles, shortened descriptions, tags, verified format labels, playlist titles/descriptions and current memberships. It is instructed not to use or invent views, watch time, retention, subscriber counts, or performance scores. It may recommend an existing playlist, multiple appropriate playlists, a new playlist for a coherent group of at least three uploads, a move, removal from a playlist, a playlist rename/description update, a viewing-order change, or leaving an outlier unassigned.

## Approval and write safeguards

- No playlist write occurs when a scan or AI plan is generated.
- Each AI action is individually approved or rejected in the workspace.
- Before a write, the app re-reads live playlist and video ownership, validates the proposed IDs against the fresh owner catalogue, and checks current membership.
- A move is implemented add → destination read-back verification → source removal. A failed destination verification preserves the source entry.
- Removing an item removes only its playlist entry, not the video from the channel.
- New AI-created playlists default to private. The owner can later change visibility in YouTube.
- The app does not delete playlists and does not modify videos owned by other channels.
- Reordering is allowed only when every playlist item belongs to the owner channel and the action specifies the complete order. YouTube requires the playlist's Ordering setting to be Manual; a `manualSortRequired` response blocks the action and tells the owner to change that setting in YouTube Studio.
- The in-progress AI plan is session-scoped in this first implementation. Refreshing or closing the Streamlit session discards unexecuted recommendations; durable plan history and Discord approval routing are not part of this first slice.

## YouTube Data API quota

Read calls such as `playlists.list` and `playlistItems.list` cost 1 quota unit per request. Playlist insert, update and delete calls cost 50 units each. The review screen shows an estimate for write operations; live read-back calls are additional. The estimate does not replace checking the project's live quota dashboard.
