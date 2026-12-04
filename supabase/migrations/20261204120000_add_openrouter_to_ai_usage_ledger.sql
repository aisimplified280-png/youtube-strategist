-- Extend the application-wide AI usage ledger to OpenRouter free inference.
-- The key fingerprint is a one-way SHA-256 digest; raw API keys are never stored.
alter table public.ai_usage_daily drop constraint if exists ai_usage_daily_provider_check;
alter table public.ai_usage_daily add constraint ai_usage_daily_provider_check check (provider in ('gemini', 'groq', 'openrouter'));

create or replace function public.reserve_ai_usage(
    credential_fingerprint text not null check (credential_fingerprint ~ '^[a-f0-9]{64}$'),
    provider text not null check (provider in ('gemini', 'groq')),
    usage_date date not null,
    request_count integer not null default 0 check (request_count >= 0),
    reserved_tokens bigint not null default 0 check (reserved_tokens >= 0),
    actual_tokens bigint not null default 0 check (actual_tokens >= 0),
    updated_at timestamptz not null default now(),
    primary key (credential_fingerprint, provider, usage_date)
);

alter table public.ai_usage_daily enable row level security;
revoke all on table public.ai_usage_daily from public, anon, authenticated;
grant select, insert, update on table public.ai_usage_daily to service_role;

create or replace function public.reserve_ai_usage(
    p_credential_fingerprint text,
    p_provider text,
    p_usage_date date,
    p_reserved_tokens bigint,
    p_max_requests integer,
    p_max_tokens bigint
) returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    updated_row public.ai_usage_daily%rowtype;
    current_row public.ai_usage_daily%rowtype;
begin
    if p_credential_fingerprint !~ '^[a-f0-9]{64}$'
       or p_provider not in ('gemini', 'groq', 'openrouter')
       or p_reserved_tokens < 0
       or p_max_requests < 1
       or p_max_tokens < 1 then
        raise exception 'Invalid AI usage reservation arguments';
    end if;

    insert into public.ai_usage_daily (
        credential_fingerprint, provider, usage_date
    ) values (
        p_credential_fingerprint, p_provider, p_usage_date
    ) on conflict do nothing;

    update public.ai_usage_daily
       set request_count = request_count + 1,
           reserved_tokens = reserved_tokens + p_reserved_tokens,
           updated_at = now()
     where credential_fingerprint = p_credential_fingerprint
       and provider = p_provider
       and usage_date = p_usage_date
       and request_count < p_max_requests
       and actual_tokens + reserved_tokens + p_reserved_tokens <= p_max_tokens
    returning * into updated_row;

    if found then
        return jsonb_build_object(
            'allowed', true,
            'request_count', updated_row.request_count,
            'reserved_tokens', updated_row.reserved_tokens,
            'actual_tokens', updated_row.actual_tokens
        );
    end if;

    select * into current_row
      from public.ai_usage_daily
     where credential_fingerprint = p_credential_fingerprint
       and provider = p_provider
       and usage_date = p_usage_date;

    return jsonb_build_object(
        'allowed', false,
        'reason', case
            when current_row.request_count >= p_max_requests then 'daily_request_budget_exhausted'
            else 'daily_token_budget_exhausted'
        end,
        'request_count', current_row.request_count,
        'reserved_tokens', current_row.reserved_tokens,
        'actual_tokens', current_row.actual_tokens
    );
end;
$$;

create or replace function public.settle_ai_usage(
    p_credential_fingerprint text,
    p_provider text,
    p_usage_date date,
    p_reserved_tokens bigint,
    p_actual_tokens bigint
) returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    updated_row public.ai_usage_daily%rowtype;
begin
    if p_credential_fingerprint !~ '^[a-f0-9]{64}$'
       or p_provider not in ('gemini', 'groq')
       or p_reserved_tokens < 0
       or p_actual_tokens < 0 then
        raise exception 'Invalid AI usage settlement arguments';
    end if;

    update public.ai_usage_daily
       set reserved_tokens = greatest(0, reserved_tokens - p_reserved_tokens),
           actual_tokens = actual_tokens + p_actual_tokens,
           updated_at = now()
     where credential_fingerprint = p_credential_fingerprint
       and provider = p_provider
       and usage_date = p_usage_date
    returning * into updated_row;

    if not found then
        return jsonb_build_object('settled', false, 'reason', 'reservation_not_found');
    end if;

    return jsonb_build_object(
        'settled', true,
        'request_count', updated_row.request_count,
        'reserved_tokens', updated_row.reserved_tokens,
        'actual_tokens', updated_row.actual_tokens
    );
end;
$$;

revoke all on function public.reserve_ai_usage(text, text, date, bigint, integer, bigint) from public, anon, authenticated;
revoke all on function public.settle_ai_usage(text, text, date, bigint, bigint) from public, anon, authenticated;
grant execute on function public.reserve_ai_usage(text, text, date, bigint, integer, bigint) to service_role;
grant execute on function public.settle_ai_usage(text, text, date, bigint, bigint) to service_role;
