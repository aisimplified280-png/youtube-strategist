-- Durable OAuth state for the Gemini YouTube Strategist MCP service.
-- All three tables are service-role-only; no browser/client role may read them.
-- State and one-time authorization code values are hashed before persistence.

create table if not exists public.mcp_oauth_clients (
    client_id text primary key,
    client_info jsonb not null,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists public.mcp_oauth_pending_logins (
    state_hash text primary key,
    payload jsonb not null,
    expires_at bigint not null,
    created_at timestamptz not null default now()
);

create index if not exists mcp_oauth_pending_logins_expiry_idx
    on public.mcp_oauth_pending_logins (expires_at);

create table if not exists public.mcp_oauth_authorization_codes (
    code_hash text primary key,
    client_id text not null,
    payload jsonb not null,
    expires_at bigint not null,
    created_at timestamptz not null default now()
);

create index if not exists mcp_oauth_authorization_codes_expiry_idx
    on public.mcp_oauth_authorization_codes (expires_at);

alter table public.mcp_oauth_clients enable row level security;
alter table public.mcp_oauth_pending_logins enable row level security;
alter table public.mcp_oauth_authorization_codes enable row level security;

revoke all on table public.mcp_oauth_clients from anon, authenticated;
revoke all on table public.mcp_oauth_pending_logins from anon, authenticated;
revoke all on table public.mcp_oauth_authorization_codes from anon, authenticated;

grant select, insert, update, delete on table public.mcp_oauth_clients to service_role;
grant select, insert, update, delete on table public.mcp_oauth_pending_logins to service_role;
grant select, insert, update, delete on table public.mcp_oauth_authorization_codes to service_role;

create table if not exists public.mcp_oauth_refresh_tokens (
    token_hash text primary key,
    client_id text not null,
    payload jsonb not null,
    expires_at bigint not null,
    created_at timestamptz not null default now()
);

create index if not exists mcp_oauth_refresh_tokens_expiry_idx
    on public.mcp_oauth_refresh_tokens (expires_at);

create index if not exists mcp_oauth_refresh_tokens_client_idx
    on public.mcp_oauth_refresh_tokens (client_id);

alter table public.mcp_oauth_refresh_tokens enable row level security;
revoke all on table public.mcp_oauth_refresh_tokens from anon, authenticated;
grant select, insert, update, delete on table public.mcp_oauth_refresh_tokens to service_role;
