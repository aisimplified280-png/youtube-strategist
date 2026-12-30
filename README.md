# YouTube Strategist

> **A private, owner-only YouTube Strategist for AI Simplified Lab.**  
> A workspace-based control centre for metadata editing, batch preparation, audience engagement, channel intelligence, retention inspection and approval-gated publishing.

---

## Architecture Overview

This repository uses one owner-authenticated Streamlit application as the control centre. GitHub Actions supplies reliable scheduled execution because Streamlit Community Cloud is not an always-on worker. Supabase stores encrypted OAuth grants, run snapshots, proposals, and an audit trail. No second dashboard is required.

# Part 1: Streamlit Workspaces and Autonomous YouTube Strategist

## What It Does

- **Owner-only workspaces:** Google sign-in, YouTube OAuth, Metadata Editor, Batch Metadata, Comments Inbox, strategist settings, proposal approvals, performance evaluation, and run history stay in the existing app. There is no chat window or saved conversation history.
- **Three monitoring and optimization cadences:**
  - **Daily monitoring (`30 2 * * *` UTC / 08:00 AM IST):** rapid detection of emerging packaging underperformance, recent upload health, steady maintenance.
  - **Weekly optimization (`30 3 * * 0` UTC / Sun 09:00 AM IST):** cross-video pattern recognition, weekly upload optimization sweep, cohort comparisons, systematic topic gaps.
  - **Monthly strategic review (`30 4 5 * *` UTC / Day 5 10:00 AM IST):** strategic macro review, subscriber conversion compounding, back-catalogue packaging refreshes, evergreen vs decay analysis.
- **Full catalogue pagination beyond 500 uploads:** upload playlist discovery scans the entire catalogue with resumable pagination without artificial ceilings.
- **Evidence-first diagnosis:** evaluates views, watch time, average percentage viewed, subscriber conversion per 1,000 views, traffic sources, impressions, and impression CTR from the YouTube Reporting API. Missing metrics remain unavailable; uploads under 180 seconds stay unclassified and are excluded from peer-underperformance ranking and automatic metadata candidates until orientation can be confirmed.
- **Gemini-first channel reasoning with explicit failover:** daily, weekly and monthly Strategist runs try Gemini 3.6 Flash → Gemini 3.5 Flash-Lite → Gemini Flash-Lite Latest → Gemini 3 Flash Preview, in that exact order. Only after the Gemini chain is exhausted does the Strategist try Groq GPT-OSS 120B, then GPT-OSS 20B. Other app tasks and the batch metadata worker keep their separate Gemini-only defaults. Every accepted response must finish streaming and pass JSON/source-ID sanitization before any strategy decision is processed.
- **Three Automation Modes:**
  - **Paused:** Scanning and briefings run; no proposals are published automatically.
  - **Shadow mode:** Runs full analysis and proposal generation; logs `shadow_published` records with before/proposed diffs without writing to YouTube.
  - **Autonomous mode:** High-confidence updates ($\ge$ threshold, default 0.85) are automatically published and verified after passing cooldown and safety gates.
- **Global Emergency Pause:** Immediate toggle halts all autonomous writes across all cadences.
- **Learning & Performance Feedback Loop:** Evaluates published metadata changes at 7-day, 14-day, and 28-day observation windows against matched pre-change baselines, classifying outcomes into `improved`, `no_change`, or `declined`. Empirical results feed back into Gemini prompts for future runs.
- **Safe 1-Click Rollback:** Allows restoring original pre-optimization metadata (`before_metadata`) directly from the audit log with read-back verification.

## Scheduled execution

| Job | UTC schedule | India time | Purpose |
|---|---:|---:|---|
| Daily metadata snapshots | 02:15 | 07:45 | Maintain seven-day change ledger for owner uploads |
| Daily channel strategist | 04:45 | 10:15 | Emerging underperformance scan, mature 28d comparison |
| Weekly channel strategist | 03:30 (Sun) | 09:00 (Sun) | Cross-video pattern recognition, weekly upload optimization sweep |
| Monthly channel strategist | 04:30 (Day 5) | 10:00 (Day 5)| Strategic macro review, subscriber conversion compounding, catalogue refresh |
| Batch metadata worker | Every 5 min | Every 5 min | Process manually submitted batch instructions and save proposals |

