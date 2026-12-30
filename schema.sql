-- Naukri Auto-Updater — Supabase (PostgreSQL) Schema
-- Run this script inside the Supabase SQL Editor.

create extension if not exists "pgcrypto";

create table if not exists public.users_schedule (
    id uuid primary key default gen_random_uuid(),
    email text not null unique,
    encrypted_password text not null,
    update_time_ist text not null default '09:00 AM',
    field_type text not null default 'Profile Name'
        check (field_type in ('Profile Name', 'Resume Headline')),
    value_a text not null,
    value_b text not null,
    last_value text,
    is_active boolean not null default true,
    last_run_at timestamptz,
    last_status text default 'Pending'
        check (last_status in ('Pending', 'Success', 'Failed', 'Needs OTP')),
    last_error text,
    created_at timestamptz not null default timezone('utc', now()),
    updated_at timestamptz not null default timezone('utc', now())
);

-- Index for fast cron-window queries by the automation worker
create index if not exists idx_users_schedule_active_time
    on public.users_schedule (is_active, update_time_ist);

-- Automatically maintain updated_at timestamp on every row update
create or replace function public.set_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = timezone('utc', now());
    return new;
end;
$$;

drop trigger if exists trg_users_schedule_updated_at on public.users_schedule;
create trigger trg_users_schedule_updated_at
    before update on public.users_schedule
    for each row
    execute function public.set_updated_at();

-- Security: Enable Row Level Security (RLS) with no public policies.
-- Both app.py (Streamlit server) and updater.py (GitHub Actions) authenticate
-- using the Supabase service_role key, which bypasses RLS safely on the backend.
alter table public.users_schedule enable row level security;

-- Grant table privileges to service_role (required on newer Supabase projects)
grant usage on schema public to service_role;
grant select, insert, update, delete on table public.users_schedule to service_role;
