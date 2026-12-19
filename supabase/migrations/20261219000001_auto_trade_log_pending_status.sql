-- Let the auto-trade ledger hold the atomic claim row ("pending") inserted by
-- auto_trade_service._claim before an order is placed. The original CHECK
-- constraint (20260925000002_auto_trade.sql) only allowed the four result
-- statuses, so every claim insert failed and every auto-trade was dropped.
-- Drop whatever the status CHECK is named, then recreate it with 'pending'.
do $$
declare c record;
begin
  for c in
    select conname
    from pg_constraint
    where conrelid = 'public.auto_trade_log'::regclass
      and contype = 'c'
      and pg_get_constraintdef(oid) ilike '%status%'
  loop
    execute format('alter table public.auto_trade_log drop constraint %I', c.conname);
  end loop;
end $$;

alter table public.auto_trade_log
  add constraint auto_trade_log_status_check
  check (status in ('pending','placed','skipped','rejected','error'));
