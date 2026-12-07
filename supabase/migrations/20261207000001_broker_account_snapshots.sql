-- Scheduled broker account snapshots for the portfolio dashboard.
-- Backend writes via the service key (bypasses RLS); users read only their rows.

create table if not exists public.broker_account_snapshots (
  id             text primary key,
  user_id        text not null references public.users (id) on delete cascade,
  connection_id  text references public.exchange_connections (id) on delete cascade,
  exchange       text not null,
  account_id     text,
  currency       text not null default 'USD',
  environment    text,
  is_paper       boolean not null default false,
  balance        numeric(18,2),
  equity         numeric(18,2),
  unrealized_pl  numeric(18,2),
  margin_free    numeric(18,2),
  leverage       integer,
  open_positions integer,
  captured_at    timestamptz not null default timezone('utc', now())
);

alter table public.broker_account_snapshots enable row level security;

create index if not exists broker_snap_user_captured_idx
  on public.broker_account_snapshots (user_id, captured_at desc);
create index if not exists broker_snap_connection_captured_idx
  on public.broker_account_snapshots (connection_id, captured_at desc);
