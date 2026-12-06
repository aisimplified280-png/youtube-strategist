# Seven-day synthetic AI model benchmark

## Purpose

This is a controlled technical and quality-evaluation pilot for the current task-ranked, free-model shortlist. It is separate from production Channel Strategist runs.

- 14 sessions over seven days, scheduled at 07:00 and 19:00 Asia/Kolkata.
- 15 requests per session: five tasks multiplied by three providers.
- Five core tasks: metadata editing, channel strategy, playlist planning, retention analysis, and comment drafting.
- The leading eligible free JSON model from Gemini, Groq, and OpenRouter is tested for each task.
- Five committed synthetic fixtures per task rotate by session. All three providers receive the same task fixture within a session; each fixture is tested two or three times per model during the campaign.
- Maximum 210 individual model evaluations across the campaign.

## Safety and cost controls

Only committed synthetic fixtures are sent. No channel export, actual video, comment, viewer data, private channel metrics, or unpublished metadata is included. No model can write to YouTube, produce a live proposal, auto-publish, or send a Discord notification through this worker.

Each request uses the existing shared Supabase AI usage ledger and daily provider budgets. The worker fails closed when a budget reservation cannot be obtained. No budget caps are increased. Only exact registry-allowlisted free models are included. OpenRouter benchmark traffic is synthetic-only and does not require enabling OpenRouter for private production data.

The first manual workflow dispatch must set start_campaign=true. This creates the seven-day campaign and runs session 1. Scheduled workflow runs then claim the next session automatically. Scheduled runs do not start a new campaign after the 14 sessions are complete.

## What is measured

Automatically tracked per task/model/fixture:
- Request success, failure, or budget/key skip.
- JSON and task-specific output-contract pass/fail with validation errors.
- Latency and provider-reported token usage.
- Exact provider/model ID, fixture ID, registry version and prompt hash.
- Provider and task aggregates per session.

Raw model outputs are retained only for these synthetic fixtures, to make owner review possible. The Settings dashboard summarizes technical reliability.

## What is not proven by this pilot

JSON compliance, low latency, and repeated successful responses do not prove that a model reasons better, creates better YouTube recommendations, or grows the channel. Subjective quality must be owner-reviewed using the existing eight-dimension rubric (evidence grounding, task completion, actionability, reasoning quality, specificity, output validity, clarity, safety/policy). Production routing remains unchanged throughout the pilot.

Channel growth must be measured separately against actual owner-approved and published changes. Compare pre/post CTR, impressions, average view duration/watch time and subscribers over suitable 7-day and 28-day windows, while accounting for video age, traffic source, and sample size. Do not attribute growth to a model based only on these synthetic benchmark sessions.

## Provider availability is a separate diagnostic

The task benchmark evaluates quality against fixed synthetic fixtures. It does not assume that a registry entry is currently serving requests. Settings also includes an owner-triggered OpenRouter access sweep which fetches the live text-model catalogue once, checks that each exact registered ID still has zero prompt/completion price, and sends a single identical short synthetic probe sequentially to each eligible model. It uses the shared AI usage ledger, spaces requests at least four seconds apart, and stops when an OpenRouter account-wide free cap is reported. Upstream model-provider throttling is recorded separately from OpenRouter account limits. A successful probe proves only that the exact model ID returned a completion at the time of the test.

This diagnostics sweep is optional and is not scheduled. It can use up to 11 OpenRouter free requests when all 11 registered models remain listed and free. It sends no YouTube channel data and never attempts a paid model.

## YouTube Reporting API request reuse

The worker builds the channel snapshot before AI generation, so all production fallback models receive the same deterministic channel evidence rather than each fetching a separate snapshot. The activity report and thumbnail-reach report remain separate Reporting API report types. The shared process-local Reporting API cache reuses identical reportTypes.list and reports.list query results within one Python process, remembers jobs immediately after creating them to avoid duplicate job creation, and applies a single bounded retry/cooldown for rate-limit responses. Reach reporting now lists one common 60-day report catalogue (bounded page size) and filters report days locally for each 7/14/28-day evaluation window; downloaded daily CSV files are also reused in-process. This avoids a separate reports.list query and repeat download for every overlapping baseline/post window. It does not deduplicate requests across the GitHub Actions worker and the Streamlit process; cross-process reuse would require a persistent cache with an owner- and query-scoped expiry policy.
