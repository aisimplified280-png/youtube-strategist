-- Private tracking for a one-week, synthetic-only, cross-provider model benchmark.
create table if not exists public.ai_model_benchmark_campaigns (
    id uuid primary key default gen_random_uuid(),
    status text not null default 'active'
        check (status in ('active', 'completed', 'cancelled')),
    started_at timestamptz not null default now(),
    ends_at timestamptz not null,
    finished_at timestamptz,
    max_sessions integer not null default 14 check (max_sessions = 14),
    sessions_started integer not null default 0 check (sessions_started between 0 and 14),
    registry_version text not null check (char_length(registry_version) between 1 and 64),
    dataset_id text not null check (char_length(dataset_id) between 1 and 128),
    created_at timestamptz not null default now()
);

create unique index if not exists ai_model_benchmark_one_active_campaign_idx
    on public.ai_model_benchmark_campaigns (status)
    where status = 'active';

create table if not exists public.ai_model_benchmark_sessions (
    id uuid primary key default gen_random_uuid(),
    campaign_id uuid not null references public.ai_model_benchmark_campaigns(id) on delete cascade,
    session_number integer not null check (session_number between 1 and 14),
    status text not null default 'running'
        check (status in ('running', 'completed', 'partial', 'failed')),
    expected_results integer not null default 15 check (expected_results between 1 and 100),
    completed_results integer not null default 0 check (completed_results >= 0),
    failed_results integer not null default 0 check (failed_results >= 0),
    skipped_results integer not null default 0 check (skipped_results >= 0),
    summary jsonb not null default '{}'::jsonb,
    started_at timestamptz not null default now(),
    finished_at timestamptz,
    created_at timestamptz not null default now(),
    unique (campaign_id, session_number)
);

create table if not exists public.ai_model_benchmark_batch_results (
    id uuid primary key default gen_random_uuid(),
    campaign_id uuid not null references public.ai_model_benchmark_campaigns(id) on delete cascade,
    session_id uuid not null references public.ai_model_benchmark_sessions(id) on delete cascade,
    task text not null check (task in (
        'metadata_editor', 'channel_strategy', 'playlist', 'retention', 'comments'
    )),
    fixture_id text not null check (char_length(fixture_id) between 1 and 128),
    provider text not null check (provider in ('gemini', 'groq', 'openrouter')),
    model_id text not null check (char_length(model_id) between 1 and 256),
    prompt_sha256 text not null check (prompt_sha256 ~ '^[a-f0-9]{64}$'),
    request_status text not null check (request_status in ('success', 'failed', 'skipped')),
    schema_pass boolean,
    schema_errors jsonb not null default '[]'::jsonb,
    automated_checks jsonb not null default '{}'::jsonb,
    response_text text not null default '',
    latency_ms integer check (latency_ms is null or latency_ms >= 0),
    actual_tokens integer check (actual_tokens is null or actual_tokens >= 0),
    error_type text not null default '',
    error_message text not null default '',
    human_scores jsonb not null default '{}'::jsonb,
    hard_failures jsonb not null default '[]'::jsonb,
    score_average numeric(3,2) check (score_average is null or (score_average >= 0 and score_average <= 5)),
    score_total integer check (score_total is null or (score_total >= 0 and score_total <= 40)),
    passed boolean,
    reviewed_at timestamptz,
    created_at timestamptz not null default now(),
    unique (session_id, task, provider)
);

create index if not exists ai_model_benchmark_campaigns_created_at_idx
    on public.ai_model_benchmark_campaigns (created_at desc);
create index if not exists ai_model_benchmark_sessions_campaign_idx
    on public.ai_model_benchmark_sessions (campaign_id, session_number desc);
create index if not exists ai_model_benchmark_batch_results_campaign_idx
    on public.ai_model_benchmark_batch_results (campaign_id, task, provider, created_at desc);

alter table public.ai_model_benchmark_campaigns enable row level security;
alter table public.ai_model_benchmark_sessions enable row level security;
alter table public.ai_model_benchmark_batch_results enable row level security;

revoke all on public.ai_model_benchmark_campaigns from public, anon, authenticated;
revoke all on public.ai_model_benchmark_sessions from public, anon, authenticated;
revoke all on public.ai_model_benchmark_batch_results from public, anon, authenticated;
grant select, insert, update on public.ai_model_benchmark_campaigns to service_role;
grant select, insert, update on public.ai_model_benchmark_sessions to service_role;
grant select, insert, update on public.ai_model_benchmark_batch_results to service_role;

-- A single RPC takes the row lock, starts the campaign only when explicitly requested,
-- and atomically claims exactly one of the 14 sessions. Scheduled events never auto-start.
create or replace function public.claim_ai_model_benchmark_session(
    p_start_campaign boolean default false,
    p_registry_version text default '',
    p_dataset_id text default '',
    p_expected_results integer default 15
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_campaign public.ai_model_benchmark_campaigns%rowtype;
    v_session_id uuid;
    v_session_number integer;
begin
    select *
      into v_campaign
      from public.ai_model_benchmark_campaigns
     where status = 'active'
     order by created_at desc
     limit 1
     for update;

    if not found then
        if not p_start_campaign then
            return jsonb_build_object('available', false, 'reason', 'no_active_campaign');
        end if;

        insert into public.ai_model_benchmark_campaigns (
            status, started_at, ends_at, max_sessions, sessions_started,
            registry_version, dataset_id
        )
        values (
            'active', now(), now() + interval '7 days', 14, 0,
            p_registry_version, p_dataset_id
        )
        returning * into v_campaign;
    end if;

    if now() >= v_campaign.ends_at or v_campaign.sessions_started >= v_campaign.max_sessions then
        update public.ai_model_benchmark_campaigns
           set status = 'completed',
               finished_at = coalesce(finished_at, now())
         where id = v_campaign.id;
        return jsonb_build_object('available', false, 'reason', 'campaign_complete');
    end if;

    update public.ai_model_benchmark_sessions
       set status = 'partial',
           finished_at = now(),
           summary = coalesce(summary, '{}'::jsonb)
                     || jsonb_build_object('interrupted', true, 'interruption_reason', 'stale_session')
     where campaign_id = v_campaign.id
       and status = 'running'
       and started_at < now() - interval '90 minutes';

    v_session_number := v_campaign.sessions_started + 1;

    update public.ai_model_benchmark_campaigns
       set sessions_started = v_session_number
     where id = v_campaign.id;

    insert into public.ai_model_benchmark_sessions (
        campaign_id, session_number, status, expected_results
    )
    values (
        v_campaign.id, v_session_number, 'running',
        greatest(1, least(coalesce(p_expected_results, 15), 100))
    )
    returning id into v_session_id;

    return jsonb_build_object(
        'available', true,
        'campaign_id', v_campaign.id,
        'session_id', v_session_id,
        'session_number', v_session_number,
        'max_sessions', v_campaign.max_sessions,
        'started_at', v_campaign.started_at,
        'ends_at', v_campaign.ends_at
    );
exception
    when unique_violation then
        return jsonb_build_object('available', false, 'reason', 'campaign_or_session_already_claimed');
end;
$$;

revoke all on function public.claim_ai_model_benchmark_session(boolean, text, text, integer)
    from public, anon, authenticated;
grant execute on function public.claim_ai_model_benchmark_session(boolean, text, text, integer)
    to service_role;
