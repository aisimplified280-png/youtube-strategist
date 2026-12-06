-- Owner-triggered, synthetic-only availability checks for exact OpenRouter free model IDs.
create table if not exists public.openrouter_model_access_checks (
    id uuid primary key default gen_random_uuid(),
    batch_id uuid not null,
    model_id text not null check (char_length(model_id) between 1 and 256),
    model_name text not null default '',
    catalog_listed boolean not null default false,
    free_price boolean not null default false,
    supports_json boolean not null default false,
    status text not null check (status in (
        'working',
        'upstream_rate_limited',
        'account_minute_limited',
        'account_daily_limited',
        'key_rejected',
        'free_access_or_credits_required',
        'forbidden',
        'model_unavailable',
        'rate_limited_source_unknown',
        'temporary_provider_failure',
        'request_failed',
        'empty_response',
        'not_in_live_catalog',
        'not_confirmed_free',
        'budget_skipped',
        'budget_unavailable',
        'not_tested_budget_stopped'
    )),
    http_status integer,
    limit_source text not null default '',
    provider_name text not null default '',
    error_code text not null default '',
    latency_ms integer check (latency_ms is null or latency_ms >= 0),
    actual_tokens integer check (actual_tokens is null or actual_tokens >= 0),
    error_message text not null default '',
    response_excerpt text not null default '',
    checked_at timestamptz not null default now(),
    unique (batch_id, model_id)
);

create index if not exists openrouter_model_access_checks_batch_idx
    on public.openrouter_model_access_checks (batch_id, model_id);
create index if not exists openrouter_model_access_checks_checked_at_idx
    on public.openrouter_model_access_checks (checked_at desc);

alter table public.openrouter_model_access_checks enable row level security;
revoke all on public.openrouter_model_access_checks from public, anon, authenticated;
grant select, insert on public.openrouter_model_access_checks to service_role;
