-- Historical, owner-scoped evidence for Channel Intelligence.
-- Only the verified, owner-authorized service-role worker writes these tables.
-- Raw Analytics/Reporting statistics are retained as Authorized Data; current
-- video metadata is refreshed on every scan and old revisions expire after 30d.

create table if not exists public.channel_video_daily_metrics (
  owner_key text not null,
  video_id text not null check (video_id ~ '^[A-Za-z0-9_-]{11}$'),
  metric_date date not null,
  views numeric,
  watch_time_minutes numeric,
  average_view_duration_seconds numeric,
  average_view_percentage numeric,
  likes numeric,
  comments numeric,
  shares numeric,
  subscribers_gained numeric,
  subscribers_lost numeric,
  source text not null default 'youtube_reporting_api',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (owner_key, video_id, metric_date)
);

create index if not exists channel_video_daily_metrics_owner_date_idx
  on public.channel_video_daily_metrics (owner_key, metric_date desc);
create index if not exists channel_video_daily_metrics_owner_video_idx
  on public.channel_video_daily_metrics (owner_key, video_id, metric_date desc);

create table if not exists public.channel_video_metadata_revisions (
  id uuid primary key default gen_random_uuid(),
  owner_key text not null,
  video_id text not null check (video_id ~ '^[A-Za-z0-9_-]{11}$'),
  metadata_hash text not null check (length(metadata_hash) = 64),
  metadata_snapshot jsonb not null,
  published_at timestamptz,
  creator_content_type text,
  duration_seconds integer,
  first_observed_at timestamptz not null default now(),
  last_verified_at timestamptz not null default now(),
  unique (owner_key, video_id, metadata_hash)
);

create index if not exists channel_video_metadata_revisions_owner_video_idx
  on public.channel_video_metadata_revisions (owner_key, video_id, first_observed_at desc);
create index if not exists channel_video_metadata_revisions_last_verified_idx
  on public.channel_video_metadata_revisions (last_verified_at);

-- Refresh the current metadata revision while preserving its first observation.
-- Superseded revisions are removed by prune_channel_intelligence_history after
-- their 30-day refresh period expires.
create or replace function public.record_channel_video_metadata_revisions(
  p_owner_key text,
  p_revisions jsonb
)
returns integer
language plpgsql
security invoker
set search_path = pg_catalog, public
as $fn$
declare
  v_count integer := 0;
begin
  if coalesce(trim(p_owner_key), '') = '' then
    raise exception 'owner_key is required';
  end if;
  if p_revisions is null or jsonb_typeof(p_revisions) <> 'array' then
    raise exception 'revisions must be a JSON array';
  end if;

  insert into public.channel_video_metadata_revisions (
    owner_key, video_id, metadata_hash, metadata_snapshot,
    published_at, creator_content_type, duration_seconds,
    first_observed_at, last_verified_at
  )
  select
    p_owner_key,
    revision.video_id,
    revision.metadata_hash,
    revision.metadata_snapshot,
    revision.published_at,
    revision.creator_content_type,
    revision.duration_seconds,
    now(),
    now()
  from jsonb_to_recordset(p_revisions) as revision(
    video_id text,
    metadata_hash text,
    metadata_snapshot jsonb,
    published_at timestamptz,
    creator_content_type text,
    duration_seconds integer
  )
  where revision.video_id ~ '^[A-Za-z0-9_-]{11}$'
    and length(revision.metadata_hash) = 64
    and jsonb_typeof(revision.metadata_snapshot) = 'object'
  on conflict (owner_key, video_id, metadata_hash) do update set
    metadata_snapshot = excluded.metadata_snapshot,
    published_at = excluded.published_at,
    creator_content_type = excluded.creator_content_type,
    duration_seconds = excluded.duration_seconds,
    last_verified_at = now();

  get diagnostics v_count = row_count;
  return v_count;
end;
$fn$;

revoke all on function public.record_channel_video_metadata_revisions(text, jsonb) from public, anon, authenticated;
grant execute on function public.record_channel_video_metadata_revisions(text, jsonb) to service_role;

