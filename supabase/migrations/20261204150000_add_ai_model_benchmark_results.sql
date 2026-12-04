-- Private owner-only storage for synthetic model benchmark outputs and human scores.
-- No live channel content, source prompts, credentials, or viewer data are stored.
create table if not exists public.ai_model_benchmark_results (
    id uuid primary key default gen_random_uuid(),
    created_at timestamptz not null default now(),
    registry_version text not null check (char_length(registry_version) between 1 and 64),
    fixture_id text not null check (char_length(fixture_id) between 1 and 128),
    task text not null check (task in (
        'metadata_editor',
        'batch_metadata',
        'batch_parser',
        'channel_strategy',
        'playlist',
        'retention',
        'comments',
        'daily_briefing'
    )),
    provider text not null check (provider in ('gemini', 'groq', 'openrouter')),
    model_id text not null check (char_length(model_id) between 1 and 256),
    prompt_sha256 text not null check (prompt_sha256 ~ '^[a-f0-9]{64}$'),
    latency_ms integer not null default 0 check (latency_ms >= 0),
    actual_tokens integer check (actual_tokens is null or actual_tokens >= 0),
    schema_pass boolean not null,
    schema_errors jsonb not null default '[]'::jsonb,
    response_text text not null default '',
    human_scores jsonb not null default '{}'::jsonb,
    hard_failures jsonb not null default '[]'::jsonb,
    score_average numeric(3,2) not null check (score_average >= 0 and score_average <= 5),
    score_total integer not null check (score_total >= 0 and score_total <= 40),
    passed boolean not null
);

create index if not exists ai_model_benchmark_results_created_at_idx
    on public.ai_model_benchmark_results (created_at desc);
create index if not exists ai_model_benchmark_results_task_model_idx
    on public.ai_model_benchmark_results (task, provider, model_id, created_at desc);

alter table public.ai_model_benchmark_results enable row level security;
revoke all on table public.ai_model_benchmark_results from public, anon, authenticated;
grant select, insert on table public.ai_model_benchmark_results to service_role;
