"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Card, CardHeader, CardTitle, StatCard } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/EmptyState";
import type {
  BrokerAccountsOverview,
  DashboardOverview,
  PortfolioPerformance,
} from "@/lib/types";

interface AccuracyResponse {
  overall: { closed_trades: number; win_rate: number; total_pnl: number };
}

interface ExchangeConn {
  id: string;
  exchange: string;
  display_name?: string;
  markets?: string[];
  is_paper: boolean;
  is_active: boolean;
  key_masked?: string;
  connected_at?: string | null;
  last_checked?: string | null;
}

interface BrokerSnapshot {
  account_id?: string;
  account_number?: string;
  account_name?: string;
  server?: string | null;
  currency?: string;
  environment?: string | null;
  balance?: number;
  equity?: number;
  unrealized_pl?: number;
  margin_free?: number;
  leverage?: number | null;
  open_trade_count?: number;
}

interface SnapshotState {
  loading: boolean;
  error?: string;
  data?: BrokerSnapshot;
}

interface AdapterMeta {
  name: string;
  display_name: string;
  needs_server?: boolean;
  key_label?: string;
  server_label?: string;
}

interface AutoTradeEntry {
  id: string;
  symbol: string;
  market: string;
  direction: string;
  confidence: number | null;
  quantity: number | null;
  entry_price: number | null;
  route: string;
  status: string;
  reason: string | null;
  trade_id: string | null;
  created_at: string;
}

type Mode = "demo" | "live";

function formatAmount(value: number, currency: string): string {
  if (!currency || currency === "MIXED") {
    return `${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}${
      currency === "MIXED" ? " (mixed)" : ""
    }`;
  }
  try {
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency,
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(value);
  } catch {
    return `${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${currency}`;
  }
}

function signedAmount(value: number, currency: string): string {
  return `${value >= 0 ? "+" : "-"}${formatAmount(Math.abs(value), currency)}`;
}

