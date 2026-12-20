"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Card, CardHeader, CardTitle, StatCard } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { INSTRUMENTS } from "@/lib/instruments";
import type {
  AutoTradeLogEntry,
  AutoTradeReadiness,
  AutoTradeSettings,
  BrokerAccountsOverview,
  RiskLimits,
} from "@/lib/types";

const MARKET_CHIPS = [
  { market: "forex", label: "Forex", tier: "Free" },
  { market: "stock", label: "Stock", tier: "Premium" },
  { market: "crypto", label: "Crypto", tier: "VIP" },
  { market: "commodity", label: "Commodity", tier: "Premium" },
];

const TERM_CHIPS = [
  { term: "very_short", label: "5-15m", note: "VIP · paper only" },
  { term: "short", label: "15-60m", note: "VIP · paper only" },
  { term: "medium", label: "1-6h", note: "Premium+" },
  { term: "long", label: "6-24h", note: "Premium+" },
  { term: "very_long", label: "1-5d", note: "All plans" },
];

const STATUS_VARIANT: Record<string, "green" | "red" | "blue" | "yellow" | "gray"> = {
  placed: "green",
  pending: "yellow",
  skipped: "gray",
  rejected: "yellow",
  error: "red",
};

interface BridgeStatus {
  checked: boolean;
  reachable?: boolean;
  mt5_available?: boolean;
  last_checked?: string | null;
  last_error?: string | null;
  down_connections?: number;
}

interface HealthPayload {
  broker_bridge?: BridgeStatus;
}

interface ExchangeConn {
  id: string;
  exchange: string;
  is_paper: boolean;
  is_active: boolean;
}

interface AdapterMeta {
  name: string;
  display_name: string;
  markets: string[];
  needs_server?: boolean;
  key_label?: string;
  key_hint?: string | null;
  secret_label?: string;
  server_label?: string;
  server_hint?: string | null;
}

function pairKey(symbol: string) {
  return symbol.toUpperCase().replace(/[/\s-]/g, "");
}

