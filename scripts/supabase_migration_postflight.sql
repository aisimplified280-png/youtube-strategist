-- Read-only verification after applying the two new baseline migrations.
with required_versions(version) as (
  values
    ('20261110000000'), ('20261110042616'), ('20261110112920'), ('20261110112953'),
    ('20261111040000'), ('20261111090000'), ('20261111130000'), ('20261111170000'),
    ('20261111190000'), ('20261112100000'), ('20261114040200'), ('20261114041000'),
    ('20261114041100'), ('20261114041200'), ('20261118145058'), ('20261118145123'),
    ('20261118145725'), ('20261118150259'), ('20261118155018'), ('20261118160127'),
    ('20261118161001'), ('20261125110000'), ('20261125123000'), ('20261125190000'),
    ('20261130101700'), ('20261201180000'), ('20261201213000'), ('20261201230000'),
    ('20261203090000'), ('20261204120000'), ('20261204150000')
),
actual_versions(version) as (
  select version::text from supabase_migrations.schema_migrations
),
checks(check_name, ok) as (
  select
    'all 31 expected migration versions are recorded',
    not exists (
      select 1 from required_versions r
      where not exists (select 1 from actual_versions a where a.version = r.version)
    )
  union all
  select
    'OpenRouter is enabled in the usage constraint',
    exists (
      select 1 from pg_constraint
      where conrelid='public.ai_usage_daily'::regclass
        and conname='ai_usage_daily_provider_check'
        and pg_get_constraintdef(oid) like '%openrouter%'
    )
  union all
  select
    'reserve and settle functions accept OpenRouter',
    position('openrouter' in pg_get_functiondef(
      'public.reserve_ai_usage(text,text,date,bigint,integer,bigint)'::regprocedure
    )) > 0
    and position('openrouter' in pg_get_functiondef(
      'public.settle_ai_usage(text,text,date,bigint,bigint)'::regprocedure
    )) > 0
  union all
  select
    'benchmark history table exists with RLS and service-role-only access',
    to_regclass('public.ai_model_benchmark_results') is not null
    and (select relrowsecurity from pg_class
         where oid='public.ai_model_benchmark_results'::regclass)
    and not has_table_privilege('anon','public.ai_model_benchmark_results','select')
    and not has_table_privilege('authenticated','public.ai_model_benchmark_results','select')
    and has_table_privilege('service_role','public.ai_model_benchmark_results','select')
    and has_table_privilege('service_role','public.ai_model_benchmark_results','insert')
)
select case
  when bool_and(ok) then 'PASS: Supabase migrations deployed and verified'
  else cast(
    'FAIL: ' || string_agg(check_name, '; ' order by check_name) filter (where not ok)
    as boolean
  )::text
end as deployment_result
from checks;
