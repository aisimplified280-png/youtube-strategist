# Thirty-day Gemini and Groq primary model benchmark

## Purpose

This is a controlled technical-reliability and output-contract evaluation for the two primary providers used by AI Simplified Lab. It is separate from production Channel Strategist runs and uses committed synthetic fixtures only.

- 30 sessions over 30 days, one session each evening at 19:00 Asia/Kolkata (13:30 UTC).
- 10 requests per session: five tasks multiplied by Gemini and Groq.
- Five core tasks: metadata editing, channel strategy, playlist planning, retention analysis, and comment drafting.
- Each task is tested against one eligible free model from Gemini and one from Groq per session.
- Both primary providers receive the same task fixture within a session. Exact model IDs rotate across the full eligible free-model shortlist for each provider/task.
- Maximum 300 individual model evaluations across the campaign.

## Provider priority and OpenRouter policy

Production fallback order is grouped consistently for every task:

1. Gemini models are tried first.
2. Groq models are tried after Gemini candidates are exhausted.
3. OpenRouter is last-resort only, and is considered only when its API key, enabled flag, and owner privacy approval are all present.

Saved task-specific model preferences may change the model order within a provider, but cannot move OpenRouter ahead of Gemini or Groq. The same rule applies even when older task settings contain a custom model order.

OpenRouter is deliberately excluded from the scheduled quality/reliability benchmark. The previous three-provider synthetic campaign showed much lower success and schema-contract reliability for OpenRouter, so its upstream failures should not dominate the daily benchmark or obscure the comparison between the two primary providers. OpenRouter remains available for a separate owner-triggered availability diagnostic; it is not disabled globally.

## Safety and cost controls

Only committed synthetic fixtures are sent. No channel export, actual video, comment, viewer data, private channel metrics, or unpublished metadata is included. No model can write to YouTube, produce a live proposal, auto-publish, or send a Discord notification through this worker.

Each request uses the existing shared Supabase AI usage ledger and the existing Gemini/Groq daily provider budgets. The worker fails closed when a budget reservation cannot be obtained. No budget caps are increased. Only exact registry-allowlisted free models are included.

The first manual workflow dispatch after this change must start the new campaign once. The **start_campaign** input defaults to true, so use the default when manually running the workflow. This changes the registry version and the benchmark claim function will mark the old three-provider campaign cancelled when the new cohort first claims a session. The existing old campaign and all its result rows remain available for historical analysis; they are not deleted or rewritten. The new campaign begins at session 1 and runs for up to 30 daily sessions. Scheduled runs do not create a new campaign after the 30 sessions are complete.

## What is measured

Automatically tracked per task/model/fixture:

- Request success, failure, or budget/key skip.
- JSON and task-specific output-contract pass/fail with validation errors.
- Latency and provider-reported token usage.
- Exact provider/model ID, fixture ID, registry version and prompt hash.
- Provider and task aggregates per session.

Raw model outputs are retained only for these synthetic fixtures, to make owner review possible. The Settings dashboard summarizes technical reliability.

## What this benchmark does not prove

JSON compliance, low latency, and repeated successful responses do not prove that a model reasons better, creates better YouTube recommendations, or grows the channel. Subjective quality must be owner-reviewed using the existing eight-dimension rubric (evidence grounding, task completion, actionability, reasoning quality, specificity, output validity, clarity, safety/policy). Production routing priority is an operational preference, not a claim that Gemini is always better than Groq.

Channel growth must be measured separately against actual owner-approved and published changes. Compare pre/post CTR, impressions, average view duration/watch time and subscribers over suitable 7-day and 28-day windows, while accounting for video age, traffic source, and sample size. Do not attribute growth to a model based only on synthetic benchmark sessions.

## OpenRouter availability is a separate diagnostic

The optional owner-triggered OpenRouter access sweep fetches the live text-model catalogue once, checks that each exact registered ID still has zero prompt/completion price, and sends a single identical short synthetic probe sequentially to each eligible model. It uses the shared AI usage ledger, spaces requests at least four seconds apart, and stops when an OpenRouter account-wide free cap is reported. Upstream model-provider throttling is recorded separately from OpenRouter account limits. A successful probe proves only that the exact model ID returned a completion at the time of the test.

This diagnostic is optional and is not scheduled. It sends no YouTube channel data and never attempts a paid model.

## YouTube Reporting API request reuse

The production worker builds the channel snapshot before AI generation, so all production fallback models receive the same deterministic channel evidence rather than each fetching a separate snapshot. The activity report and thumbnail-reach report remain separate Reporting API report types. The shared process-local Reporting API cache reuses identical reportTypes.list and reports.list query results within one Python process, remembers jobs immediately after creating them to avoid duplicate job creation, and applies a single bounded retry/cooldown for rate-limit responses. Reach reporting lists one common 60-day report catalogue (bounded page size) and filters report days locally for each 7/14/28-day evaluation window; downloaded daily CSV files are also reused in-process. This avoids a separate reports.list query and repeat download for every overlapping baseline/post window. It does not deduplicate requests across the GitHub Actions worker and the Streamlit process; cross-process reuse would require a persistent cache with an owner- and query-scoped expiry policy.
