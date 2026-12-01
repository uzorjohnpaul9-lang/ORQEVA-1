alter table public.exchange_connections add column if not exists secret_format text not null default 'fernet';
alter table public.exchange_connections add column if not exists kms_key_arn text;
alter table public.exchange_connections add column if not exists kms_region text;
alter table public.exchange_connections add column if not exists secret_fingerprint text;
alter table public.exchange_connections add column if not exists key_masked text;
alter table public.exchange_connections add column if not exists last_rotated_at timestamptz;
update public.exchange_connections set secret_format = 'fernet' where secret_format is null;
create index if not exists exchconn_secret_format_idx on public.exchange_connections (secret_format);
