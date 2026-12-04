-- Read-only guard for the one-time migration-history reconciliation.
-- This checks the exact legacy history set plus the live schema effects that
-- were previously deployed without matching migration-history entries.
with legacy_versions(version) as (
  values
    ('20261110042430'), ('20261110042616'), ('20261110112920'), ('20261110112953'),
    ('20261111141113'), ('20261111141121'), ('20261111161655'), ('20261111171152'),
    ('20261114040326'), ('20261114040653'), ('20261114040801'), ('20261114041059'),
    ('20261118145058'), ('20261118145123'), ('20261118145725'), ('20261118150259'),
    ('20261118155018'), ('20261118160127'), ('20261118161001'), ('20261125050547'),
    ('20261125051724'), ('20261130095449'), ('20261130103228'), ('20261201131915')
),
baseline_versions(version) as (
  values
    ('20261110000000'), ('20261110042616'), ('20261110112920'), ('20261110112953'),
    ('20261111040000'), ('20261111090000'), ('20261111130000'), ('20261111170000'),
    ('20261111190000'), ('20261112100000'), ('20261114040200'), ('20261114041000'),
    ('20261114041100'), ('20261114041200'), ('20261118145058'), ('20261118145123'),
    ('20261118145725'), ('20261118150259'), ('20261118155018'), ('20261118160127'),
    ('20261118161001'), ('20261125110000'), ('20261125123000'), ('20261125190000'),
    ('20261130101700'), ('20261201180000'), ('20261201213000'), ('20261201230000'),
    ('20261203090000')
),
allowed_versions(version) as (
  select version from legacy_versions
  union
  select version from baseline_versions
),
actual_versions(version) as (
  select version::text from supabase_migrations.schema_migrations
),
checks(check_name, ok) as (
  select
    'migration history contains only the inspected legacy/current versions',
    not exists (
      select 1 from actual_versions a
      where not exists (select 1 from allowed_versions e where e.version = a.version)
    )
  union all
  select
    'the ten already correctly-versioned migrations remain recorded',
    (select count(*) = 10 from actual_versions a
      where a.version in (
        '20261110042616','20261110112920','20261110112953',
        '20261118145058','20261118145123','20261118145725',
        '20261118150259','20261118155018','20261118160127','20261118161001'
      ))
  union all
  select
    'legacy/current timestamp pairs are not both recorded',
    not exists (
      select 1
      from (values
        ('20261110042430','20261110000000'),
        ('20261111141113','20261111090000'),
        ('20261111141121','20261111130000'),
        ('20261111161655','20261111190000'),
        ('20261111171152','20261111170000'),
        ('20261114040326','20261114040200'),
        ('20261114040653','20261114041000'),
        ('20261114040801','20261114041100'),
        ('20261114041059','20261114041200'),
        ('20261125050547','20261125110000'),
        ('20261125051724','20261125123000'),
        ('20261130095449','20261125190000'),
        ('20261130103228','20261130101700'),
        ('20261201131915','20261201180000')
      ) as pairs(old_version, new_version)
      where exists (select 1 from actual_versions a where a.version = pairs.old_version)
        and exists (select 1 from actual_versions a where a.version = pairs.new_version)
    )
  union all
  select
    'video metadata snapshot schema and function are already present',
    to_regclass('public.video_metadata_snapshots') is not null
    and (select count(*) = 11 from information_schema.columns
         where table_schema='public' and table_name='video_metadata_snapshots'
           and column_name = any(array[
             'owner_key','video_id','metadata_snapshot','metadata_hash','first_observed_at',
             'last_change_detected_at','last_checked_at','last_change_source','change_count',
             'created_at','updated_at'
           ]))
    and to_regprocedure('public.record_video_metadata_snapshot(text,text,text,text,jsonb,text)') is not null
  union all
  select
    'autonomous metadata engine schema is already present',
    (select count(*) = 5 from information_schema.columns
      where table_schema='public' and table_name='owner_strategy_settings'
        and column_name = any(array[
          'automation_mode','emergency_pause','min_confidence_auto_publish',
          'max_weekly_publishes','max_monthly_publishes'
        ]))
    and (select count(*) = 2 from information_schema.columns
      where table_schema='public' and table_name='channel_strategy_runs'
        and column_name = any(array['cadence','dedup_key']))
    and (select count(*) = 4 from information_schema.columns
      where table_schema='public' and table_name='channel_strategy_actions'
        and column_name = any(array['cadence','confidence','diagnosis','rollback_of']))
    and to_regclass('public.strategy_action_evaluations') is not null
  union all
  select
    'channel intelligence history tables and functions are already present',
    (select count(*) = 3 from information_schema.tables
      where table_schema='public'
        and table_name = any(array[
          'channel_video_daily_metrics','channel_video_metadata_revisions',
          'channel_scheduled_video_state'
        ]))
    and to_regprocedure('public.record_channel_video_metadata_revisions(text,jsonb)') is not null
    and to_regprocedure('public.prune_channel_intelligence_history(text,text[],text[],boolean)') is not null
    and to_regprocedure('public.track_scheduled_video_state_change()') is not null
    and exists (
      select 1 from pg_trigger
      where tgrelid='public.channel_scheduled_video_state'::regclass
        and tgname='channel_scheduled_video_state_change'
        and not tgisinternal
    )
  union all
  select
    'comment moderation status constraint and active-reply index are already present',
    exists (
      select 1 from pg_constraint
      where conrelid='public.comment_reply_drafts'::regclass
        and conname='comment_reply_drafts_status_check'
        and pg_get_constraintdef(oid) like '%held_for_review%'
        and pg_get_constraintdef(oid) like '%likely_spam%'
    )
    and exists (
      select 1 from pg_indexes
      where schemaname='public' and tablename='comment_reply_drafts'
        and indexname='comment_reply_drafts_one_active_per_parent_idx'
        and indexdef like '%held_for_review%'
        and indexdef like '%likely_spam%'
    )
  union all
  select
    'Gemini/Groq usage ledger exists in its expected pre-OpenRouter state',
    to_regclass('public.ai_usage_daily') is not null
    and exists (
      select 1 from pg_constraint
      where conrelid='public.ai_usage_daily'::regclass
        and conname='ai_usage_daily_provider_check'
        and pg_get_constraintdef(oid) like '%gemini%'
        and pg_get_constraintdef(oid) like '%groq%'
        and pg_get_constraintdef(oid) not like '%openrouter%'
    )
    and to_regprocedure('public.reserve_ai_usage(text,text,date,bigint,integer,bigint)') is not null
    and to_regprocedure('public.settle_ai_usage(text,text,date,bigint,bigint)') is not null
    and (select relrowsecurity from pg_class where oid='public.ai_usage_daily'::regclass)
    and not has_table_privilege('anon','public.ai_usage_daily','select')
    and not has_table_privilege('authenticated','public.ai_usage_daily','select')
  union all
  select
    'the two genuinely pending migrations have not already been applied',
    to_regclass('public.ai_model_benchmark_results') is null
    and not exists (
      select 1 from actual_versions
      where version in ('20261204120000','20261204150000')
    )
)
select case
  when bool_and(ok) then 'PASS: migration-history bootstrap preflight'
  else cast(
    'FAIL: ' || string_agg(check_name, '; ' order by check_name) filter (where not ok)
    as boolean
  )::text
end as preflight_result
from checks;
