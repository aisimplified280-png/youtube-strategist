# Gemini YouTube Optimization Workflow — AI Simplified Lab

This guide defines how Gemini should coordinate native YouTube access with the owner-only AI Simplified Lab YouTube Strategist MCP service.

## Operating model

- **Gemini native YouTube connection:** Discover and understand public channel videos, inspect transcripts/chapters where supported, and reason about video content.
- **YouTube Strategist MCP:** Enumerate the channel's complete owner-authorized uploads catalog, retrieve authoritative editable metadata, inspect pending review records, and stage review-only metadata proposals.
- **YouTube Strategist application:** The owner reviews proposals and decides whether to approve them. MCP never publishes, approves, rejects, or withdraws a proposal.

The channel owner is AI Simplified Lab, channel ID `UCS6Sb5rfaEnWTVPGyQlnHFQ`.

## Content Factory workflow

The separate Content Factory operating prompt is maintained in [GEMINI_CONTENT_FACTORY_PROMPT.md](GEMINI_CONTENT_FACTORY_PROMPT.md). Use it for the first end-to-end run after the MCP service deploys and the Gemini client reconnects with the content.plan scope.

The Content Factory writes research into the existing owner-scoped research_radar records and production briefs into production_pipeline records. The Streamlit Content Factory workspace renders the saved script, storyboard, thumbnail brief, metadata package and verified Drive links. The five-minute Discord attention scanner alerts when a new or materially changed package reaches ready_for_review.

Gemini may prepare and update a plan only before owner approval. The owner approves it for manual upload, marks it uploaded after using YouTube Studio, and marks it published after confirming publication. Gemini has no upload, scheduling, visibility, approval or publishing operation.

## MCP capabilities

| Tool | Use |
|---|---|
| `get_channel_overview` | Channel totals and pending review counts |
| `get_latest_strategy_runs` | Daily/weekly/monthly run history and execution status |
| `get_pending_review_queue` | Existing strategy proposals and metadata drafts |
| `list_channel_videos` | Paginated owner uploads catalog (up to 50 rows per page) |
| `get_video_metadata` | Full editable metadata for one channel-owned video |
| `get_video_analytics` | Native daily Analytics metrics only when the policy gate allows |
| `create_metadata_review_proposal` | Stage title/description/tags in the Metadata Editor review queue |

## Complete catalog discovery protocol

1. Call `get_channel_overview` and record its `video_count`.
2. Call `list_channel_videos(page_size=50)` without a page token.
3. Append all returned `videos[].video_id` values to a local in-conversation collection. Track unavailable, invalid and not-owned IDs separately.
4. If `next_page_token` is non-null, call `list_channel_videos` again with that exact token and the same page size.
5. Repeat until `next_page_token` is null. Do not skip failed pages or infer missing pages.
6. Deduplicate the IDs. Compare the number of unique IDs with the uploads playlist's `total_results`. Also report the channel overview's `video_count` as a secondary reconciliation signal; it may differ because channel statistics and playlist visibility accounting are not necessarily identical.
7. Report catalog coverage as complete only if every page succeeded, unique IDs reconcile with the uploads playlist total, and no unexplained omissions remain. Otherwise report partial coverage and the exact gap.

The page token is opaque: never parse, edit or construct it. A last page response means there are no more pages after that response; it does not prove that earlier pages were fetched. Keep the cumulative page count and unique ID set across the whole run.

## Candidate analysis and ranking

For each catalog item, use the available public fields: title, publication timestamp, duration, views, likes, comments, language, category, tags and privacy status. For shortlisted videos, retrieve full metadata with `get_video_metadata` and use Gemini's native YouTube connection for transcript/context analysis where available.

Prioritize the channel's stated focus on long-form videos and qualified watch hours, but do not guess format:
- Duration is useful for grouping videos into length cohorts.
- Do not label every short-duration upload a YouTube Short. Shorts classification may depend on format/aspect ratio and current YouTube rules, which are not returned by this catalog tool. Mark format as confirmed only when a reliable source identifies it.
- Compare public views relative to publication age and within comparable topic/length cohorts. Use these as screening signals, not proof that a video is underperforming.
- Public views, likes and comments do not reveal impressions, CTR, average view duration, retention or qualified watch hours.
- Never estimate restricted Analytics metrics from public metadata.

When private analytics are not available, call recommendations **metadata/packaging opportunities** rather than telemetry-confirmed performance fixes. If `get_video_analytics` is blocked because `STRATEGY_DERIVED_METRICS_ALLOWED=false`, state that restriction clearly. Do not change this flag.

## Safe metadata proposal protocol

