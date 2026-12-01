# Retention Intelligence

Retention Intelligence is a separate, owner-only workspace for inspecting a single video's YouTube Analytics audience-retention report and preparing evidence-linked editorial experiments.

## What it reads

For the selected owner upload, the app queries the YouTube Analytics API with:

- Dimension: `elapsedVideoTimeRatio`
- Metrics: `audienceWatchRatio`, `relativeRetentionPerformance`, `startedWatching`, `stoppedWatching`, and `totalSegmentImpressions`
- Filter: one `video==VIDEO_ID`, optionally restricted to `audienceType==ORGANIC`

YouTube's retention report only accepts one video ID per query. The workspace therefore loads one selected video at a time rather than attempting a channel-wide bulk retention call. The video picker currently includes the latest 200 owner uploads. Reporting windows are 28, 90 or 365 days, capped at yesterday and never before the video's publish date.

## Metric interpretation

- `audienceWatchRatio` compares how often a portion was watched with total video views. It is not the percentage of viewers still watching, and it can exceed 1.0 when people replay a segment.
- `relativeRetentionPerformance` compares the video's audience retention with videos of similar length.
- `startedWatching`, `stoppedWatching` and `totalSegmentImpressions` describe activity in each segment.

The workspace labels these metrics with their YouTube names and does not present the audience watch ratio as a viewer-survival percentage.

## Derived editorial analysis

Raw charts and point-level data are fetched on demand. Gemini's derived diagnoses—opening-hook weakness, abrupt drop-offs, replay spikes, strong segments, and editing experiments—remain disabled unless the YouTube API client has accepted the Analytics & Reporting amendment and the owner separately enables:

```toml
YOUTUBE_ANALYTICS_REPORTING_AMENDMENT_ACCEPTED = "true"
```

The same flag can be placed in `[youtube_policy]` as `analytics_reporting_amendment_accepted = true`. This configuration flag is an application gate only; it is not evidence that YouTube has approved the API client. The developer must complete YouTube's acceptance/audit process first.

When enabled, Gemini receives the single video's raw retention curve and nearby transcript excerpts. Every returned finding must cite an index from the supplied curve; the application converts that index to the actual elapsed-time point and rejects invented timestamps. Findings are editorial hypotheses, not causal explanations or YouTube-provided diagnoses.

## Data handling

- No retention curve, transcript, or derived insight is written to Supabase or another persistent store in this implementation.
- Results are held only in Streamlit session state and can be cleared from the workspace.
- Transcript snippets are fetched only when the owner requests the gated AI diagnosis; they are not needed to view the raw retention charts.
- A missing/insufficient report is shown as unavailable; the app does not invent or fill missing retention points.
- The feature makes no video edits and never auto-publishes a change.

## Integration

The workspace is added independently on branch `feat/retention-intelligence`. It does not depend on the adaptive-scheduling or playlist-intelligence PRs and does not add a database migration.
