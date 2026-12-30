# Discord owner alerts and commands

The Discord integration has two parts:

- **Slash commands and review controls** use the Supabase `discord-interactions` Edge Function.
- **Proactive alerts** use the existing `DISCORD_WEBHOOK_URL` from GitHub Actions.

## Available slash commands

| Command | Purpose | Can write to YouTube? |
|---|---|---|
| `/approvals` | Loads pending Channel Strategist and Metadata Editor proposals. Each card has Approve & Publish / Reject buttons. Eligible metadata proposals can also be approved as a time-limited batch. Schedule changes are always individual. | Approval only; the existing worker performs and verifies the write. |
| `/status` | Read-only queue counts, recent publishing issues, and the latest daily/weekly/monthly Strategist runs. | No |
| `/attention` | Read-only list of saved pending reviews and recent publishing/verification issues, including recent comment-reply drafts. | No |

All three commands are owner-only and return ephemeral responses. `/status` and `/attention` acknowledge immediately, then load their data in the background.

Comment replies remain manual approval only in the Comments Inbox. They are not publishable from a Discord button. Use `/attention` to see whether comment drafts are waiting, then open the app to edit and approve the exact reply.

## Proactive notifications

The daily, weekly and monthly Channel Strategist workflows already send notifications for:

- Channel Strategist proposals requiring review.
- Adaptive schedule recommendations.
- Successful metadata publishing and shadow-mode proposals.
- Strategist failures and partial runs.

The five-minute background worker additionally scans saved owner queues and sends deduplicated alerts for:

- New full Metadata Editor drafts from every source, including Gemini MCP proposals staged by `create_metadata_review_proposal`. Gemini-created entries are labeled **Gemini MCP suggestion** and include the draft ID and video link in Discord.
- All pending comment-reply drafts that still require manual approval, including older drafts until they are resolved. Older drafts are flagged for a fresh human check in Comments Inbox.
- Metadata or comment publishing failures, stale proposals, unverified writes, and replies held by YouTube moderation.

A notification marker is attached to the existing owner-scoped record and tied to its approval digest. Editing a draft changes its digest and can trigger a fresh alert; unchanged records do not ping Discord every five minutes. Notification delivery is best-effort and never changes the publishing worker's outcome.

The scheduled all-free-model benchmark also sends a compact Discord summary after each clean session. Incomplete persistence, failed/skipped attempts, schema-quality regressions, or a benchmark worker crash produce a high-priority attention alert. A final GitHub Actions fallback covers setup failures that happen before the Python notification code can run. These alerts link to the exact workflow run and do not change production model routing.

The bot does not automatically approve or publish a comment reply. A Discord alert only asks you to review it in the app.

## Current workspace limitations

Playlist Intelligence plans and Retention Intelligence curves/diagnoses are currently held in Streamlit session state. They are not durable owner review records, so they do not yet appear in `/attention` or generate proactive Discord alerts. Channel schedule recommendations are durable and already flow through the Strategist review notifications. The free Render MCP service is intentionally allowed to sleep; we do not continuously ping `/health` because that would keep the free instance awake. Consequently, Render uptime/sleep state is not a separate proactive Discord alert at this time.

## Flow and safety

1. Discord sends an interaction to the Supabase Edge Function.
2. The function verifies Discord's Ed25519 signature and rejects timestamps outside a five-minute window.
3. Only the exact configured Discord user ID is authorised.
4. `/approvals` loads up to five pending metadata proposals at a time, with video links and proposal-bound Approve & Publish / Reject buttons.
5. The approval button includes the proposal digest. A conditional database update accepts only the exact still-pending proposal shown to the owner.
6. The existing GitHub Actions background worker claims Discord-sourced approved rows, rechecks live YouTube metadata and the full proposal digest, performs the write, and verifies the read-back. Reject never writes to YouTube.

The Edge Function does not hold YouTube OAuth credentials and cannot publish directly. The background worker remains the only component that performs Discord-approved YouTube writes.

## Required Edge Function secrets

Configure these as Supabase Edge Function secrets:

- `DISCORD_APPLICATION_PUBLIC_KEY`: Discord Developer Portal → General Information → Public Key.
- `DISCORD_OWNER_USER_ID`: your personal numeric Discord user ID (not the bot ID).
- `SUPABASE_URL`: existing project URL.
- `SUPABASE_SERVICE_ROLE_KEY`: service-role key. Keep it server-side only.

The bot token is used only by the GitHub Actions command-registration workflow. Store it as the GitHub Actions secret `DISCORD_BOT_TOKEN`; do not add it to Supabase Edge Function secrets. Never put any credentials in Git.

## Deploy and configure

1. Deploy `supabase/functions/discord-interactions/index.ts` as `discord-interactions`.
2. Disable Supabase JWT verification for this function. Discord signs the raw request body; Supabase JWT authentication is not used.
3. Set the Edge Function secrets listed above.
4. In Discord Developer Portal → General Information, set Interactions Endpoint URL to:
   `https://<project-ref>.supabase.co/functions/v1/discord-interactions`
5. Add these repository secrets in GitHub → Settings → Secrets and variables → Actions:
   - `DISCORD_APPLICATION_ID`: Discord Developer Portal → General Information → Application ID.
   - `DISCORD_BOT_TOKEN`: Discord Developer Portal → Bot → Token.
   - `DISCORD_WEBHOOK_URL`: the private channel webhook used for notifications.
   Never paste any of these values into chat or commit them to Git.
6. Open GitHub → Actions → **Register Discord slash commands** → **Run workflow**. This registers `/approvals`, `/status`, and `/attention`. Global command propagation can take a short while.
7. Apply `supabase/migrations/20261201230000_comment_reply_moderation_attention_statuses.sql` so YouTube-held and likely-spam reply outcomes are stored and deduplicated correctly.
8. Test `/status` and `/attention`, then test `/approvals` with one pending metadata proposal before normal use.

## Security and operational notes

- The function resolves the only active YouTube owner credential from the server-side OAuth table and fails closed if it finds zero or multiple active owners.
- Old signed requests are rejected; the pending-to-approved/rejected status transition prevents repeat decisions, and the interaction ID is retained in the audit result.
- The worker claims only rows with both `status=approved` and `result.source=discord`; it then rechecks live metadata and the full proposal digest before writing.
- Comment replies remain manual approval only, including when their alert is delivered to Discord.
- The background worker's notification scanner is read-only except for saving a notification marker to the existing owner-scoped record. It never changes an item's review status.
- Notification delivery failures never change the worker's publishing outcome.