1. Call `get_pending_review_queue` before drafting.
2. Build a set of video IDs that already have a pending Metadata Editor draft. Do not create another proposal for those videos.
3. For each candidate without an open draft, call `get_video_metadata` and verify that the live result is for the expected video and the configured channel.
4. Review transcript/content and existing metadata before suggesting claims, keywords, or cross-links. Verify each proposed destination with live channel metadata before inserting a watch-next URL.
5. Keep titles accurate and readable. Do not keyword-stuff. Do not rewrite a strong title without evidence.
6. Create a proposal only when a meaningful change exists. Prefer small batches (up to 10 videos), and verify the returned draft ID/status for every tool call.
7. Call `get_pending_review_queue` again and confirm each staged draft is present. Never claim it was published.
8. Do not stage proposals for invalid IDs, third-party videos, inaccessible videos, mismatched titles, or videos with pending drafts.

### Localization rule

The proposal service automatically keeps the localized entry matching `snippet.defaultLanguage` aligned with title/description changes when that language key exists in `localizations`. Other language entries are preserved unchanged; Gemini must not overwrite or invent translations. The proposal records `localizations` as an updated part when the default-language entry changes.

If the default-language localization key is missing or the live localization snapshot is inconsistent, do not stage a proposal until the discrepancy is understood. Never claim that all localizations have been translated or updated when only the default-language entry was synchronized.

### Existing draft limitation

The current MCP service has no update, withdraw, approve, reject, or delete operation for pending drafts. Do not create a replacement proposal while an existing draft for the same video remains pending. Ask the owner to resolve the existing draft in the Metadata Editor first.

### Discord handoff

When Gemini successfully calls `create_metadata_review_proposal`, the proposal is saved as a durable `metadata_editor_audits` record with source `gemini_mcp`. The existing five-minute background-worker attention scanner automatically includes it in the Discord notification flow. The Discord embed labels it **Gemini MCP suggestion**, includes its draft ID and video link, and points to the Metadata Editor.

The alert is deduplicated against the proposal's exact approval digest. The notification may arrive on the next background-worker scan (normally within about five minutes, subject to GitHub Actions scheduling). No Discord webhook secret is needed in Render or Gemini; it remains in GitHub Actions Secrets.

Only suggestions actually staged in the MCP review queue are sent. A recommendation that Gemini merely writes in chat, without creating a review proposal, is not a durable workflow item and does not trigger a Discord alert. Keep the final report explicit about which proposals were staged.

## Recommended operating cadence

### Initial full audit
- Enumerate every catalog page.
- Rank metadata/packaging opportunities.
- Validate the best 10 candidates with full owner-scoped metadata.
- Stage no more than 10 proposals after all safeguards pass.
- Report complete versus partial coverage, IDs examined, exclusions, evidence, hypotheses and draft IDs.

### Weekly review
- Read latest strategy runs and pending queue.
- Check newly published videos and newly eligible catalog items.
- Revisit existing candidates only when there is new evidence or a meaningful metadata issue.
- Avoid re-staging videos with pending drafts.

### 14-day post-change review
- Compare public view velocity and engagement where available.
- Use native Analytics only when authorized.
- Separate what changed from what can be attributed to the change; do not claim causality from simple before/after views.
- Recommend keeping, reverting or testing a new packaging direction, but leave approval/publishing to the owner.

## Reusable Gemini instructions

### Readiness check

"Use the AI Simplified Lab YouTube Strategist MCP app. Check channel overview, latest runs, pending review queue, and whether list_channel_videos is available. Do not create, approve, reject, withdraw or publish proposals."

### Full catalog optimization

"Use the complete catalog discovery protocol in this guide. Retrieve every page from list_channel_videos until next_page_token is null. Reconcile unique video IDs with total_results and channel video_count. Analyze all available videos, distinguish confirmed Shorts from long-form only when reliable evidence exists, and rank the 20 strongest metadata/packaging opportunities. Validate the best 10 with get_video_metadata, inspect relevant transcripts through the native YouTube connection, exclude any video with a pending draft, then stage no more than 10 validated proposals. Recheck the queue and report every draft ID. Do not approve or publish."

### Specific video optimization

"Research this channel-owned video using Gemini's native YouTube connection and the Strategist MCP app. Retrieve its transcript/context and get_video_metadata. Check the pending review queue first. Explain what is measured versus hypothesized, prepare a stronger title/description/tags and a verified watch-next link, then stage one proposal only if no pending draft already exists. Preserve localization rules. Do not approve or publish."

## Safety and accuracy rules

- Never expose owner OAuth credentials, Supabase service-role keys, or signing secrets.
- Never weaken channel ownership checks to make a third-party video accessible.
- Never change the Analytics policy gate as part of an optimization prompt.
- Never publish, approve, reject or delete metadata through MCP.
- Never represent an incomplete catalog or sample as all channel uploads.
- Never infer CTR, watch time, retention or qualified watch hours from public view counts.
- Clearly separate measured facts, tool limitations and hypotheses in every report.
