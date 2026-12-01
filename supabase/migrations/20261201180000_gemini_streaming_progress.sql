-- Persist bounded Gemini streaming diagnostics for the owner-facing live progress panel.
alter table public.channel_strategy_runs
  add column if not exists gemini_progress jsonb not null default '{}'::jsonb;

comment on column public.channel_strategy_runs.gemini_progress is
  'Owner-scoped, bounded Gemini streaming progress. Contains a short partial response preview and timing metadata; never used as a strategy or publishing input.';
