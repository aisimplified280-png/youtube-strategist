-- Keep each 30-day benchmark cohort pinned to one exact registry and fixture version.
-- A registry/dataset change cancels the old cohort; an explicit start_campaign dispatch
-- then creates a clean campaign using the current code snapshot.
-- Switch to one synthetic free-model benchmark session each evening for 30 days.
alter table public.ai_model_benchmark_campaigns drop constraint if exists ai_model_benchmark_campaigns_max_sessions_check;
alter table public.ai_model_benchmark_campaigns add constraint ai_model_benchmark_campaigns_max_sessions_check check (max_sessions in (14, 28, 30));
alter table public.ai_model_benchmark_campaigns alter column max_sessions set default 30;
alter table public.ai_model_benchmark_campaigns drop constraint if exists ai_model_benchmark_campaigns_sessions_started_check;
alter table public.ai_model_benchmark_campaigns add constraint ai_model_benchmark_campaigns_sessions_started_check check (sessions_started between 0 and 30);
alter table public.ai_model_benchmark_sessions drop constraint if exists ai_model_benchmark_sessions_session_number_check;
alter table public.ai_model_benchmark_sessions add constraint ai_model_benchmark_sessions_session_number_check check (session_number between 1 and 30);

-- Preserve the old twice-daily campaign as history; the new campaign starts explicitly from workflow_dispatch.
update public.ai_model_benchmark_campaigns
set status = 'cancelled', finished_at = coalesce(finished_at, now())
where status = 'active';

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
    select * into v_campaign
    from public.ai_model_benchmark_campaigns
    where status = 'active'
    order by created_at desc
    limit 1
    for update;

    -- A campaign is a fixed experiment. Never mix results produced from
    -- different registry or fixture versions in the same 30-session cohort.
    if found and (
        v_campaign.registry_version is distinct from p_registry_version
        or v_campaign.dataset_id is distinct from p_dataset_id
    ) then
        update public.ai_model_benchmark_campaigns
        set status = 'cancelled', finished_at = coalesce(finished_at, now())
        where id = v_campaign.id;
        v_campaign := null;
    end if;

    if v_campaign.id is not null
       and (now() >= v_campaign.ends_at or v_campaign.sessions_started >= v_campaign.max_sessions) then
        update public.ai_model_benchmark_campaigns
        set status = 'completed', finished_at = coalesce(finished_at, now())
        where id = v_campaign.id;
        v_campaign := null;
    end if;

    if v_campaign.id is null then
        if not p_start_campaign then
            return jsonb_build_object('available', false, 'reason', 'no_active_campaign');
        end if;
        insert into public.ai_model_benchmark_campaigns (
            status, started_at, ends_at, max_sessions, sessions_started, registry_version, dataset_id
        ) values (
            'active', now(), now() + interval '30 days', 30, 0, p_registry_version, p_dataset_id
        ) returning * into v_campaign;
    end if;

    update public.ai_model_benchmark_sessions
    set status = 'partial', finished_at = now(),
        summary = coalesce(summary, '{}'::jsonb) || jsonb_build_object(
            'interrupted', true, 'interruption_reason', 'stale_session'
        )
    where campaign_id = v_campaign.id and status = 'running'
      and started_at < now() - interval '90 minutes';

    v_session_number := v_campaign.sessions_started + 1;
    update public.ai_model_benchmark_campaigns
    set sessions_started = v_session_number
    where id = v_campaign.id;

    insert into public.ai_model_benchmark_sessions (campaign_id, session_number, status, expected_results)
    values (v_campaign.id, v_session_number, 'running', greatest(1, least(coalesce(p_expected_results, 15), 100)))
    returning id into v_session_id;

    return jsonb_build_object(
        'available', true, 'campaign_id', v_campaign.id, 'session_id', v_session_id,
        'session_number', v_session_number, 'max_sessions', v_campaign.max_sessions,
        'started_at', v_campaign.started_at, 'ends_at', v_campaign.ends_at
    );
exception
    when unique_violation then
        return jsonb_build_object('available', false, 'reason', 'campaign_or_session_already_claimed');
end;
$$;

revoke all on function public.claim_ai_model_benchmark_session(boolean, text, text, integer) from public, anon, authenticated;
grant execute on function public.claim_ai_model_benchmark_session(boolean, text, text, integer) to service_role;
