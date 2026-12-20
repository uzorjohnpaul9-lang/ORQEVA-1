export interface User {
  id: string;
  email: string;
  username: string;
  tier: string;
  is_active: boolean;
  is_admin: boolean;
  created_at: string;
}

/** Per-user notification preferences returned by /api/preferences. */
export interface Preferences {
  telegram_signals: boolean;
  telegram_tp_sl: boolean;
  telegram_market_analysis: boolean;
  telegram_risk_alerts: boolean;
  telegram_system_alerts: boolean;
  email_notifications: boolean;
  web_notifications: boolean;
  default_market: string;
  risk_tolerance: string;
  theme: string;
  /** Symbols subscribed to per-pair Telegram signal alerts (opt-in). */
  watchlist: string[];
  directions: string[];
  min_confidence: number;
  /** Holding-horizon filters; empty means all terms. */
  terms: string[];
  telegram_weekly_digest: boolean;
  telegram_chat_id?: string | null;
  telegram_linked?: boolean;
}

export interface Signal {
  id: string;
  symbol: string;
  market: "stock" | "forex" | "crypto" | "commodity";
  direction: "buy" | "sell";
  confidence: number;
  effective_confidence?: number | null;
  age_hours?: number | null;
  entry_price: number | null;
  stop_loss: number | null;
  take_profit: number | null;
  strategy: string | null;
  status: string;
  tier_required: string;
  term?: "very_short" | "short" | "medium" | "long" | "very_long";
  term_label?: string | null;
  timeframe?: string | null;
  resolution_interval?: string | null;
  horizon?: string | null;
  paper_only?: boolean;
  /** meme | hot | major | alt for crypto; else the market name. */
  category?: string | null;
  /** Resolved outcome once the signal closes: tp | sl | expired | breakeven. */
  outcome?: string | null;
  /** False once confidence has decayed below the validity floor or the signal resolved. */
  valid?: boolean;
  valid_until?: string | null;
  invalidation_reason?: "confidence_decay" | "time_expiry" | "cancelled" | null;
  exit_price?: number | null;
  resolved_at?: string | null;
  r_multiple?: number | null;
  /** Provenance of the data behind the signal. */
  data_source?: "live" | "simulated" | null;
  indicators?: Record<string, unknown> | null;
  /** True for a higher-tier signal shown as an upgrade teaser (levels hidden). */
  locked?: boolean;
  created_at: string;
}

export interface StrategyAccuracy {
  strategy: string;
  markets: string[];
  closed_trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  total_pnl: number;
}

export interface MarketAccuracy {
  market: string;
  closed_trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  total_pnl: number;
}

export interface SignalCounts {
  total_signals: number;
  active_signals: number;
  by_market: Record<string, number>;
}

export interface OutcomeBucket {
  market: string;
  resolved: number;
  wins: number;
  win_rate: number;
}

export interface OutcomeStats {
  resolved: number;
  wins: number;
  losses: number;
  win_rate: number;
  avg_r: number;
  by_outcome: Record<string, number>;
  by_market: OutcomeBucket[];
  live: number;
  simulated: number;
  unknown: number;
}

export interface AccuracyStats {
  overall: { closed_trades: number; win_rate: number; total_pnl: number };
  signals: SignalCounts;
  outcomes?: OutcomeStats;
  strategies: StrategyAccuracy[];
  markets: MarketAccuracy[];
}

export interface Trade {
  id: string;
  symbol: string;
  market: string;
  side: "buy" | "sell";
  quantity: number;
  entry_price: number;
  exit_price: number | null;
  pnl: number | null;
  status: "open" | "closed";
  strategy: string | null;
  /** True for virtual/demo (paper) trades; false for live broker trades. */
  is_demo?: boolean | null;
  opened_at: string;
  closed_at: string | null;
}

export interface DemoAccount {
  starting_balance: number;
  realized_pnl: number;
  portfolio_value: number;
  open_positions: number;
  closed_trades: number;
}

export interface Position extends Trade {
  current_price: number | null;
  unrealized_pnl: number | null;
}

export interface Holding {
  symbol: string;
  market: string;
  quantity: number;
  avg_entry_price: number;
  trade_count: number;
  strategy: string | null;
  current_price: number | null;
  market_value: number | null;
  unrealized_pnl: number | null;
}

