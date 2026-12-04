-- Read-only guard used before every production migration deployment.
-- It prevents db push from running until the existing schema's 29 migration
-- versions have been reconciled with the versioned files in the repository.
with required_versions(version) as (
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
actual_versions(version) as (
  select version::text from supabase_migrations.schema_migrations
),
checks(check_name, ok) as (
  select
    'all 29 previously deployed migrations are recorded with repository timestamps',
    not exists (
      select 1 from required_versions r
      where not exists (select 1 from actual_versions a where a.version = r.version)
    )
  union all
  select
    'none of the 14 superseded migration timestamps remain',
    not exists (
      select 1 from actual_versions
      where version in (
        '20261110042430','20261111141113','20261111141121','20261111161655',
        '20261111171152','20261114040326','20261114040653','20261114040801',
        '20261114041059','20261125050547','20261125051724','20261130095449',
        '20261130103228','20261201131915'
      )
    )
)
select case
  when bool_and(ok) then 'PASS: production migration baseline is aligned'
  else cast(
    'FAIL: ' || string_agg(check_name, '; ' order by check_name) filter (where not ok)
    as boolean
  )::text
end as baseline_result
from checks;