The daily, weekly and monthly Strategist workflows can also be started manually with GitHub Actions **workflow_dispatch**. Required GitHub Actions secrets are `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `YOUTUBE_STRATEGIST_STATE_SECRET`, and `GEMINI_API_KEY`. `GROQ_API_KEY` enables the secondary-provider fallback; `DISCORD_WEBHOOK_URL` enables Discord alerts. No additional model-provider credentials are required for the budget-aware router.

### Application-wide AI routing and usage budgets

All active AI features use the shared `core/llm.py` gateway and the same daily usage ledger: metadata optimization, batch metadata generation and instruction parsing, comment triage, daily briefing, playlist intelligence, retention analysis, Channel Strategist, and the independent metadata critic.

- **Gemini stays primary.** Routine tasks begin with Gemini 3.1 Flash-Lite using minimal/low reasoning and constrained output. Interactive metadata editing and the independent critic use the stronger Flash profile with medium reasoning. Channel strategy and retention analysis use higher reasoning; playlist planning uses a medium profile.
- **Fallback is selective.** Recoverable rate-limit, timeout, unavailable-model and service errors advance through configured Gemini models, then to Groq when enabled and within budget. Invalid credentials, permissions and malformed requests fail visibly instead of consuming another provider's quota. Routine Groq fallback uses GPT-OSS 20B; the heavier Channel Strategist uses GPT-OSS 120B with a 20B fallback.
- **Daily application guardrails** reset at midnight Asia/Kolkata: Gemini 60 requests / 80,000 tokens; Groq 30 requests / 40,000 tokens. These are app-wide caps shared across Streamlit and GitHub workers that use the same provider API key. Provider-reported total usage is reconciled after each call; Gemini thinking tokens are included. If a request ends without a reliable usage receipt, the full reservation is charged conservatively.
- The ledger stores only a SHA-256 fingerprint of each API key, provider, date and usage totals. It does not store API keys, prompts or model responses. The read-only usage panel is in **Settings & Connections → AI Providers Configuration**.

**Required database step after merging the routing PR:** apply `supabase/migrations/20261203090000_ai_usage_budget_ledger.sql` in the Supabase SQL Editor before enabling the new worker configuration. The workflows are configured fail-closed: if the budget table/RPC is unavailable, no provider request is sent. You can tune the limits through `AI_DAILY_BUDGET_GEMINI_REQUESTS`, `AI_DAILY_BUDGET_GEMINI_TOKENS`, `AI_DAILY_BUDGET_GROQ_REQUESTS`, and `AI_DAILY_BUDGET_GROQ_TOKENS`.

## Channel Intelligence and Adaptive Publishing

The scheduled worker now has a separate, non-blocking data foundation for daily video activity, current metadata revisions, and upcoming private scheduled uploads. Daily video activity is collected from YouTube Reporting API `channel_basic_a3`; owner upload inventory is revalidated on each run.

**Important YouTube policy gate:** custom timing cohorts, peer comparisons, derived performance scores, experiment evaluations, and schedule recommendations are disabled by default. Set `STRATEGY_DERIVED_METRICS_ALLOWED=true` in every runtime environment (GitHub Actions and the Streamlit app) only after the API client has completed YouTube's Analytics & Reporting compliance audit, explicitly accepted the additional derived-metrics amendment, and received Google's determination that the use case qualifies. Merely submitting the form or accepting the amendment is not approval. Until then, workflows set this flag to `false`: the Strategist may use current video metadata and metadata-only RAG context for review suggestions, but it does not calculate performance deltas, conversion ratios, cohort medians, opportunity scores, or empirical learning outcomes. Raw native Analytics/Reporting metrics remain separate and can be displayed as returned; they are not sent to the strategy model while the gate is off. The performance-opportunity scan and growth-experiment learning UI are also disabled. Existing historical derived records are not automatically deleted; obtain owner approval before any purge.

See [YouTube's additional policies for derived metrics and data storage](https://developers.google.com/youtube/terms/derived-metrics-policy) and the [YouTube API Services audit and quota form](https://support.google.com/youtube/contact/yt_api_form).

**Data retention safeguards**
- Current video titles, descriptions and tags are refreshed from YouTube on each scan. Superseded metadata revisions are deleted after 30 days without refresh.
- Raw daily statistics are associated with the currently verified owner upload catalogue; records for videos no longer present are purged.
- Scheduled-upload snapshots are refreshed while a video remains scheduled and removed when it is no longer scheduled or is stale for 30 days.
- The new history migration is owner-scoped and service-role-only. Apply `supabase/migrations/20261201213000_channel_intelligence_history.sql` after reviewing and merging the feature PR.

After YouTube approval, the derived-metrics flag can be changed to `true` in the daily, weekly and monthly workflow files. Schedule changes remain individually owner-approved, stay at least 48 hours in the future, and are excluded from bulk approval.

## Discord alerts and owner commands

The owner-only Discord application exposes `/approvals` for proposal-bound metadata approvals, `/status` for read-only run/queue health, and `/attention` for a read-only summary of pending reviews and recent issues.

Daily, weekly and monthly Strategist workflows send review-required, schedule-recommendation, publish, shadow-mode, and worker-failure alerts to a private Discord channel. Batch Metadata requests a GitHub worker run immediately after all row records are saved. An independent Supabase `pg_cron` watchdog checks queued and expired jobs every two minutes and re-dispatches the worker when needed; GitHub's five-minute schedule remains a secondary fallback. Worker heartbeats and last-run status appear in the Batch Metadata queue, and stale queued batches raise a one-time Discord alert. The worker also scans for saved Metadata Editor drafts from every source, including proposals created by Gemini through MCP (labeled with their draft ID), all pending manual comment-reply drafts, and publishing/verification issues. Notifications are deduplicated against the exact approval digest; editing a proposal can trigger a fresh alert.

The scheduled all-free-model benchmark also posts a Discord summary for clean sessions and high-priority alerts for incomplete, failed, skipped, schema-degraded, or crashed sessions, including a fallback for workflow setup failures. These notifications link to the GitHub Actions run and do not change production model routing.

Comment replies still require manual approval in Comments Inbox and cannot be published from a Discord button. Playlist Intelligence plans and Retention Intelligence results are currently session-scoped, so they do not yet create durable Discord attention items. Notification delivery errors never change the publishing worker's result.

**One-time Discord setup**
1. In your private Discord server, create a channel for strategist alerts (for example, `#strategist-alerts`).
2. Open the channel's **Edit Channel → Integrations → Webhooks** and create a webhook for that channel.
3. In GitHub, open repository **Settings → Secrets and variables → Actions → New repository secret**.
4. Add `DISCORD_WEBHOOK_URL` with the webhook URL. Do not commit the URL or paste it into chat.
5. Open **Actions → Test Discord notification → Run workflow** and confirm the test embed appears in the channel.