function timeAgo(iso: string): string {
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

function statusVariant(status: string): "green" | "red" | "yellow" | "gray" {
  const s = (status || "").toLowerCase();
  if (["executed", "filled", "placed", "success", "open"].includes(s)) return "green";
  if (["skipped", "pending"].includes(s)) return "yellow";
  if (["failed", "error", "rejected"].includes(s)) return "red";
  return "gray";
}

export default function OverviewPage() {
  const { token } = useAuth();
  const [tab, setTab] = useState<"summary" | "connections">("summary");
  const [mode, setMode] = useState<Mode>("demo");
  const modeTouched = useRef(false);
  const routeRef = useRef<"paper" | "live" | null>(null);
  const [autoRoute, setAutoRoute] = useState<"paper" | "live" | null>(null);
  const [snaps, setSnaps] = useState<Record<string, SnapshotState>>({});
  const autoFetched = useRef(false);

  const [overview, setOverview] = useState<DashboardOverview | null>(null);
  const [perf, setPerf] = useState<PortfolioPerformance | null>(null);
  const [accuracy, setAccuracy] = useState<AccuracyResponse | null>(null);
  const [accounts, setAccounts] = useState<BrokerAccountsOverview | null>(null);
  const [trades, setTrades] = useState<AutoTradeEntry[]>([]);
  const [tradesLoaded, setTradesLoaded] = useState(false);

  const [conns, setConns] = useState<ExchangeConn[] | null>(null);
  const [adapters, setAdapters] = useState<AdapterMeta[]>([]);
  const [mt5Broker, setMt5Broker] = useState("");
  const [mt5Account, setMt5Account] = useState("");
  const [mt5Server, setMt5Server] = useState("");
  const [mt5Password, setMt5Password] = useState("");
  const [mt5Paper, setMt5Paper] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [connectError, setConnectError] = useState<string | null>(null);
  const [connectNotice, setConnectNotice] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [connectOpen, setConnectOpen] = useState(false);

  const loadConnections = useCallback(async () => {
    if (!token) return;
    try {
      const list = await api<ExchangeConn[]>("/api/exchanges", { token });
      setConns(list);
      const meta = await api<AdapterMeta[]>("/api/exchanges/meta", { token });
      const mt5Adapters = meta.filter((a) => a.needs_server);
      setAdapters(mt5Adapters);
      setMt5Broker((current) => current || mt5Adapters[0]?.name || "");
    } catch {
      setConns([]);
    }
  }, [token]);

  const loadAccounts = useCallback(async () => {
    if (!token) return;
    try {
      const data = await api<BrokerAccountsOverview>("/api/portfolio/accounts", { token });
      setAccounts(data);
      if (!modeTouched.current && routeRef.current === null) {
        setMode(data.accounts.length > 0 ? "live" : "demo");
      }
    } catch {
      /* leave as-is */
    }
  }, [token]);

  useEffect(() => {
    if (!token) return;
    const demoSuffix = `is_demo=${mode === "live" ? "false" : "true"}`;
    api<DashboardOverview>(`/api/dashboard/overview?${demoSuffix}`, { token })
      .then(setOverview)
      .catch(() => {});
    api<PortfolioPerformance>(`/api/portfolio/performance?${demoSuffix}`, { token })
      .then(setPerf)
      .catch(() => {});
    api<AccuracyResponse>("/api/signals/accuracy", { token }).then(setAccuracy).catch(() => {});
  }, [token, mode]);

  useEffect(() => {
    if (!token) return;
    routeRef.current = null;
    api<{ route: "paper" | "live" }>("/api/auto-trade/settings", { token })
      .then((s) => {
        routeRef.current = s.route;
        setAutoRoute(s.route);
        if (!modeTouched.current) {
          setMode(s.route === "live" ? "live" : "demo");
        }
      })
      .catch(() => {});
    api<{ entries: AutoTradeEntry[] }>("/api/auto-trade/log?limit=5", { token })
      .then((res) => setTrades(res.entries ?? []))
      .catch(() => {})
      .finally(() => setTradesLoaded(true));
    void loadConnections();
    void loadAccounts();
  }, [token, loadConnections, loadAccounts]);

  function switchMode(next: Mode) {
    modeTouched.current = true;
    setMode(next);
    setOverview(null);
    setPerf(null);
  }

  async function connectMt5(e: React.FormEvent) {
    e.preventDefault();
    if (!token || !mt5Broker) return;
    setConnecting(true);
    setConnectError(null);
    setConnectNotice(null);
    try {
      const credential = `${mt5Account.trim()}|${mt5Server.trim()}`;
      const res = await api<{ id?: string; validation?: { ok: boolean; detail?: string } }>("/api/exchanges/connect", {
        method: "POST",
        token,
        timeoutMs: 90000,
        body: JSON.stringify({
          exchange: mt5Broker,
          api_key: credential,
          api_secret: mt5Password,
          is_paper: mt5Paper,
        }),
      });
      if (res.validation && !res.validation.ok) {
        setConnectError(res.validation.detail || "MT5 validation failed");
      } else {
        setConnectNotice("MT5 connected - the terminal is logging into this account now.");
        setMt5Password("");
        setConnectOpen(false);
        await loadConnections();
        await refreshAccounts();
        if (res.id) void fetchSnapshot(res.id);
      }
    } catch (err) {
      setConnectError(err instanceof Error ? err.message : "Could not connect MT5");
    } finally {
      setConnecting(false);
    }
  }

  async function refreshAccounts() {
    if (!token) return;
    setRefreshing(true);
    try {
      const data = await api<BrokerAccountsOverview>("/api/portfolio/accounts/refresh", {
        method: "POST",
        token,
        timeoutMs: 120000,
      });
      setAccounts(data);
    } catch {
      /* keep last snapshot */
    } finally {
      setRefreshing(false);
    }
  }

  const fetchSnapshot = useCallback(
    async (id: string) => {
      if (!token) return;
      setSnaps((s) => ({ ...s, [id]: { ...s[id], loading: true, error: undefined } }));
      try {
        const res = await api<{ exchange: string; account: BrokerSnapshot }>(
          `/api/exchanges/${id}/account`,
          { token, timeoutMs: 120000 }
        );
        setSnaps((s) => ({ ...s, [id]: { loading: false, data: res.account } }));
      } catch (err) {
        setSnaps((s) => ({
          ...s,
          [id]: { loading: false, error: err instanceof Error ? err.message : "Could not read the account" },
        }));
      }
    },
    [token]
  );

  // Once per session, pull live details for the active connections -
  // sequentially, because the MT5 bridge serves one terminal at a time.
  useEffect(() => {
    if ((tab !== "connections" && !(tab === "summary" && mode === "live")) || autoFetched.current || !conns?.length) return;
    autoFetched.current = true;
    const active = conns.filter((c) => c.is_active);
    (async () => {
      for (const c of active) {
        await fetchSnapshot(c.id);
      }
    })();
  }, [tab, conns, fetchSnapshot]);

  const pnl = perf?.total_pnl ?? overview?.total_pnl ?? 0;
  const closedTrades = perf ? perf.wins + perf.losses : 0;
  const totals = accounts?.totals;
  const hasBroker = (accounts?.accounts.length ?? 0) > 0;
  const snapAccounts = Object.values(snaps)
    .map((s) => s.data)
    .filter((a): a is BrokerSnapshot => Boolean(a));
  const liveTotals =
    totals && hasBroker
      ? {
          balance: totals.balance,
          equity: totals.equity,
          unrealized: totals.unrealized_pl,
          positions: totals.open_positions,
          accounts: totals.accounts,
          currency: totals.currency,
        }
      : snapAccounts.length
        ? {
            balance: snapAccounts.reduce((sum, a) => sum + (a.balance ?? 0), 0),
            equity: snapAccounts.reduce((sum, a) => sum + (a.equity ?? 0), 0),
            unrealized: snapAccounts.reduce((sum, a) => sum + (a.unrealized_pl ?? 0), 0),
            positions: snapAccounts.reduce((sum, a) => sum + (a.open_trade_count ?? 0), 0),
            accounts: snapAccounts.length,
            currency: snapAccounts[0]?.currency ?? "USD",
          }
        : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-1 rounded-lg border border-border bg-bg-tertiary p-1">
          {(["summary", "connections"] as const).map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => setTab(t)}
              aria-pressed={tab === t}
              className={`rounded-md px-4 py-1.5 text-sm font-medium transition-colors ${
                tab === t ? "bg-green text-bg-primary" : "text-text-secondary hover:text-text-primary"
              }`}
            >
              {t === "summary" ? "Summary" : "Connections"}
            </button>
          ))}
        </div>
        {tab === "summary" && (
          <div className="flex items-center gap-2">
            {mode === "live" && (
              <Button size="sm" onClick={() => setConnectOpen(true)}>
                Add another live account
              </Button>
            )}
            <div className="flex items-center gap-1 rounded-lg border border-border bg-bg-tertiary p-1">
              {(["demo", "live"] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => switchMode(m)}
                  aria-pressed={mode === m}
                  className={`rounded-md px-4 py-1.5 text-sm font-medium capitalize transition-colors ${
                    mode === m ? "bg-green text-bg-primary" : "text-text-secondary hover:text-text-primary"
                  }`}
                >
                  {m}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>

      {tab === "summary" && autoRoute && (
        <Card className={autoRoute === "live" ? "border-green/40 bg-green/10" : "border-yellow/40 bg-yellow-dim"}>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-start gap-3">
              <span className={`mt-1 h-2 w-2 shrink-0 rounded-full ${autoRoute === "live" ? "bg-green" : "bg-yellow"}`} />
              <div>
                <p className="text-sm font-medium text-text-primary">
                  Auto-trade route: {autoRoute === "live" ? "Live (broker)" : "Paper (demo)"}
                </p>
                <p className="mt-1 text-xs text-text-secondary">
                  {autoRoute === "live"
                    ? "AI orders use live broker connections only. Demo connections are never touched."
                    : "AI orders stay on the paper ledger and never use live broker connections. Switch the route in Automation to trade live."}
                </p>
              </div>
            </div>
            <Link href="/trading/automation" className="text-xs text-green underline">
              Manage route
            </Link>
          </div>
        </Card>
      )}

      {tab === "connections" ? (
        <Card>
          <CardHeader>
            <CardTitle>Saved broker connections</CardTitle>
            <Link href="/exchanges" className="text-xs text-text-muted transition-colors hover:text-text-primary">
              Manage connections
            </Link>
          </CardHeader>
          {conns === null ? (
            <div className="space-y-4">
              {Array.from({ length: 2 }).map((_, i) => (
                <div key={i} className="space-y-2">
                  <Skeleton className="h-4 w-48" />
                  <Skeleton className="h-3 w-72" />
                </div>
              ))}
            </div>
          ) : conns.length === 0 ? (
            <EmptyState
              title="No broker connections"
              description="Connect MT5 or an exchange to route auto-trades and see live account details."
              action={
                <Link href="/exchanges" className="text-sm text-green underline-offset-2 hover:underline">
                  Connect a broker
                </Link>
              }
            />
          ) : (
            <ul className="divide-y divide-border/60">
              {conns.map((c) => {
                const snap = snaps[c.id];
                const acct = snap?.data;
                const currency = acct?.currency ?? "USD";
                return (
                  <li key={c.id} className="py-4 first:pt-0 last:pb-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold">{c.display_name || c.exchange.toUpperCase()}</span>
                      {acct?.account_name && (
                        <span className="text-sm text-text-secondary">{acct.account_name}</span>
                      )}
                      <Badge variant={c.is_paper ? "yellow" : "green"}>{c.is_paper ? "PAPER" : "LIVE"}</Badge>
                      <Badge variant={c.is_active ? "green" : "red"} dot>
                        {c.is_active ? "ACTIVE" : "INACTIVE"}
                      </Badge>
                      {snap?.loading && (
                        <Badge variant="gray" dot>reading MT5</Badge>
                      )}
                      <span className="ml-auto text-[11px] text-text-muted">
                        {c.key_masked ?? ""}
                        {c.last_checked ? ` � checked ${timeAgo(c.last_checked)}` : ""}
                      </span>
                    </div>

                    {snap?.error && <p className="mt-2 text-xs text-red">{snap.error}</p>}

                    {acct ? (
                      <div className="mt-3 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
                        <div>
                          <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Login</p>
                          <p className="mt-1 font-mono">{acct.account_id || "-"}</p>
                        </div>
                        <div>
                          <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Server</p>
                          <p className="mt-1 font-mono">{acct.server || "-"}</p>
                        </div>
                        <div>
                          <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Mode</p>
                          <p className="mt-1 capitalize">{acct.environment || "-"}</p>
                        </div>
                        <div>
                          <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Open positions</p>
                          <p className="mt-1 font-mono">{acct.open_trade_count ?? "-"}</p>
                        </div>
                        <div>
                          <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Balance</p>
                          <p className="mt-1 font-mono">
                            {acct.balance == null ? "-" : formatAmount(acct.balance, currency)}
                          </p>
                        </div>
                        <div>
                          <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Equity</p>
                          <p className="mt-1 font-mono">
                            {acct.equity == null ? "-" : formatAmount(acct.equity, currency)}
                          </p>
                        </div>
                        <div>
                          <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">Unrealized P&L</p>
                          <p className={`mt-1 font-mono ${(acct.unrealized_pl ?? 0) >= 0 ? "text-green" : "text-red"}`}>
                            {acct.unrealized_pl == null ? "-" : signedAmount(acct.unrealized_pl, currency)}
                          </p>
                        </div>
                        <div className="flex items-end justify-end">
                          <Button size="sm" variant="secondary" onClick={() => fetchSnapshot(c.id)} disabled={snap?.loading}>
                            {snap?.loading ? "Fetching..." : "Fetch from MT5"}
                          </Button>
                        </div>
                      </div>
                    ) : (
                      !snap?.loading && (
                        <div className="mt-2 flex items-center justify-between gap-3">
                          <p className="text-xs text-text-muted">Account details not loaded yet.</p>
                          <Button size="sm" variant="secondary" onClick={() => fetchSnapshot(c.id)}>
                            Fetch from MT5
                          </Button>
                        </div>
                      )
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </Card>
      ) : (
        <>
      {mode === "demo" ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <StatCard
            label="Balance"
            value={overview ? formatAmount(overview.portfolio_value, "USD") : <Skeleton className="h-7 w-28" />}
            change={overview ? `${overview.open_trades} open trade${overview.open_trades === 1 ? "" : "s"}` : undefined}
          />
          <StatCard
            label="P&L"
            value={perf ? signedAmount(pnl, "USD") : <Skeleton className="h-7 w-24" />}
            change={perf ? `${closedTrades} closed` : undefined}
            changeTone={pnl >= 0 ? "up" : "down"}
          />
          <StatCard
            label="Win rate"
            value={perf ? `${perf.win_rate}%` : <Skeleton className="h-7 w-16" />}
            change={perf ? `${perf.wins}W / ${perf.losses}L` : undefined}
          />
          <StatCard
            label="Signal accuracy"
            value={accuracy ? `${accuracy.overall.win_rate}%` : <Skeleton className="h-7 w-16" />}
            change={accuracy ? `${accuracy.overall.closed_trades} closed trades` : undefined}
          />
        </div>
      ) : (
        <>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard
              label="Balance"
              value={liveTotals ? formatAmount(liveTotals.balance, liveTotals.currency) : <Skeleton className="h-7 w-28" />}
              change={liveTotals ? `${liveTotals.accounts} account${liveTotals.accounts === 1 ? "" : "s"}` : undefined}
            />
            <StatCard
              label="Equity"
              value={liveTotals ? formatAmount(liveTotals.equity, liveTotals.currency) : <Skeleton className="h-7 w-28" />}
            />
            <StatCard
              label="Unrealized P&L"
              value={liveTotals ? signedAmount(liveTotals.unrealized, liveTotals.currency) : <Skeleton className="h-7 w-24" />}
              changeTone={(liveTotals?.unrealized ?? 0) >= 0 ? "up" : "down"}
              change={liveTotals ? `${liveTotals.positions} open position${liveTotals.positions === 1 ? "" : "s"}` : undefined}
            />
            <StatCard
              label="Closed trades"
              value={perf ? closedTrades.toString() : <Skeleton className="h-7 w-12" />}
              change={perf ? `win rate ${perf.win_rate}%` : undefined}
            />
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Connected brokers</CardTitle>
              <div className="flex items-center gap-2">
                <Link href="/exchanges" className="text-xs text-text-muted transition-colors hover:text-text-primary">
                  Manage connections
                </Link>
                <Button variant="secondary" size="sm" onClick={refreshAccounts} disabled={refreshing}>
                  {refreshing ? "Refreshing..." : "Refresh balances"}
                </Button>
              </div>
            </CardHeader>
            {conns && conns.length > 0 ? (
              <ul className="divide-y divide-border/60">
                {conns.map((c) => {
                  const snap = snaps[c.id]?.data;
                  const ov = accounts?.accounts.find((a) => a.connection_id === c.id);
                  const balance = snap?.balance ?? ov?.balance ?? null;
                  const equity = snap?.equity ?? ov?.equity ?? null;
                  const positions = snap?.open_trade_count ?? ov?.open_positions ?? null;
                  const currency = snap?.currency ?? ov?.currency ?? "USD";
                  return (
                    <li key={c.id} className="flex items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
                      <div className="flex min-w-0 items-center gap-3">
                        <Badge variant={c.is_paper ? "yellow" : "green"}>{c.is_paper ? "DEMO" : "LIVE"}</Badge>
                        <div className="min-w-0">
                          <p className="truncate text-sm font-medium">
                            {snap?.account_name || c.display_name || c.exchange.toUpperCase()}
                            {snap?.account_id && <span className="text-text-muted"> � {snap.account_id}</span>}
                          </p>
                          <p className="truncate text-[11px] text-text-muted">
                            {snap?.server || ov?.account_id || "server unknown"} � {c.is_active ? "active" : "inactive"}
                          </p>
                        </div>
                      </div>
                      <div className="shrink-0 text-right">
                        <p className="font-mono text-sm">{balance == null ? "-" : formatAmount(balance, currency)}</p>
                        <p className="text-[11px] text-text-muted">
                          {equity == null ? "" : `eq ${formatAmount(equity, currency)} � `}
                          {positions ?? 0} pos
                        </p>
                      </div>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <EmptyState
                title="No live accounts yet"
                description="Add your MT5 account to see balance, equity and positions here."
              />
            )}
          </Card>
        </>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Last 5 auto trades</CardTitle>
          <Link href="/trading/automation" className="text-xs text-text-muted transition-colors hover:text-text-primary">
            View automation
          </Link>
        </CardHeader>
        {!tradesLoaded ? (
          <div className="space-y-3">
            {Array.from({ length: 5 }).map((_, i) => (
              <div key={i} className="flex items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                  <Skeleton className="h-5 w-12 rounded-full" />
                  <div className="space-y-1.5">
                    <Skeleton className="h-3.5 w-24" />
                    <Skeleton className="h-2.5 w-40" />
                  </div>
                </div>
                <Skeleton className="h-5 w-16 rounded-full" />
              </div>
            ))}
          </div>
        ) : trades.length === 0 ? (
          <EmptyState
            title="No auto trades yet"
            description="When a signal fires and auto-trade is enabled, the routed orders and their outcomes appear here."
          />
        ) : (
          <ul className="divide-y divide-border/60">
            {trades.map((t) => {
              const side = (t.direction || "").toLowerCase();
              return (
                <li key={t.id} className="flex items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
                  <div className="flex min-w-0 items-center gap-3">
                    <Badge variant={side === "sell" || side === "short" ? "red" : "green"}>
                      {side ? side.toUpperCase() : "?"}
                    </Badge>
                    <div className="min-w-0">
                      <p className="truncate text-sm font-medium">{t.symbol}</p>
                      <p className="truncate text-[11px] text-text-muted">
                        {t.route} route � {timeAgo(t.created_at)}
                        {t.reason ? ` � ${t.reason}` : ""}
                      </p>
                    </div>
                  </div>
                  <Badge variant={statusVariant(t.status)}>{t.status || "unknown"}</Badge>
                </li>
              );
            })}
          </ul>
        )}
      </Card>
        </>
      )}

      <Modal open={connectOpen} onClose={() => setConnectOpen(false)} title="Add another live account">
        <form onSubmit={connectMt5} className="grid grid-cols-1 gap-3">
          <div className="space-y-1.5">
            <label className="block text-sm font-medium text-text-secondary">Broker</label>
            <select
              value={mt5Broker}
              onChange={(e) => setMt5Broker(e.target.value)}
              className="w-full rounded-lg border border-border bg-bg-tertiary px-3 py-2.5 text-sm text-text-primary outline-none transition-colors focus:border-green/50 focus:ring-2 focus:ring-green/15"
            >
              {adapters.map((a) => (
                <option key={a.name} value={a.name}>
                  {a.display_name}
                </option>
              ))}
            </select>
          </div>
          <Input
            label={adapters.find((a) => a.name === mt5Broker)?.key_label ?? "MT5 account"}
            placeholder="12345678"
            value={mt5Account}
            onChange={(e) => setMt5Account(e.target.value)}
            required
          />
          <Input
            label={adapters.find((a) => a.name === mt5Broker)?.server_label ?? "MT5 server"}
            placeholder="Exness-MT5Real8"
            value={mt5Server}
            onChange={(e) => setMt5Server(e.target.value)}
            required
          />
          <Input
            label="MT5 password"
            type="password"
            placeholder="Trading password"
            value={mt5Password}
            onChange={(e) => setMt5Password(e.target.value)}
            required
          />
          <label className="flex items-center gap-2 text-sm text-text-secondary">
            <input
              type="checkbox"
              checked={mt5Paper}
              onChange={(e) => setMt5Paper(e.target.checked)}
              className="h-4 w-4 accent-[var(--color-green)]"
            />
            Paper trading (demo MT5 account)
          </label>
          <div className="flex items-center justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setConnectOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={connecting || !mt5Broker}>
              {connecting ? "Connecting..." : "Connect broker"}
            </Button>
          </div>
        </form>
        {connectError && <p className="mt-3 text-sm text-red">{connectError}</p>}
        {connectNotice && <p className="mt-3 text-sm text-green">{connectNotice}</p>}
      </Modal>
    </div>
  );
}
