-- Durable, owner-scoped idempotency for immutable YouTube Reporting API files.
-- A short lease prevents concurrent workers from downloading the same report.
-- Only the service-role worker can claim, complete, or release a download.

create table if not exists public.channel_reporting_download_ledger (
  owner_key text not null,
  report_id text not null,
  job_id text not null default '',
  report_type_id text not null,
  status text not null check (status in ('downloading', 'downloaded')),
  lease_expires_at timestamptz,
  downloaded_at timestamptz,
  row_count integer,
  updated_at timestamptz not null default now(),
  primary key (owner_key, report_id)
);

create index if not exists channel_reporting_download_ledger_expiry_idx
  on public.channel_reporting_download_ledger (downloaded_at);

create or replace function public.claim_channel_reporting_download(
  p_owner_key text,
  p_job_id text,
  p_report_id text,
  p_report_type_id text,
  p_lease_seconds integer default 600
)
returns boolean
language plpgsql
security invoker
set search_path = pg_catalog, public
as $fn$
declare
  v_claimed integer := 0;
begin
  if coalesce(trim(p_owner_key), '') = '' or coalesce(trim(p_report_id), '') = ''
     or coalesce(trim(p_report_type_id), '') = '' then
    raise exception 'owner_key, report_id and report_type_id are required';
  end if;

  delete from public.channel_reporting_download_ledger
   where owner_key = p_owner_key
     and downloaded_at < now() - interval '90 days';

  insert into public.channel_reporting_download_ledger (
    owner_key, report_id, job_id, report_type_id, status,
    lease_expires_at, downloaded_at, row_count, updated_at
  ) values (
    p_owner_key, p_report_id, coalesce(p_job_id, ''), p_report_type_id, 'downloading',
    now() + make_interval(secs => greatest(60, least(coalesce(p_lease_seconds, 600), 1800))),
    null, null, now()
  )
  on conflict (owner_key, report_id) do update set
    job_id = excluded.job_id,
    report_type_id = excluded.report_type_id,
    status = 'downloading',
    lease_expires_at = excluded.lease_expires_at,
    downloaded_at = null,
    row_count = null,
    updated_at = now()
  where public.channel_reporting_download_ledger.status <> 'downloaded'
    and (
      public.channel_reporting_download_ledger.status <> 'downloading'
      or public.channel_reporting_download_ledger.lease_expires_at < now()
    );

  get diagnostics v_claimed = row_count;
  return v_claimed = 1;
end;
$fn$;

create or replace function public.complete_channel_reporting_download(
  p_owner_key text,
  p_report_id text,
  p_row_count integer
)
returns boolean
language plpgsql
security invoker
set search_path = pg_catalog, public
as $fn$
declare
  v_updated integer := 0;
begin
  update public.channel_reporting_download_ledger
     set status = 'downloaded',
         lease_expires_at = null,
         downloaded_at = now(),
         row_count = greatest(0, coalesce(p_row_count, 0)),
         updated_at = now()
   where owner_key = p_owner_key
     and report_id = p_report_id
     and status = 'downloading';
  get diagnostics v_updated = row_count;
  return v_updated = 1;
end;
$fn$;

create or replace function public.release_channel_reporting_download(
  p_owner_key text,
  p_report_id text
)
returns boolean
language plpgsql
security invoker
set search_path = pg_catalog, public
as $fn$
declare
  v_deleted integer := 0;
begin
  delete from public.channel_reporting_download_ledger
   where owner_key = p_owner_key
     and report_id = p_report_id
     and status = 'downloading';
  get diagnostics v_deleted = row_count;
  return v_deleted = 1;
end;
$fn$;

revoke all on function public.claim_channel_reporting_download(text, text, text, text, integer) from public, anon, authenticated;
revoke all on function public.complete_channel_reporting_download(text, text, integer) from public, anon, authenticated;
revoke all on function public.release_channel_reporting_download(text, text) from public, anon, authenticated;
grant execute on function public.claim_channel_reporting_download(text, text, text, text, integer) to service_role;
grant execute on function public.complete_channel_reporting_download(text, text, integer) to service_role;
grant execute on function public.release_channel_reporting_download(text, text) to service_role;

alter table public.channel_reporting_download_ledger enable row level security;
revoke all on public.channel_reporting_download_ledger from public, anon, authenticated;
grant select, insert, update, delete on public.channel_reporting_download_ledger to service_role;