function timeAgo(iso: string) {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const seconds = Math.max(1, Math.floor((Date.now() - then) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function money(value: number | null | undefined, currency = "USD") {
  if (value === null || value === undefined) return "-";
  if (!currency || currency === "MIXED") {
    return `${value.toLocaleString(undefined, {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })}${currency === "MIXED" ? " (mixed currencies)" : ""}`;
  }
  try {
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency,
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(value);
  } catch {
    return `${value.toLocaleString(undefined, {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })} ${currency}`;
  }
}

export default function AutoTradePage() {
  const { token, user } = useAuth();
  const canGoLive = ["premium", "vip"].includes((user?.tier || "free").toLowerCase());
  const [settings, setSettings] = useState<AutoTradeSettings | null>(null);
  const [bridge, setBridge] = useState<BridgeStatus | null>(null);
  const [log, setLog] = useState<AutoTradeLogEntry[]>([]);
  const [accounts, setAccounts] = useState<BrokerAccountsOverview | null>(null);
  const [connections, setConnections] = useState<ExchangeConn[]>([]);
  const [adapters, setAdapters] = useState<AdapterMeta[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [savingLimits, setSavingLimits] = useState(false);
  const [refreshingAccount, setRefreshingAccount] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pairQuery, setPairQuery] = useState("");
  const [mt5Broker, setMt5Broker] = useState("");
  const [mt5Account, setMt5Account] = useState("");
  const [mt5Server, setMt5Server] = useState("");
  const [mt5Password, setMt5Password] = useState("");
  const [mt5Paper, setMt5Paper] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [connectError, setConnectError] = useState<string | null>(null);
  const [connectNotice, setConnectNotice] = useState<string | null>(null);
  const [riskInput, setRiskInput] = useState("");
  const [minLotInput, setMinLotInput] = useState("");
  const [confInput, setConfInput] = useState("");
  const [readiness, setReadiness] = useState<AutoTradeReadiness | null>(null);
  const [limits, setLimits] = useState<RiskLimits | null>(null);

  const refresh = useCallback(async () => {
    if (!token) return;
    try {
      const [s, l, h, acc, conns, meta, ready, lim] = await Promise.all([
        api<AutoTradeSettings>("/api/auto-trade/settings", { token }),
        api<{ entries: AutoTradeLogEntry[] }>("/api/auto-trade/log?limit=50", { token }),
        api<HealthPayload>("/api/health", { timeoutMs: 8000 }).catch(() => null),
        api<BrokerAccountsOverview>("/api/portfolio/accounts", { token }).catch(() => null),
        api<ExchangeConn[]>("/api/exchanges", { token }).catch(() => []),
        api<AdapterMeta[]>("/api/exchanges/meta", { token }).catch(() => []),
        api<AutoTradeReadiness>("/api/auto-trade/readiness", { token }).catch(() => null),
        api<RiskLimits>("/api/risk/limits?is_demo=false", { token }).catch(() => null),
      ]);
      const connList = conns ?? [];
      const metaList = meta ?? [];
      const available = metaList.filter(
        (a) => a.needs_server && !connList.some((c) => c.exchange === a.name)
      );
      setSettings(s);
      setLog(l.entries || []);
      setBridge(h?.broker_bridge ?? null);
      setAccounts(acc);
      setConnections(connList);
      setAdapters(metaList);
      setReadiness(ready);
      setLimits(lim);
      setMt5Broker((current) =>
        available.some((a) => a.name === current) ? current : available[0]?.name ?? ""
      );
      setError(null);
    } catch {
      setError("Could not load auto-trade settings");
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    if (!token) return;
    refresh();
  }, [token, refresh]);

  // Mirror saved numeric settings into local drafts so the inputs stay editable.
  // Saving happens on blur, not on every keystroke.
  useEffect(() => {
    if (!settings) return;
    setRiskInput(String(settings.per_trade_risk_pct));
    setMinLotInput(String(settings.min_lot_risk_pct ?? 50));
    setConfInput(String(settings.min_confidence));
  }, [settings]);

  async function save(next: AutoTradeSettings) {
    if (!token) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      setSettings(await api<AutoTradeSettings>("/api/auto-trade/settings", {
        method: "PUT",
        token,
        body: JSON.stringify(next),
      }));
      setNotice(next.enabled ? "Auto-Trade enabled - the AI will act on the next market scan" : "Auto-Trade disabled");
      void refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save settings");
    } finally {
      setSaving(false);
    }
  }

  async function applySmallAccountLimits() {
    if (!token) return;
    setSavingLimits(true);
    setError(null);
    setNotice(null);
    try {
      await api<RiskLimits>("/api/risk/limits", {
        method: "PUT",
        token,
        body: JSON.stringify({
          max_daily_loss_pct: 50,
          max_positions: 1,
          max_daily_trades: 1,
        }),
      });
      setNotice("Small-account risk limits applied: one open position, one trade per day, 50% daily loss cap");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update risk limits");
    } finally {
      setSavingLimits(false);
    }
  }

  function toggleMarket(market: string) {
    if (!settings) return;
    const has = settings.markets.includes(market);
    // Keep at least one market enabled; the backend treats an empty list as "all".
    if (has && settings.markets.length <= 1) return;
    const markets = has ? settings.markets.filter((m) => m !== market) : [...settings.markets, market];
    save({ ...settings, markets });
  }

  function toggleTerm(term: string) {
    if (!settings) return;
    const allTerms = TERM_CHIPS.map((c) => c.term);
    // Empty terms already means "every horizon", so toggle over the full set then
    // collapse back to [] once everything is selected again.
    const current = settings.terms?.length ? settings.terms : allTerms;
    const next = current.includes(term)
      ? current.filter((t) => t !== term)
      : [...current, term];
    save({ ...settings, terms: next.length === allTerms.length ? [] : next });
  }

  function togglePair(symbol: string) {
    if (!settings) return;
    const current = settings.symbols ?? [];
    const key = pairKey(symbol);
    const has = current.some((s) => pairKey(s) === key);
    const symbols = has
      ? current.filter((s) => pairKey(s) !== key)
      : [...current, symbol];
    save({ ...settings, symbols });
  }

  async function connectMt5(e: React.FormEvent) {
    e.preventDefault();
    if (!token) return;
    setConnecting(true);
    setConnectError(null);
    setConnectNotice(null);
    try {
      const credential = `${mt5Account.trim()}|${mt5Server.trim()}`;
      const res = await api<{ validation?: { ok: boolean; detail?: string } }>(
        "/api/exchanges/connect",
        {
          method: "POST",
          token,
          body: JSON.stringify({
            exchange: mt5Broker,
            api_key: credential,
            api_secret: mt5Password,
            is_paper: mt5Paper,
          }),
        }
      );
      if (res.validation && !res.validation.ok) {
        setConnectError(res.validation.detail || "MT5 validation failed");
      } else {
        setConnectNotice("MT5 connected - live auto-trade can use this account.");
      }
      setMt5Password("");
      await refresh();
      if (!res.validation || res.validation.ok) {
        api<BrokerAccountsOverview>("/api/portfolio/accounts/refresh", {
          method: "POST",
          token,
        }).then(setAccounts).catch(() => {});
      }
    } catch (err) {
      setConnectError(err instanceof Error ? err.message : "Could not connect MT5");
    } finally {
      setConnecting(false);
    }
  }

  async function refreshAccount() {
    if (!token) return;
    setRefreshingAccount(true);
    setError(null);
    try {
      setAccounts(await api<BrokerAccountsOverview>("/api/portfolio/accounts/refresh", {
        method: "POST",
        token,
      }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not refresh broker account");
    } finally {
      setRefreshingAccount(false);
    }
  }

  const mt5Adapters = adapters.filter((a) => a.needs_server);
  const mt5Names = mt5Adapters.map((a) => a.name);
  const mt5Connections = connections.filter((c) => mt5Names.includes(c.exchange));
  const activeMt5 = mt5Connections.find((c) => c.is_active) ?? null;
  const availableMt5 = mt5Adapters.filter(
    (a) => !mt5Connections.some((c) => c.exchange === a.name)
  );
  const selectedMt5 = mt5Adapters.find((a) => a.name === mt5Broker);
  const mt5Accounts = (accounts?.accounts ?? []).filter((a) => mt5Names.includes(a.exchange));
  const displayAccount =
    mt5Accounts.find((a) => a.connection_id === activeMt5?.id)
    ?? mt5Accounts.find((a) => !a.is_paper)
    ?? mt5Accounts[0]
    ?? null;
  const availablePairs = useMemo(
    () => INSTRUMENTS.filter((i) => settings?.markets.includes(i.market)),
    [settings]
  );
  const filteredPairs = useMemo(() => {
    const query = pairQuery.trim().toLowerCase();
    if (!query) return availablePairs;
    return availablePairs.filter(
      (i) =>
        i.symbol.toLowerCase().includes(query) ||
        (i.name ?? "").toLowerCase().includes(query)
    );
  }, [availablePairs, pairQuery]);
  const selectedPairs = settings?.symbols ?? [];

  const placed = log.filter((e) => e.status === "placed").length;
  const trimmed = settings
    ? settings.markets.map((m) => MARKET_CHIPS.find((c) => c.market === m)?.label ?? m)
    : [];
  const latestByMarket = useMemo(() => {
    const byMarket = new Map<string, AutoTradeLogEntry>();
    for (const entry of log) {
      if (!byMarket.has(entry.market)) byMarket.set(entry.market, entry);
    }
    const preferred = ["forex", "commodity", "crypto", "stock"];
    const keys = [
      ...preferred.filter((m) => byMarket.has(m)),
      ...Array.from(byMarket.keys()).filter((m) => !preferred.includes(m)),
    ];
    return keys.map((market) => byMarket.get(market)!);
  }, [log]);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">AI Auto-Trade</h1>
        <p className="text-sm text-text-secondary mt-1">
          Let the engine run your trades - every signal it publishes can be opened for you automatically.
        </p>
      </div>

      {error && <p className="text-sm text-red">{error}</p>}
      {notice && <p className="text-sm text-green">{notice}</p>}

      {settings?.route === "live" && bridge?.checked && bridge.reachable === false && (
        <Card className="border-yellow/40 bg-yellow-dim">
          <div className="flex items-start gap-3">
            <span className="mt-1 h-2 w-2 shrink-0 rounded-full bg-yellow" />
            <div>
              <p className="text-sm font-medium text-text-primary">Live broker bridge offline</p>
              <p className="text-xs text-text-secondary mt-1">
                Live auto-trade is paused and live orders are being skipped.
                {bridge.last_error ? ` Reason: ${bridge.last_error}.` : ""} Check the MT5
                bridge and tunnel on the VPS.
              </p>
            </div>
          </div>
        </Card>
      )}

      {settings?.route === "live" && (
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between gap-3">
              <CardTitle>Live MT5 account</CardTitle>
              <Badge variant={activeMt5 ? (activeMt5.is_paper ? "yellow" : "green") : "gray"}>
                {activeMt5 ? (activeMt5.is_paper ? "DEMO" : "LIVE") : "NOT CONNECTED"}
              </Badge>
            </div>
          </CardHeader>
          {activeMt5 ? (
            <div className="space-y-4">
              {displayAccount ? (
                <>
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 text-sm">
                    <div>
                      <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Equity</p>
                      <p className="font-mono text-lg">{money(displayAccount.equity, displayAccount.currency)}</p>
                    </div>
                    <div>
                      <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Balance</p>
                      <p className="font-mono text-lg">{money(displayAccount.balance, displayAccount.currency)}</p>
                    </div>
                    <div>
                      <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Unrealized P&amp;L</p>
                      <p className={`font-mono text-lg ${(displayAccount.unrealized_pl ?? 0) >= 0 ? "text-green" : "text-red"}`}>
                        {money(displayAccount.unrealized_pl, displayAccount.currency)}
                      </p>
                    </div>
                    <div>
                      <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Open positions</p>
                      <p className="font-mono text-lg">{displayAccount.open_positions ?? "-"}</p>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-text-muted">
                    <span>
                      {displayAccount.exchange.toUpperCase()} {displayAccount.account_id} ·{" "}
                      {displayAccount.captured_at
                        ? new Date(displayAccount.captured_at).toLocaleString()
                        : "no snapshot yet"}
                    </span>
                    <Button variant="secondary" size="sm" onClick={refreshAccount} disabled={refreshingAccount}>
                      {refreshingAccount ? "Refreshing..." : "Refresh balance"}
                    </Button>
                  </div>
                  {displayAccount.is_stale && (
                    <p className="text-xs text-yellow">
                      This snapshot is stale. The MT5 bridge may be offline; live sizing will fail until it recovers.
                    </p>
                  )}
                </>
              ) : (
                <div className="flex items-center justify-between gap-3">
                  <p className="text-sm text-text-muted">
                    Connected. Waiting for the first account snapshot.
                  </p>
                  <Button variant="secondary" size="sm" onClick={refreshAccount} disabled={refreshingAccount}>
                    {refreshingAccount ? "Refreshing..." : "Refresh now"}
                  </Button>
                </div>
              )}
              {activeMt5.is_paper && (
                <p className="text-xs text-yellow">
                  This is a demo account. It is only used when Route is Paper, and its orders stay on the demo ledger.
                  Live route requires a real account - disconnect and reconnect with Paper mode off.
                </p>
              )}
            </div>
          ) : (
            <form onSubmit={connectMt5} className="space-y-3 max-w-md">
              {availableMt5.length > 0 ? (
                <>
                  <Select
                    label="Broker"
                    value={mt5Broker}
                    onChange={(e) => setMt5Broker(e.target.value)}
                    options={availableMt5.map((a) => ({
                      value: a.name,
                      label: a.display_name,
                    }))}
                    required
                  />
                  <Input
                    label={selectedMt5?.key_label ?? "MT5 account"}
                    value={mt5Account}
                    onChange={(e) => setMt5Account(e.target.value)}
                    required
                  />
                  {selectedMt5?.key_hint && (
                    <p className="text-xs text-text-muted -mt-2">{selectedMt5.key_hint}</p>
                  )}
                  <Input
                    label={selectedMt5?.server_label ?? "MT5 server"}
                    value={mt5Server}
                    onChange={(e) => setMt5Server(e.target.value)}
                    required
                  />
                  {selectedMt5?.server_hint && (
                    <p className="text-xs text-text-muted -mt-2">{selectedMt5.server_hint}</p>
                  )}
                  <Input
                    label={selectedMt5?.secret_label ?? "MT5 password"}
                    type="password"
                    value={mt5Password}
                    onChange={(e) => setMt5Password(e.target.value)}
                    required
                  />
                  <label className="flex items-center gap-2 text-sm text-text-secondary">
                    <input type="checkbox" checked={mt5Paper} onChange={(e) => setMt5Paper(e.target.checked)} />
                    Demo MT5 account
                  </label>
                  <Button type="submit" disabled={connecting} className="w-full">
                    {connecting ? "Connecting..." : "Connect MT5"}
                  </Button>
                </>
              ) : (
                <p className="text-sm text-text-muted">
                  Every MT5 broker is already connected. Manage them on the{" "}
                  <Link href="/exchanges" className="text-green underline">Exchanges</Link> page.
                </p>
              )}
              {connectError && <p className="text-sm text-red">{connectError}</p>}
              {connectNotice && <p className="text-sm text-green">{connectNotice}</p>}
              <p className="text-xs text-text-muted">
                Credentials are encrypted in the credential vault before they are stored.{" "}
                <Link href="/exchanges" className="text-green underline">Manage connections</Link>.
              </p>
            </form>
          )}
        </Card>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <StatCard label="Status" value={settings?.enabled ? "Active" : "Off"} />
        <StatCard label="Auto Orders" value={placed.toString()} />
        <StatCard label="Markets" value={trimmed.length ? trimmed.join(" · ") : "None"} />
      </div>

      {settings && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Card>
            <CardHeader>
              <div className="flex items-center justify-between gap-2">
                <CardTitle>Small-account readiness</CardTitle>
                {readiness && (
                  <Badge
                    variant={readiness.connections.some(
                      (c) => !c.is_paper && c.feasible
                    ) ? "green" : "yellow"}
                  >
                    {readiness.connections.length
                      ? `${readiness.connections.filter((c) => c.feasible).length} of ${readiness.connections.length} feasible`
                      : "No MT5 accounts"}
                  </Badge>
                )}
              </div>
            </CardHeader>
            {readiness ? (
              <div className="space-y-3">
                <p className="text-xs text-text-muted">
                  Preview only - no order is sent. Shows the broker minimum lot for{" "}
                  {readiness.symbol} {readiness.side.toUpperCase()} with a {readiness.stop_pips}-pip
                  stop, using a {readiness.min_lot_risk_pct}% equity cap.
                </p>
                {(readiness.connections ?? []).length === 0 ? (
                  <p className="text-sm text-text-muted">
                    Connect an MT5 account to preview minimum-lot sizing and margin.
                  </p>
                ) : (
                  readiness.connections.map((c) => (
                    <div key={c.connection_id} className="rounded-lg border border-border bg-bg-tertiary p-3">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-sm font-medium">
                          {c.exchange.toUpperCase()} · {c.is_paper ? "Demo" : "Live"} · {c.currency ?? "USD"}
                        </span>
                        <Badge variant={c.feasible ? "green" : "yellow"}>
                          {c.feasible ? "Min lot fits" : "Not feasible"}
                        </Badge>
                      </div>
                      {c.feasible ? (
                        <p className="mt-1 text-xs text-text-secondary">
                          Equity {money(c.equity, c.currency)} · cap {money(c.risk_cap, c.currency)} ·{" "}
                          {c.lots ?? "-"} lots · loss at stop {money(c.expected_loss, c.currency)} · margin{" "}
                          {money(c.margin_required, c.currency)}
                        </p>
                      ) : (
                        <p className="mt-1 text-xs text-yellow">{c.reason || "Preview unavailable"}</p>
                      )}
                    </div>
                  ))
                )}
                <p className="text-xs text-text-muted">
                  The fallback only runs when normal sizing is below the broker minimum lot. It never
                  upsizes above that minimum, and it tightens the stop if the minimum-lot loss exceeds
                  the cap.
                </p>
              </div>
            ) : (
              <p className="text-sm text-text-muted">Preparing broker readiness preview...</p>
            )}
          </Card>

          <Card>
            <CardHeader>
              <div className="flex items-center justify-between gap-2">
                <CardTitle>Risk limits</CardTitle>
                <Badge variant={limits?.kill_switch_active ? "red" : "green"}>
                  {limits?.kill_switch_active ? "KILL SWITCH ON" : "Active"}
                </Badge>
              </div>
            </CardHeader>
            {limits ? (
              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-3 text-sm">
                  <div>
                    <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Max daily loss</p>
                    <p className="font-mono">{limits.max_daily_loss_pct}%</p>
                  </div>
                  <div>
                    <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Daily trades</p>
                    <p className="font-mono">{limits.trades_today ?? 0} / {limits.max_daily_trades}</p>
                  </div>
                  <div>
                    <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Open positions</p>
                    <p className="font-mono">{limits.open_positions ?? 0} / {limits.max_positions}</p>
                  </div>
                  <div>
                    <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Max position size</p>
                    <p className="font-mono">{limits.max_position_size_pct}%</p>
                  </div>
                </div>
                <p className="text-xs text-text-muted">
                  Min-lot mode enforces one open position at a time and stops after the daily loss or
                  daily trade limit. Live risk limits apply to the live ledger.
                </p>
                <Button
                  variant="secondary"
                  size="sm"
                  className="w-full"
                  disabled={savingLimits || (
                    Number(limits.max_daily_loss_pct) === 50
                    && Number(limits.max_positions) === 1
                    && Number(limits.max_daily_trades) === 1
                  )}
                  onClick={applySmallAccountLimits}
                >
                  {savingLimits
                    ? "Saving limits..."
                    : Number(limits.max_daily_loss_pct) === 50
                      && Number(limits.max_positions) === 1
                      && Number(limits.max_daily_trades) === 1
                      ? "Small-account limits applied"
                      : "Apply small-account limits (1 open · 1 trade/day · 50% loss)"}
                </Button>
              </div>
            ) : (
              <p className="text-sm text-text-muted">Could not load risk limits.</p>
            )}
          </Card>
        </div>
      )}

      {loading ? (
        <Card><p className="text-sm text-text-muted">Loading...</p></Card>
      ) : settings ? (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <div className="space-y-6">
            <Card>
              <CardHeader>
                <CardTitle>Master Control</CardTitle>
              </CardHeader>
              <div className="space-y-4">
                <Button
                  variant={settings.enabled ? "secondary" : "primary"}
                  className="w-full"
                  disabled={saving}
                  onClick={() => save({ ...settings, enabled: !settings.enabled })}
                >
                  {settings.enabled ? "Disable Auto-Trade" : "Enable Auto-Trade"}
                </Button>
                <Select
                  label="Route"
                  value={settings.route}
                  options={[
                    { value: "paper", label: "Paper (demo)" },
                    ...(canGoLive ? [{ value: "live", label: "Live (broker)" }] : []),
                  ]}
                  onChange={(e) => save({ ...settings, route: e.target.value as "paper" | "live" })}
                />
                {!canGoLive && (
                  <p className="text-xs text-text-muted">
                    Live routing needs a paid plan —{" "}
                    <Link href="/billing" className="text-green underline">upgrade</Link> to trade real money.
                    For now your orders stay on the paper ledger.
                  </p>
                )}
                {settings.route === "live" ? (
                  <p className="text-xs text-text-muted">
                    Live route only uses live broker connections (for example Exness for forex and commodities). Paper
                    connections are never used, and markets without a live connection are skipped and logged. Manage
                    live connections on the{" "}
                    <Link href="/exchanges" className="text-green underline">Exchanges</Link> page.
                  </p>
                ) : (
                  <p className="text-xs text-text-muted">
                    Paper route uses your paper connections (for example Bybit demo for crypto) and falls back to the
                    simulated paper ledger for markets without one. Live connections are never touched. Manage paper
                    connections on the{" "}
                    <Link href="/exchanges" className="text-green underline">Exchanges</Link> page.
                  </p>
                )}
                <Input
                  label="Risk per trade (%)"
                  type="number"
                  min="0.1"
                  max="10"
                  step="0.1"
                  value={riskInput}
                  onChange={(e) => setRiskInput(e.target.value)}
                  onBlur={() => {
                    const v = Math.max(0.1, Math.min(10, Number(riskInput) || 1));
                    setRiskInput(String(v));
                    if (v !== settings.per_trade_risk_pct) {
                      save({ ...settings, per_trade_risk_pct: v });
                    }
                  }}
                  disabled={saving}
                />
                <Input
                  label="Min-lot risk cap (% of equity)"
                  type="number"
                  min="0.1"
                  max="50"
                  step="0.5"
                  value={minLotInput}
                  onChange={(e) => setMinLotInput(e.target.value)}
                  onBlur={() => {
                    const v = Math.max(0.1, Math.min(50, Number(minLotInput) || 50));
                    setMinLotInput(String(v));
                    if (v !== settings.min_lot_risk_pct) {
                      save({ ...settings, min_lot_risk_pct: v });
                    }
                  }}
                  disabled={saving}
                />
                <p className="text-xs text-text-muted -mt-2">
                  Used only when normal sizing is below the broker minimum lot. Default 50% (half the
                  account) caps the loss at the tightened stop; the order never exceeds the minimum lot.
                </p>
                <Input
                  label="Min confidence"
                  type="number"
                  min="0"
                  max="1"
                  step="0.05"
                  value={confInput}
                  onChange={(e) => setConfInput(e.target.value)}
                  onBlur={() => {
                    const v = Math.max(0, Math.min(1, Number(confInput) || 0));
                    setConfInput(String(v));
                    if (v !== settings.min_confidence) {
                      save({ ...settings, min_confidence: v });
                    }
                  }}
                  disabled={saving}
                />
              </div>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>Latest attempt by market</CardTitle>
              </CardHeader>
              {latestByMarket.length === 0 ? (
                <p className="text-sm text-text-muted">
                  No auto-trade attempts logged yet. The next scan that produces a signal will appear here,
                  including any skip reason.
                </p>
              ) : (
                <div className="space-y-3">
                  {latestByMarket.map((entry) => (
                    <div key={entry.market} className="rounded-lg border border-border bg-bg-tertiary p-3">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-sm font-medium capitalize">{entry.market}</span>
                        <Badge variant={STATUS_VARIANT[entry.status] ?? "gray"}>
                          {entry.status.toUpperCase()}
                        </Badge>
                      </div>
                      <p className="mt-1 text-xs text-text-secondary">
                        {entry.direction.toUpperCase()} {entry.symbol} · {entry.route} route ·{" "}
                        {timeAgo(entry.created_at)}
                      </p>
                      {entry.reason && entry.reason !== "ok" && (
                        <p className="mt-1 text-xs text-text-muted">{entry.reason}</p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>Markets</CardTitle>
              </CardHeader>
              <div className="space-y-2">
                {MARKET_CHIPS.map((c) => {
                  const active = settings.markets.includes(c.market);
                  return (
                    <button
                      key={c.market}
                      onClick={() => toggleMarket(c.market)}
                      disabled={saving}
                      className={`w-full flex items-center justify-between px-4 py-3 rounded-lg border text-sm transition-colors ${
                        active
                          ? "bg-green/10 border-green/40 text-text-primary"
                          : "bg-bg-tertiary border-border text-text-secondary hover:bg-bg-hover"
                      }`}
                    >
                      <span>{c.label}</span>
                      <Badge variant={active ? "green" : "gray"}>{c.tier}</Badge>
                    </button>
                  );
                })}
              </div>
              {user?.tier && user.tier !== "vip" && (
                <p className="text-xs text-text-muted mt-3">
                  Crypto signals need VIP tier; stock needs Premium. Upgrade under{" "}
                  <Link href="/billing" className="text-green underline">Plans</Link>.
                </p>
              )}
            </Card>

            <Card>
              <CardHeader>
                <div className="flex items-center justify-between gap-2">
                  <CardTitle>Pairs</CardTitle>
                  <Badge variant={selectedPairs.length ? "green" : "gray"}>
                    {selectedPairs.length ? `${selectedPairs.length} selected` : "All pairs"}
                  </Badge>
                </div>
              </CardHeader>
              <p className="text-xs text-text-muted">
                No selection means every pair in the enabled markets. Only selected pairs can auto-trade.
              </p>
              {selectedPairs.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-1.5">
                  {selectedPairs.map((symbol) => (
                    <button
                      key={symbol}
                      type="button"
                      onClick={() => togglePair(symbol)}
                      disabled={saving}
                      className="rounded-md border border-green/40 bg-green/10 px-2 py-1 text-xs text-text-primary hover:bg-green/20"
                    >
                      {symbol} ×
                    </button>
                  ))}
                </div>
              )}
              <div className="mt-3">
                <Input
                  placeholder="Search pairs"
                  value={pairQuery}
                  onChange={(e) => setPairQuery(e.target.value)}
                />
              </div>
              <div className="mt-2 max-h-56 space-y-1 overflow-y-auto">
                {availablePairs.length === 0 ? (
                  <p className="text-xs text-text-muted">Enable a market to choose its pairs.</p>
                ) : filteredPairs.length === 0 ? (
                  <p className="text-xs text-text-muted">No pairs match that search.</p>
                ) : (
                  filteredPairs.map((instrument) => {
                    const active = selectedPairs.some(
                      (s) => pairKey(s) === pairKey(instrument.symbol)
                    );
                    return (
                      <button
                        key={instrument.symbol}
                        type="button"
                        onClick={() => togglePair(instrument.symbol)}
                        disabled={saving}
                        className={`w-full flex items-center justify-between rounded-md border px-3 py-2 text-left text-sm transition-colors ${
                          active
                            ? "border-green/40 bg-green/10 text-text-primary"
                            : "border-border bg-bg-tertiary text-text-secondary hover:bg-bg-hover"
                        }`}
                      >
                        <span>{instrument.symbol}</span>
                        <span className="text-xs text-text-muted">{instrument.market}</span>
                      </button>
                    );
                  })
                )}
              </div>
              {selectedPairs.length > 0 && (
                <Button
                  variant="secondary"
                  size="sm"
                  className="mt-3 w-full"
                  disabled={saving}
                  onClick={() => save({ ...settings, symbols: [] })}
                >
                  Allow all pairs
                </Button>
              )}
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>Horizons</CardTitle>
              </CardHeader>
              <div className="space-y-2">
                {TERM_CHIPS.map((c) => {
                  const active =
                    !settings.terms?.length || settings.terms.includes(c.term);
                  return (
                    <button
                      key={c.term}
                      onClick={() => toggleTerm(c.term)}
                      disabled={saving}
                      className={`w-full flex items-center justify-between px-4 py-3 rounded-lg border text-sm transition-colors ${
                        active
                          ? "bg-green/10 border-green/40 text-text-primary"
                          : "bg-bg-tertiary border-border text-text-secondary hover:bg-bg-hover"
                      }`}
                    >
                      <span>{c.label}</span>
                      <Badge variant={active ? "green" : "gray"}>{c.note}</Badge>
                    </button>
                  );
                })}
              </div>
              <p className="text-xs text-text-muted mt-3">
                No selection means every horizon. Fast lanes (5-15m, 15-60m) always
                execute on the paper ledger, never live.
              </p>
            </Card>
          </div>

          <div className="lg:col-span-2">
            <Card padding={false}>
              <div className="px-4 pt-4">
                <CardTitle>Auto-Trade Ledger</CardTitle>
                <p className="text-xs text-text-muted mt-1">
                  Every signal the AI evaluated, and what it did about it.
                </p>
              </div>
              <div className="mt-2 divide-y divide-border/50">
                {log.length === 0 ? (
                  <p className="px-4 py-6 text-sm text-text-muted">
                    No auto-trade attempts yet. Enable Auto-Trade and the next market scan will begin the ledger.
                  </p>
                ) : (
                  log.map((e) => (
                    <div key={e.id} className="flex items-start justify-between gap-3 px-4 py-3 text-sm">
                      <div className="flex items-center gap-2">
                        <Badge variant={e.direction === "buy" ? "green" : "red"}>{e.direction.toUpperCase()}</Badge>
                        <span className="font-medium">{e.symbol}</span>
                        <span className="text-text-muted capitalize">{e.market}</span>
                        {e.quantity && <span className="font-mono text-xs text-text-muted">{e.quantity}</span>}
                        {e.entry_price && <span className="font-mono text-xs text-text-muted">@{e.entry_price}</span>}
                      </div>
                      <div className="flex flex-col items-end gap-1">
                        <div className="flex items-center gap-2">
                          <Badge variant={e.route === "live" ? "blue" : "gray"}>{e.route}</Badge>
                          <Badge variant={STATUS_VARIANT[e.status] ?? "gray"}>{e.status.toUpperCase()}</Badge>
                        </div>
                        {e.reason && e.reason !== "ok" && (
                          <span className="text-xs text-text-muted max-w-xs text-right">{e.reason}</span>
                        )}
                      </div>
                    </div>
                  ))
                )}
              </div>
            </Card>
          </div>
        </div>
      ) : null}
    </div>
  );
}