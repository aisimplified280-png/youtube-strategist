-- Historical, owner-scoped evidence for Channel Intelligence.
-- These tables are written only by the scheduled service-role worker.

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
  source text not null default 'youtube_analytics_api',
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
  unique (owner_key, video_id, metadata_hash)
);

create index if not exists channel_video_metadata_revisions_owner_video_idx
  on public.channel_video_metadata_revisions (owner_key, video_id, observed_at desc);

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
as $$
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
$$;

drop trigger if exists channel_scheduled_video_state_change on public.channel_scheduled_video_state;
create trigger channel_scheduled_video_state_change
before update on public.channel_scheduled_video_state
for each row execute function public.track_scheduled_video_state_change();

alter table public.channel_video_daily_metrics enable row level security;
alter table public.channel_video_metadata_revisions enable row level security;
alter table public.channel_scheduled_video_state enable row level security;

revoke all on public.channel_video_daily_metrics,
  public.channel_video_metadata_revisions,
  public.channel_scheduled_video_state from public, anon, authenticated;
grant select, insert, update, delete on public.channel_video_daily_metrics,
  public.channel_video_metadata_revisions,
  public.channel_scheduled_video_state to service_role;