export interface EquityPoint {
  label: string;
  value: number;
}

export interface AllocationSlice {
  market: string;
  value: number;
}

export interface PortfolioPerformance {
  starting_value: number;
  portfolio_value: number;
  total_pnl: number;
  win_rate: number;
  wins: number;
  losses: number;
  max_drawdown: number;
  equity_curve: EquityPoint[];
  allocation: AllocationSlice[];
}

export interface BrokerAccount {
  connection_id: string;
  exchange: string;
  account_id: string | null;
  currency: string;
  environment: string | null;
  is_paper: boolean;
  balance: number | null;
  equity: number | null;
  unrealized_pl: number | null;
  margin_free: number | null;
  leverage: number | null;
  open_positions: number | null;
  captured_at: string;
  tracked_pnl: number | null;
  is_stale: boolean;
}

export interface BrokerAccountTotals {
  accounts: number;
  currency: string;
  equity: number;
  balance: number;
  unrealized_pl: number;
  tracked_pnl: number;
  open_positions: number;
}

export interface BrokerAccountsOverview {
  accounts: BrokerAccount[];
  totals: BrokerAccountTotals;
  refresh?: { checked: number; captured: number; skipped: number };
}

export interface BrokerAccountPoint {
  captured_at: string;
  balance: number | null;
  equity: number | null;
  unrealized_pl: number | null;
}

export interface BrokerAccountHistory {
  connection_id: string;
  points: BrokerAccountPoint[];
}

export interface Notification {
  id: string;
  type: string;
  title: string;
  message: string;
  is_read: boolean;
  created_at: string;
}

export interface DashboardOverview {
  total_signals: number;
  active_signals: number;
  open_trades: number;
  total_pnl: number;
  win_rate: number;
  portfolio_value: number;
}

export interface MarketQuote {
  symbol: string;
  price: number | null;
  change: number | null;
  change_percent: number | null;
  is_market_open?: boolean | null;
  error?: string;
}

export interface IndexCard extends MarketQuote {
  label: string;
  market: string;
}

export interface Mover extends MarketQuote {
  day_high?: number | null;
  day_low?: number | null;
}

export interface MarketOverview {
  indices: IndexCard[];
  movers: { gainers: Mover[]; losers: Mover[] };
}

export interface DiscoveryCoin {
  symbol: string;
  price: number;
  rsi: number;
  score: number;
  momentum_5d: number;
  direction: string;
}

export interface AutoTradeSettings {
  enabled: boolean;
  route: "paper" | "live";
  markets: string[];
  per_trade_risk_pct: number;
  min_lot_risk_pct: number;
  min_confidence: number;
  terms: string[];
  symbols: string[];
  updated_at?: string | null;
}

export interface Mt5ReadinessConnection {
  connection_id: string;
  exchange: string;
  is_paper: boolean;
  symbol: string;
  side: "buy" | "sell";
  stop_pips: number;
  feasible: boolean;
  reason?: string | null;
  equity?: number;
  currency?: string;
  risk_pct?: number;
  risk_cap?: number;
  entry_price?: number;
  preview_stop?: number;
  lots?: number | null;
  units?: number | null;
  min_units?: number | null;
  stop_loss?: number | null;
  take_profit?: number | null;
  expected_loss?: number | null;
  margin_required?: number | null;
  margin_free?: number | null;
  leverage?: number | null;
}

export interface AutoTradeReadiness {
  symbol: string;
  side: "buy" | "sell";
  stop_pips: number;
  min_lot_risk_pct: number;
  per_trade_risk_pct: number;
  connections: Mt5ReadinessConnection[];
}

export interface RiskLimits {
  max_daily_loss_pct: number;
  max_positions: number;
  max_position_size_pct: number;
  max_daily_trades: number;
  max_total_exposure_pct?: number;
  open_positions?: number;
  trades_today?: number;
  daily_loss_used_pct?: number;
  kill_switch_active?: boolean;
}

export interface AutoTradeLogEntry {
  id: string;
  symbol: string;
  market: string;
  direction: "buy" | "sell";
  confidence: number | null;
  quantity: number | null;
  entry_price: number | null;
  route: "paper" | "live";
  status: "pending" | "placed" | "skipped" | "rejected" | "error";
  reason: string | null;
  trade_id: string | null;
  created_at: string;
}

