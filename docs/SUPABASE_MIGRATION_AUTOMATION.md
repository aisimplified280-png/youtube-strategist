# Supabase migration automation

This repository deploys database migrations to the existing production project
`youtube-strategist` (`qvmilqrjgzfwxgzbwhgg`) from GitHub Actions. No local
Supabase CLI, manual SQL editor paste, or paid Supabase feature is required.

## One-time GitHub secret setup

In GitHub, open **Settings → Secrets and variables → Actions → Repository secrets**
and add these two secrets:

- `SUPABASE_ACCESS_TOKEN`: a Supabase personal access token.
- `SUPABASE_DB_PASSWORD`: the database password for the existing
  `youtube-strategist` project.

Create the access token from your Supabase account's Access Tokens page. The
database password is the password for this project, not the service-role key.
Do not put either value in source control, a workflow variable, an issue, or chat.
The project reference is already configured in the workflow, so no third secret
or repository variable is needed.

## One-time history bootstrap

The live project had 24 migration-history rows, but 14 of those rows used
timestamps different from the current migration filenames. Five more migration
files were already represented in the live schema but had no matching history
row. The workflow contains a read-only preflight that checks the known legacy
history and the corresponding live objects before it changes the history.

After adding the two secrets:

1. Open **Actions → Supabase database migrations → Run workflow**.
2. Select the `main` branch.
3. Set **reconcile_existing_history** to **true**.
4. Start the workflow and confirm the final deployment verification passes.

The reconciliation changes only Supabase's migration tracking records. It does
not re-run SQL from the 29 migrations already reflected in the live schema, and
it does not drop tables, rewrite rows, or reset the database. It replaces the
14 superseded timestamp entries with the current repository versions and
registers the five verified-but-untracked migrations.

After reconciliation, the workflow deploys the two genuinely pending migrations:

- `20261204120000_add_openrouter_to_ai_usage_ledger.sql`
- `20261204150000_add_ai_model_benchmark_results.sql`

The read-only postflight then verifies the OpenRouter usage constraint/functions,
the benchmark table, RLS, restricted grants, and migration history.

If the initial run stops during history reconciliation, the preflight accepts
the known partial states produced by that repair so the same manual workflow
can be safely re-run. If the history baseline check has already passed but the
deployment failed later, run the workflow again with
**reconcile_existing_history** left **false**; it will verify the baseline and
retry only migrations still pending in Supabase's migration history.

## Future workflow

Once the one-time bootstrap succeeds, every commit merged or pushed to `main`
that adds a file under `supabase/migrations/` automatically runs:

1. A read-only check that the reconciled baseline is present.
2. A migration-status listing and dry-run preview.
3. `supabase db push` for pending migrations only.
4. A read-only verification of the core migration baseline.

The workflow is serialized so two deployment runs cannot race each other.
It never runs `db reset`, `db reset --linked`, or `--include-seed`.

## Migration authoring rule

Treat applied migration files as immutable. For every future database change,
add a new timestamped SQL file under `supabase/migrations/`; do not edit or
rename a migration that has already been applied. The workflow deploys only
pending versioned migrations.

The deployment uses the Supabase CLI through GitHub Actions and works on the
existing project without Supabase Branching or any paid preview database.
