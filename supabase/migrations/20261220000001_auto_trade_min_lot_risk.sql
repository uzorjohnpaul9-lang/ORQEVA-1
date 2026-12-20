-- Small-account MT5 min-lot mode: the maximum share of live equity that may
-- sit at risk when the broker's minimum lot is larger than normal risk sizing.
ALTER TABLE public.auto_trade_settings
  ADD COLUMN IF NOT EXISTS min_lot_risk_pct numeric NOT NULL DEFAULT 50;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'auto_trade_settings_min_lot_risk_pct_check'
  ) THEN
    ALTER TABLE public.auto_trade_settings
      ADD CONSTRAINT auto_trade_settings_min_lot_risk_pct_check
      CHECK (min_lot_risk_pct > 0 AND min_lot_risk_pct <= 50);
  END IF;
END $$;