create table if not exists public.channel_scheduled_video_state (
  owner_key text not null,
  video_id text not null check (video_id ~ '^[A-Za-z0-9_-]{11}$'),
  video_title text not null default '',
  scheduled_publish_at timestamptz not null,
  privacy_status text not null check (privacy_status = 'private'),
  creator_content_type text,
  duration_seconds integer,
  schedule_snapshot jsonb not null default '{}'::jsonb,
  first_observed_at timestamptz not null default now(),
  last_observed_at timestamptz not null default now(),
  previous_scheduled_publish_at timestamptz,
  schedule_changed_at timestamptz,
  primary key (owner_key, video_id)
);

create index if not exists channel_scheduled_video_state_owner_publish_idx
  on public.channel_scheduled_video_state (owner_key, scheduled_publish_at);

create or replace function public.track_scheduled_video_state_change()
returns trigger
language plpgsql
set search_path = pg_catalog, public
as $fn$
begin
  new.first_observed_at := old.first_observed_at;
  new.last_observed_at := now();
  if new.scheduled_publish_at is distinct from old.scheduled_publish_at then
    new.previous_scheduled_publish_at := old.scheduled_publish_at;
    new.schedule_changed_at := now();
  else
    new.previous_scheduled_publish_at := old.previous_scheduled_publish_at;
    new.schedule_changed_at := old.schedule_changed_at;
  end if;
  return new;
end;
$fn$;

drop trigger if exists channel_scheduled_video_state_change on public.channel_scheduled_video_state;
create trigger channel_scheduled_video_state_change
before update on public.channel_scheduled_video_state
for each row execute function public.track_scheduled_video_state_change();

-- Revalidate the complete owner upload catalogue every worker run. Remove
-- statistics for deleted videos, metadata that has not been refreshed for 30d,
-- and scheduled snapshots for videos that are no longer scheduled.
create or replace function public.prune_channel_intelligence_history(
  p_owner_key text,
  p_active_video_ids text[],
  p_scheduled_video_ids text[],
  p_allow_extended_storage boolean default false
)
returns void
language plpgsql
security invoker
set search_path = pg_catalog, public
as $fn$
begin
  if coalesce(trim(p_owner_key), '') = '' then
    raise exception 'owner_key is required';
  end if;
  if p_active_video_ids is null or cardinality(p_active_video_ids) = 0 then
    raise exception 'active_video_ids must contain the verified owner catalogue';
  end if;
  if p_scheduled_video_ids is null then
    raise exception 'scheduled_video_ids must be supplied, even when empty';
  end if;

  -- Until YouTube approves extended analytics storage, statistical
  -- API data is retained for no more than 30 days. Approved analytics
  -- clients may retain statistical data for up to 36 calendar months.
  delete from public.channel_video_daily_metrics
   where owner_key = p_owner_key
     and (
       metric_date < (
         current_date - case
           when coalesce(p_allow_extended_storage, false) then interval '36 months'
           else interval '30 days'
         end
       )::date
       or not (video_id = any(p_active_video_ids))
     );

  delete from public.channel_video_metadata_revisions
   where owner_key = p_owner_key
     and (
       last_verified_at < now() - interval '30 days'
       or not (video_id = any(p_active_video_ids))
     );

  delete from public.channel_scheduled_video_state
   where owner_key = p_owner_key
     and (
       last_observed_at < now() - interval '30 days'
       or not (video_id = any(p_scheduled_video_ids))
     );
end;
$fn$;

revoke all on function public.prune_channel_intelligence_history(text, text[], text[], boolean) from public, anon, authenticated;
grant execute on function public.prune_channel_intelligence_history(text, text[], text[], boolean) to service_role;

alter table public.channel_video_daily_metrics enable row level security;
alter table public.channel_video_metadata_revisions enable row level security;
alter table public.channel_scheduled_video_state enable row level security;

revoke all on public.channel_video_daily_metrics,
  public.channel_video_metadata_revisions,
  public.channel_scheduled_video_state from public, anon, authenticated;
grant select, insert, update, delete on public.channel_video_daily_metrics,
  public.channel_video_metadata_revisions,
  public.channel_scheduled_video_state to service_role;
