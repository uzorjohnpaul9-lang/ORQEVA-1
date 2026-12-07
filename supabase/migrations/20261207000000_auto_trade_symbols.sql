-- Per-user auto-trade symbol allowlist. Empty list = every pair in enabled markets.
-- Also backfills the `terms` column the runtime already reads but the original
-- auto_trade migration never created. Applies idempotently; the backend still
-- falls back to legacy rows when a column has not been applied yet.

alter table public.auto_trade_settings
  add column if not exists terms jsonb not null default '[]'::jsonb;

alter table public.auto_trade_settings
  add column if not exists symbols jsonb not null default '[]'::jsonb;