Discord messages use embeds, priority colors, and disabled mention parsing. Keep the channel private and rotate the webhook from Discord if it is ever exposed.

**Autonomous metadata gatekeeper**
- A second, independent Gemini critic evaluates eligible high-confidence packaging proposals, including proposals the strategist initially labels `review`.
- Promotion to automatic publishing requires exact source-quote grounding, measured CTR/impressions, deterministic metadata limits, an independent critic PASS with its own confidence floor, and all existing emergency-pause, cooldown, quota, and read-back verification gates.
- Metadata-quality audits remain owner-review-only. Gatekeeper API errors, malformed responses, ambiguous decisions, or failed checks always HOLD for owner review.
- The configured strategist confidence threshold remains the owner-controlled value in Supabase; the gatekeeper does not change production settings.

## Owner controls in Streamlit

The **Channel Strategist** panel provides an enable/disable switch for low-risk automatic publishing, a daily auto-publish cap, a per-run metadata proposal cap, a major-change approval queue, and recent audit records. Changes are written only to the owner-scoped Supabase records. The default minor auto-publish cap is three per day; the seven-day per-video cooldown remains a separate safeguard.

The old external ChatGPT/monitor publisher workflow is not part of this Streamlit-only workflow. The legacy API bridge files may remain in the repository for compatibility, but the scheduled external publisher is disabled and no ChatGPT/monitor token is required for the Streamlit strategist.

---
## Non-Negotiable Safety & Privacy Rules

1. **Owner-Only Gate:** Strict Google OpenID Connect email and verified-email check against `secrets.access.owner_email` occurs *before* any API client is instantiated or private channel data is shown.
2. **Strictly Decoupled OAuth Flows:** Google rejects combined YouTube and Google Drive requests. YouTube channel discovery (`youtube.readonly`), Analytics (`yt-analytics.readonly`), and approved metadata writes (`youtube.force-ssl`) use a YouTube grant; private Sheets memory (`drive.file`) remains a separate grant and encrypted vault.
3. **Exact Proposal Integrity & Autonomous Gate:** Manual publication requires explicit owner approval of the exact title, full description, and tags shown; editing a proposal invalidates prior approvals. Autonomous publication is limited to eligible measured packaging proposals that meet the owner confidence threshold and pass deterministic validation plus an independent Gemini critic. Metadata-quality audits always require owner review. Every write retains emergency-pause, cooldown, quota, stale-metadata, and YouTube read-back verification safeguards.
4. **Zero Metric Hallucination:** If impressions, CTR, or transcripts are unavailable, the app clearly displays "Unavailable" with the reason. No guessed CTR, no causal claims, and videos $\le$180s are labelled as *Short candidates*, not confirmed Shorts.
5. **No Secrets or Tokens in Git:** Secrets are loaded only via Streamlit Secrets. Tokens are encrypted at rest with Fernet.

