-- Server-only durable storage for creator preferences, proposal history,
-- production pipeline, research radar, briefing cache, experiments and migration markers.
-- The service-role key is used only by trusted Python/worker code.
create table if not exists public.creator_memory_records (
    id uuid primary key default gen_random_uuid(),
    owner_key text not null,
    record_type text not null check (
        record_type in (
            'preference',
            'proposal_history',
            'production_pipeline',
            'research_radar',
            'daily_briefing',
            'experiment',
            'migration'
        )
    ),
    record_key text not null,
    payload jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint creator_memory_records_owner_type_key
        unique (owner_key, record_type, record_key)
);

create index if not exists creator_memory_owner_type_updated_idx
    on public.creator_memory_records (owner_key, record_type, updated_at desc);

alter table public.creator_memory_records enable row level security;

-- Deliberately no anon/authenticated policies. This is a server-only table.
revoke all on table public.creator_memory_records from anon, authenticated;
grant select, insert, update, delete on table public.creator_memory_records to service_role;