export interface CalendarEvent {
  name: string;
  title: string;
  impact: "high" | "medium" | "low";
  category: string;
  all_day: boolean;
  date: string | null;
  time_utc: string | null;
  time_et: string | null;
  consensus: string | null;
  prior: string | null;
  actual: string | null;
  url: string | null;
  affected_markets: string[];
  minutes_away?: number;
}

export interface CalendarAttribution {
  source: string;
  url: string;
}

export interface CalendarFeed {
  events: CalendarEvent[];
  attribution: CalendarAttribution;
}

export interface CalendarActiveFeed extends CalendarFeed {
  affected_markets: string[];
}

export interface CalendarEventContext {
  window_minutes: number;
  events: CalendarEvent[];
  affected_markets: string[];
  attribution: CalendarAttribution;
}

export interface SupportTicket {
  id: string;
  subject: string;
  message: string;
  category: string;
  status: string;
  reply?: string | null;
  replied_at?: string | null;
  created_at: string;
  updated_at?: string;
  user_id?: string | null;
  email?: string;
  user_email?: string;
  priority?: string;
  source?: string;
  assigned_to?: string | null;
  replied_by?: string | null;
}

export interface SecurityEvent {
  id: string;
  user_id?: string | null;
  ip?: string | null;
  kind: string;
  severity: string;
  details?: Record<string, unknown>;
  resolved: boolean;
  resolved_by?: string | null;
  resolved_at?: string | null;
  created_at: string;
}

export interface BlockedIp {
  ip: string;
  reason?: string;
  hits?: number;
  blocked_until?: string | null;
  created_at: string;
  created_by?: string;
  cleared_at?: string | null;
}

export interface Invoice {
  id: string;
  tier: string;
  method: string;
  network: string | null;
  wallet_address: string | null;
  amount_usd: number;
  discount_usd: number;
  promo_code: string | null;
  status: string;
  tx_ref: string | null;
  /** Which rail paid this: crypto | manual | bachs. */
  provider: string | null;
  provider_ref: string | null;
  checkout_url: string | null;
  /** Bachs corridor chosen at checkout: USD_CARD | NGN_CARD | NGN_BANK_TRANSFER | MOMO_XX | CRYPTO. */
  payment_method: string | null;
  /** Exact amount hand-payers must send (base + unique cents). */
  unique_amount: number | null;
  memo: string | null;
  paid_at: string | null;
  created_at: string;
  expires_at: string;
  processed_at?: string | null;
  user_email?: string;
}

export interface Subscription {
  tier?: string;
  status: string;
  auto_renew?: boolean;
  cancel_at_period_end?: boolean;
  grace_until?: string | null;
  started_at?: string;
  expires_at?: string;
  days_left?: number;
  lifetime_spend_usd?: number;
}

export interface RevenueDashboard {
  revenue_usd: number;
  refunded_usd: number;
  net_usd: number;
  mrr_usd: number;
  arr_usd: number;
  pending_invoices: number;
  active_subscriptions: number;
  subscriptions_by_tier: Record<string, { count: number; mrr_usd: number }>;
  in_grace: number;
  cancelling_at_period_end: number;
  expiring_7d: number;
  expiring_3d: number;
  expiring_1d: number;
  churned_30d: number;
  revenue_by_month: Array<{ month: string; revenue_usd: number }>;
  revenue_by_provider: Record<string, { count: number; revenue_usd: number }>;
  ltv_usd: number;
  paying_users: number;
  gateway_providers: string[];
}

export interface AdminUserContext {
  profile: {
    id: string;
    email: string;
    username: string;
    tier: string;
    is_admin: boolean;
    is_active: boolean;
    telegram_chat_id: string | null;
    created_at: string;
    last_seen_at: string | null;
    is_online: boolean;
  };
  preferences: Record<string, unknown> | null;
  risk: Record<string, unknown> | null;
  activity: {
    open_positions: number;
    closed_positions: number;
    realized_pnl: number;
    recent_trades: Array<Record<string, unknown>>;
  };
  exchanges: Array<Record<string, unknown>>;
  subscriptions: Array<Record<string, unknown>>;
  support_tickets: Array<Record<string, unknown>>;
  notifications_unread: number;
}
