-- Dispatch the shared background worker for Discord-approved metadata and
-- strategy actions, and keep dispatching while approved rows remain.
-- YouTube writes still happen only in worker.py after the existing digest,
-- owner credential, before-state and read-back checks.

-- pg_net 1.0.0 no longer grants PUBLIC access to the net schema. The
-- security-definer dispatcher runs as postgres, so grant only the permissions
-- it needs explicitly (verified against the production project's live grants).
grant usage on schema net to postgres;
grant execute on function net.http_post(text, jsonb, jsonb, jsonb, integer) to postgres;

-- The one-off Settings benchmark stores a separate LLM-judge review;
-- existing human_scores, score_average and passed remain human-owned fields.
alter table public.ai_model_benchmark_results
  add column if not exists llm_judge_review jsonb not null default '{}'::jsonb;

alter table public.batch_worker_dispatch_events
  drop constraint if exists batch_worker_dispatch_events_trigger_source_check;

alter table public.batch_worker_dispatch_events
  add constraint batch_worker_dispatch_events_trigger_source_check
  check (trigger_source in (
    'enqueue',
    'watchdog',
    'owner_retry',
    'manual_recovery',
    'metadata_approval',
    'worker_continuation'
  ));

create or replace function private.request_approved_worker_dispatch(
  p_trigger_source text default 'metadata_approval'
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $function$
declare
  v_last_status text;
  v_last_created timestamptz;
  v_token text;
  v_request_id bigint;
  v_attempts integer;
  v_active_worker boolean;
  v_has_approved_work boolean;
begin
  if p_trigger_source not in (
    'metadata_approval',
    'worker_continuation',
    'watchdog',
    'manual_recovery'
  ) then
    raise exception 'Unsupported approved-work worker trigger source.';
  end if;

  -- Serialize with batch-job dispatches. The background worker processes both
  -- batch jobs and explicitly approved Discord actions in the same invocation.
  perform pg_catalog.pg_advisory_xact_lock(
    pg_catalog.hashtext('ai-simplified-lab-batch-worker-dispatch')
  );

  select exists (
    select 1
      from public.batch_worker_runs r
     where r.status = 'running'
       and r.heartbeat_at > pg_catalog.now() - interval '15 minutes'
  )
    into v_active_worker;

  if v_active_worker then
    return pg_catalog.jsonb_build_object('status', 'worker_active');
  end if;

  select
    exists (
      select 1
        from public.metadata_editor_audits a
       where a.status = 'approved'
         and a.result ->> 'source' = 'discord'
    )
    or exists (
      select 1
        from public.channel_strategy_actions a
       where a.status = 'approved'
         and a.result ->> 'source' = 'discord'
    )
    into v_has_approved_work;

  if not v_has_approved_work then
    return pg_catalog.jsonb_build_object('status', 'no_approved_work');
  end if;

  select e.status, e.created_at
    into v_last_status, v_last_created
    from public.batch_worker_dispatch_events e
   where e.batch_job_id is null
     and e.trigger_source in (
       'metadata_approval',
       'worker_continuation',
       'watchdog',
       'manual_recovery'
     )
   order by e.id desc
   limit 1;

  -- A worker continuation is requested only after the previous invocation has
  -- marked its heartbeat completed. It must be allowed through the prior
  -- dispatch cooldown so approved rows beyond the per-run limit can proceed.
  if p_trigger_source <> 'worker_continuation'
     and p_trigger_source <> 'manual_recovery' then
    if v_last_status = 'dispatch_submitted'
       and v_last_created > pg_catalog.now() - interval '2 minutes' then
      return pg_catalog.jsonb_build_object('status', 'dispatch_pending');
    end if;

    if v_last_status = 'dispatch_accepted'
       and v_last_created > pg_catalog.now() - interval '7 minutes' then
      return pg_catalog.jsonb_build_object('status', 'dispatch_accepted');
    end if;

    if v_last_status = 'dispatch_failed'
       and v_last_created > pg_catalog.now() - interval '2 minutes' then
      return pg_catalog.jsonb_build_object('status', 'dispatch_cooldown');
    end if;

    if v_last_status = 'secret_missing'
       and v_last_created > pg_catalog.now() - interval '1 hour' then
      return pg_catalog.jsonb_build_object('status', 'secret_missing');
    end if;

    if v_last_status = 'dispatch_exhausted'
       and v_last_created > pg_catalog.now() - interval '30 minutes' then
      return pg_catalog.jsonb_build_object('status', 'dispatch_exhausted');
    end if;
  end if;

  select count(*)
    into v_attempts
    from public.batch_worker_dispatch_events e
   where e.batch_job_id is null
     and e.trigger_source in (
       'metadata_approval',
       'worker_continuation',
       'watchdog'
     )
     and e.request_id is not null
     and e.created_at > pg_catalog.now() - interval '1 hour';

  if v_attempts >= 5 and p_trigger_source <> 'manual_recovery' then
    insert into public.batch_worker_dispatch_events
      (batch_job_id, trigger_source, status, detail)
    values
      (null, p_trigger_source, 'dispatch_exhausted',
       'The approved-work worker did not start after five dispatch attempts in one hour. Approved rows remain preserved for manual recovery.');
    return pg_catalog.jsonb_build_object('status', 'dispatch_exhausted');
  end if;

  select s.decrypted_secret
    into v_token
    from vault.decrypted_secrets s
   where s.name = 'github_strategist_watchdog_token'
   limit 1;

  if v_token is null or pg_catalog.length(v_token) < 20 then
    insert into public.batch_worker_dispatch_events
      (batch_job_id, trigger_source, status, detail)
    values
      (null, p_trigger_source, 'secret_missing',
       'Vault secret github_strategist_watchdog_token is unavailable; approved rows remain queued for recovery.');
    return pg_catalog.jsonb_build_object('status', 'secret_missing');
  end if;

  v_request_id := net.http_post(
    url := 'https://api.github.com/repos/aisimplified280-png/youtube-strategist/actions/workflows/background-worker.yml/dispatches',
    body := pg_catalog.jsonb_build_object('ref', 'main'),
    headers := pg_catalog.jsonb_build_object(
      'Accept', 'application/vnd.github+json',
      'Authorization', 'Bearer ' || v_token,
      'Content-Type', 'application/json',
      'X-GitHub-Api-Version', '2022-11-28',
      'User-Agent', 'AI-Simplified-Lab-Approved-Worker'
    ),
    timeout_milliseconds := 10000
  );

  insert into public.batch_worker_dispatch_events
    (batch_job_id, trigger_source, status, request_id, detail)
  values
    (null, p_trigger_source, 'dispatch_submitted', v_request_id,
     'Submitted a background-worker dispatch for explicitly approved Discord metadata/strategy actions.');

  return pg_catalog.jsonb_build_object(
    'status', 'dispatch_submitted',
    'request_id', v_request_id
  );
exception
  when others then
    insert into public.batch_worker_dispatch_events
      (batch_job_id, trigger_source, status, detail)
    values
      (null, p_trigger_source, 'dispatch_failed',
       'Approved-work dispatch failed (' || sqlstate || '): ' || pg_catalog.left(sqlerrm, 500));
    return pg_catalog.jsonb_build_object(
      'status', 'dispatch_failed',
      'error_code', sqlstate
    );
end;
$function$;

create or replace function public.request_approved_worker_dispatch(
  p_trigger_source text default 'metadata_approval'
)
returns jsonb
language sql
security definer
set search_path = ''
as $function$
  select private.request_approved_worker_dispatch(p_trigger_source);
$function$;

revoke all on function private.request_approved_worker_dispatch(text)
  from public, anon, authenticated;
grant execute on function private.request_approved_worker_dispatch(text) to postgres;

revoke all on function public.request_approved_worker_dispatch(text)
  from public, anon, authenticated;
grant execute on function public.request_approved_worker_dispatch(text) to service_role;

-- Extend the existing two-minute watchdog: queued batch jobs remain first-class,
-- but approved Discord work also gets recovered when no batch job is queued.
create or replace function private.batch_worker_watchdog_tick()
returns void
language plpgsql
security definer
set search_path = ''
as $function$
declare
  v_job_id uuid;
begin
  update public.batch_worker_dispatch_events e
     set status = case
           when r.status_code between 200 and 299 then 'dispatch_accepted'
           else 'dispatch_failed'
         end,
         http_status_code = r.status_code,
         response_excerpt = pg_catalog.left(coalesce(r.content, r.error_msg, ''), 700),
         detail = case
           when r.status_code between 200 and 299 then 'GitHub accepted the background worker dispatch.'
           else 'GitHub rejected the background worker dispatch; inspect the HTTP status and response excerpt.'
         end,
         updated_at = pg_catalog.now()
    from net._http_response r
   where e.request_id = r.id
     and e.status = 'dispatch_submitted';

  update public.batch_worker_dispatch_events e
     set status = 'worker_detected',
         detail = 'The worker claimed this batch job and began processing it.',
         updated_at = pg_catalog.now()
    from public.batch_jobs j
   where e.batch_job_id = j.id
     and e.status = 'dispatch_accepted'
     and j.status <> 'queued'
     and j.updated_at >= e.created_at;

  update public.batch_worker_dispatch_events e
     set status = 'worker_detected',
         detail = 'The background worker started after the approved-work dispatch.',
         updated_at = pg_catalog.now()
    from public.batch_worker_runs r
   where e.batch_job_id is null
     and e.status = 'dispatch_accepted'
     and r.trigger_event = 'workflow_dispatch'
     and r.started_at >= e.created_at;

  select j.id
    into v_job_id
    from public.batch_jobs j
   where j.status = 'queued'
      or (j.status = 'running' and j.lease_expires_at < pg_catalog.now())
   order by j.created_at asc
   limit 1;

  if v_job_id is not null then
    perform private.request_batch_worker(v_job_id, 'watchdog');
  else
    perform private.request_approved_worker_dispatch('watchdog');
  end if;
end;
$function$;

revoke all on function private.batch_worker_watchdog_tick()
  from public, anon, authenticated;
grant execute on function private.batch_worker_watchdog_tick() to postgres;