---

## Free Deployment Guide (Streamlit Community Cloud)

### 1. Google Cloud Console Setup
1. Create a project in [Google Cloud Console](https://console.cloud.google.com/).
2. Enable these three APIs:
   - **YouTube Data API v3**
   - **YouTube Analytics API**
   - **YouTube Reporting API**
3. Configure the **OAuth Consent Screen** (User Type: External, Publishing Status: Testing). Add your personal Google account email as a Test User.
4. Create an OAuth Client ID with Application Type: **Web application**.
5. Add the following **Authorized redirect URIs** (replace `<app-name>` with your Streamlit Cloud subdomain):
   - `https://<app-name>.streamlit.app/~/+/oauth2callback` (Streamlit built-in sign-in)
   - `https://<app-name>.streamlit.app/~/+/` (App YouTube and Memory OAuth callback)
   - *For local development:* `http://localhost:8501/oauth2callback` and `http://localhost:8501/`

### 2. Streamlit Community Cloud Setup
1. Push this repository to your GitHub account.
2. In [Streamlit Community Cloud](https://share.streamlit.io/), create a new app:
   - **Repository:** your-repo
   - **Main file path:** `streamlit_app.py` (or `app.py`)
   - **Python version:** 3.12 (in Advanced settings)
3. Under **App settings → Secrets**, paste the structure from `.streamlit/secrets.toml.example` and fill in your keys:

```toml
[auth]
redirect_uri = "https://<app-name>.streamlit.app/~/+/oauth2callback"
cookie_secret = "REPLACE_WITH_A_RANDOM_STRING_AT_LEAST_32_CHARS"
client_id = "YOUR_GOOGLE_WEB_CLIENT_ID"
client_secret = "YOUR_GOOGLE_WEB_CLIENT_SECRET"
server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
client_kwargs = { scope = "openid email profile", prompt = "select_account" }

[access]
owner_email = "your-account@gmail.com"

[youtube_oauth]
client_id = "YOUR_GOOGLE_WEB_CLIENT_ID"
client_secret = "YOUR_GOOGLE_WEB_CLIENT_SECRET"
redirect_uri = "https://<app-name>.streamlit.app/~/+/"

[security]
state_secret = "REPLACE_WITH_ANOTHER_RANDOM_STRING_AT_LEAST_32_CHARS"

# Shared app-wide task-ranked model routing. Model capability, not provider name,
# determines the order whenever cross-provider routing is enabled.
[ai]
provider = "gemini"
allow_model_fallbacks = true
allow_cross_provider_fallback = true

# Primary reasoning model. API billing is separate from any consumer Gemini subscription.
[gemini]
api_key = "AIza_YOUR_GEMINI_API_KEY"
model = "gemini-3.6-flash"
fallback_models = []
# Batch metadata uses its own lower-cost model profile.
batch_model = "gemini-3.5-flash-lite"
batch_fallback_models = []

# Groq is another candidate in the shared task-ranked model order when configured and enabled.
# [groq]
# api_key = "gsk_YOUR_GROQ_API_KEY"
# model = "openai/gpt-oss-120b"
```

---

## The Fine Print (Honest Technical Boundaries)

- **Audit & History Persistence:** Conversation history is not part of the hosted workspace and legacy owner-scoped chat rows are cleared on the first authenticated app launch after this update. Metadata approval audits, channel strategy history, batch jobs, and verified experiments remain separate and are retained according to their own workflows. Verified experiments and weekly scans can be saved to your private Google Sheet ("Strategist Memory") using the `drive.file` scope. The command-line script writes local files to `~/.ai-simplified-youtube/metadata_audit.jsonl`.
- **Google OAuth Testing Refresh Token Expiry:** Google specifies that refresh tokens in "Testing" mode expire after 7 days when accessing sensitive YouTube scopes. When this occurs, the app displays a clear "Reconnect needed" status pill and button rather than crashing.
- **Reporting API Reach Data Delay:** Thumbnail impressions and CTR are sourced from the asynchronous `channel_reach_basic_a1` report. When first enabled, Google can take up to 48 hours to generate the first daily report file.
- **Owner-only operation:** The hosted Strategist has no Demo Mode, synthetic channel fixtures, or simulated approval. If Google or YouTube credentials are disconnected, it asks the owner to sign in or reconnect before accessing channel data.

---

# Part 2: Agent Skills Pack (`skills/`)

The repository also includes 12 standalone agent skills and 6 Python stdlib CLI tools:

| Skill | CLI Tool | Description |
| :--- | :--- | :--- |
| `/yt-package` | `skills/yt-package/title.py` | Lints YouTube title and thumbnail pairing for duplication, mobile cutoff (40 chars), and desktop cutoff (60 chars). |
| `/yt-script` | `skills/yt-script/hookscore.py` | Scores video hooks across 5 weighted dimensions (specificity, address, stakes, curiosity, brevity). |
| `/yt-retention` | `skills/yt-retention/retention.py` | Detects audience retention cliffs and hook leaks from Studio retention exports. |
| `/yt-chapters` | `skills/yt-chapters/chapters.py` | Generates semantic video timestamps from transcripts. |
| `/yt-edit` | `skills/yt-edit/deadair.py` | Detects pauses, filler words, and dead air in scripts or captions. |
| `/yt-viral` | `skills/yt-viral/swipe.py` | Classifies title hooks and structures against viral formula patterns. |
| `/yt-optimize` | — | Comprehensive metadata optimization workflow. |
| `/yt-seo` | — | Grounded search term and tag discovery without keyword stuffing. |
| `/yt-shorts` | — | Short-form script pacing, loop structure, and hook design. |
| `/yt-audit` | — | Channel-wide audit for underperforming uploads. |
| `/yt-comment` | — | Comment triage and community engagement prompts. |
| `/yt-plan` | — | Content calendar planning based on audience demand signals. |

### Running the CLI Tools
All 6 CLI tools use only Python standard library modules (`sys`, `re`, `json`, `csv`, `math`) and have zero external dependencies:
```bash
python skills/yt-package/title.py --title "Cut LLM Latency by 80%" --thumb "PROMPT CACHING"
python skills/yt-script/hookscore.py --hook "Are you wasting 3 hours every day on video editing?"
```

---

## Testing

Run all unit tests across the connector, security gate, token store, workspace UI, studio analyzer, linter, and LLM router:
```bash
python -m unittest discover tests
```

## Gemini MCP server

A separately deployable, owner-only MCP service is available for Gemini Apps Developer Mode and Gemini CLI. It exposes channel overview, strategy run status, pending review items, owned video metadata and review-only metadata draft creation. Private YouTube Analytics/Reporting metrics remain gated by the existing YouTube derived-metrics approval flag. The MCP service has no publishing or approval tool and does not change the Streamlit runtime.

See [docs/MCP_INTEGRATION.md](docs/MCP_INTEGRATION.md) for OAuth configuration, the required Supabase migration, Cloud Run deployment and Gemini connection steps. Build it with `Dockerfile.mcp` and the isolated `requirements-mcp.txt`; do not add the MCP dependencies to the Streamlit runtime.

## Licence

MIT. Use it, change it, ship it.


## Scheduled free-model benchmark and comment review

- The synthetic benchmark runs one **10-request session** each evening at **19:00 Asia/Kolkata** for a 30-day campaign: five tasks × Gemini and Groq. Eligible free models rotate round-robin within each provider/task. OpenRouter is excluded from the scheduled benchmark and remains an opt-in, privacy-gated last-resort production fallback. No paid models are included, and benchmark results do not change production routing.
- After merging the provider-priority update, start the new cohort once from GitHub Actions → **Thirty-day Gemini and Groq primary model benchmark** → Run workflow, keeping the default `start_campaign=true`. The previous three-provider campaign remains available as historical data; scheduled runs do not create another campaign automatically.
- A separate daily job at **19:15 Asia/Kolkata** scans recent unanswered comments and can stage up to five high-confidence, safe positive/neutral reply drafts. Low-confidence, negative, spam/abusive, and fact-check-required comments are not auto-drafted.
- Comment drafts are stored as `pending_review`, surfaced in Comments Inbox, and sent through the existing Discord attention notification flow. **No comment reply is ever published by this automation**; the owner must review, edit if needed, and explicitly approve each reply in the app.
