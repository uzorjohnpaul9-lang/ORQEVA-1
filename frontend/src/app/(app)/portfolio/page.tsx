"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Card, CardHeader, CardTitle, StatCard } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Select } from "@/components/ui/Select";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/EmptyState";
import { LineChart } from "@/components/charts/LineChart";
import { DonutChart } from "@/components/charts/DonutChart";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type {
  BrokerAccountHistory,
  BrokerAccountsOverview,
  PortfolioPerformance,
} from "@/lib/types";

const DONUT_COLORS = ["#3B82F6", "#00D68F", "#FFBE0B", "#FF4757", "#A855F7"];

function formatAmount(value: number, currency: string) {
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

function money(value: number | null | undefined, currency = "USD") {
  if (value === null || value === undefined) return "-";
  return formatAmount(value, currency);
}

function signedMoney(value: number | null | undefined, currency = "USD") {
  if (value === null || value === undefined) return "-";
  return `${value >= 0 ? "+" : "-"}${formatAmount(Math.abs(value), currency)}`;
}

export default function PortfolioPerformancePage() {
  const { token } = useAuth();
  const [perf, setPerf] = useState<PortfolioPerformance | null>(null);
  const [ledger, setLedger] = useState<"" | "demo" | "live">("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [accounts, setAccounts] = useState<BrokerAccountsOverview | null>(null);
  const [accountError, setAccountError] = useState<string | null>(null);
  const [selectedAccount, setSelectedAccount] = useState("");
  const [history, setHistory] = useState<BrokerAccountHistory | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [historyKey, setHistoryKey] = useState(0);

  useEffect(() => {
    if (!token) return;
    let active = true;
    const demoSuffix = ledger ? `is_demo=${ledger === "demo"}` : "";
    const perfUrl = demoSuffix ? `/api/portfolio/performance?${demoSuffix}` : "/api/portfolio/performance";
    setLoading(true);
    api<PortfolioPerformance>(perfUrl, { token })
      .then((data) => {
        if (active) {
          setPerf(data);
          setError(null);
        }
      })
      .catch(() => {
        if (active) setError("Could not load portfolio");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [token, ledger]);

  useEffect(() => {
    if (!token) return;
    let active = true;
    api<BrokerAccountsOverview>("/api/portfolio/accounts", { token })
      .then((data) => {
        if (!active) return;
        setAccounts(data);
        setSelectedAccount((current) => {
          if (current && data.accounts.some((a) => a.connection_id === current)) return current;
          return data.accounts.find((a) => !a.is_paper)?.connection_id
            ?? data.accounts[0]?.connection_id
            ?? "";
        });
        setAccountError(null);
      })
      .catch(() => {
        if (active) setAccountError("Could not load broker accounts");
      });
    return () => { active = false; };
  }, [token]);

  useEffect(() => {
    if (!token || !selectedAccount) {
      setHistory(null);
      return;
    }
    let active = true;
    api<BrokerAccountHistory>(
      `/api/portfolio/accounts/history?connection_id=${encodeURIComponent(selectedAccount)}&limit=200`,
      { token }
    )
      .then((data) => {
        if (active) setHistory(data);
      })
      .catch(() => {
        if (active) setHistory(null);
      });
    return () => { active = false; };
  }, [token, selectedAccount, historyKey]);

  const refreshAccounts = useCallback(async () => {
    if (!token) return;
    setRefreshing(true);
    setAccountError(null);
    try {
      const data = await api<BrokerAccountsOverview>("/api/portfolio/accounts/refresh", {
        method: "POST",
        token,
      });
      setAccounts(data);
      setSelectedAccount((current) =>
        current && data.accounts.some((a) => a.connection_id === current)
          ? current
          : data.accounts[0]?.connection_id ?? ""
      );
      setHistoryKey((key) => key + 1);
    } catch (err) {
      setAccountError(err instanceof Error ? err.message : "Could not refresh broker accounts");
    } finally {
      setRefreshing(false);
    }
  }, [token]);

  const equityPoints = (history?.points ?? []).filter(
    (point) => point.equity !== null || point.balance !== null
  );
  const selectedLabel = accounts?.accounts.find((a) => a.connection_id === selectedAccount);
  // The authoritative portfolio balance is the broker's live balance; the
  // ORQEVA ledger (starting value + realized P&L) is shown only in Demo mode
  // or when no broker account is connected.
  const brokerTotals =
    ledger !== "demo" && accounts && accounts.totals.accounts > 0 ? accounts.totals : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Performance</h1>
          <p className="text-sm text-text-secondary mt-1">Realized performance, broker balances and allocation</p>
        </div>
        <div className="flex items-center gap-1 rounded-lg border border-border bg-bg-tertiary p-1">
          {([["", "All"], ["demo", "Demo"], ["live", "Live"]] as const).map(([val, label]) => (
            <button
              key={val}
              type="button"
              onClick={() => setLedger(val)}
              className={`rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${
                ledger === val ? "bg-green text-bg" : "text-text-secondary hover:text-text-primary"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {error && <p className="text-sm text-red">{error}</p>}
      {accountError && <p className="text-sm text-red">{accountError}</p>}

      {accounts && accounts.accounts.length > 0 ? (
        <section className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold">Broker Accounts</h2>
              <p className="text-sm text-text-secondary">Equity, balance and P&amp;L read directly from your connected venues.</p>
            </div>
            <Button variant="secondary" size="sm" onClick={refreshAccounts} disabled={refreshing}>
              {refreshing ? "Refreshing..." : "Refresh balances"}
            </Button>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <StatCard label="Live Equity" value={money(accounts.totals.equity, accounts.totals.currency)} />
            <StatCard label="Live Balance" value={money(accounts.totals.balance, accounts.totals.currency)} />
            <StatCard
              label="Unrealized P&L"
              value={signedMoney(accounts.totals.unrealized_pl, accounts.totals.currency)}
              change={`Equity change ${signedMoney(accounts.totals.tracked_pnl, accounts.totals.currency)}`}
            />
            <StatCard label="Open Positions" value={accounts.totals.open_positions.toString()} />
          </div>

          <Card padding={false}>
            <div className="divide-y divide-border/50">
              {accounts.accounts.map((a) => (
                <div
                  key={a.connection_id}
                  className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                >
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">
                        {a.exchange.toUpperCase()} {a.account_id ?? ""}
                      </span>
                      <Badge variant={a.is_paper ? "purple" : "green"}>
                        {a.is_paper ? "DEMO" : "LIVE"}
                      </Badge>
                      {a.is_stale && <Badge variant="yellow">STALE</Badge>}
                    </div>
                    <p className="mt-1 text-xs text-text-muted">
                      Updated {a.captured_at ? new Date(a.captured_at).toLocaleString() : "â€”"}
                    </p>
                  </div>
                  <div className="grid grid-cols-3 gap-4 text-right text-sm sm:gap-8">
                    <div>
                      <p className="text-[11px] uppercase tracking-wide text-text-muted">Equity</p>
                      <p className="font-mono">{money(a.equity, a.currency)}</p>
                    </div>
                    <div>
                      <p className="text-[11px] uppercase tracking-wide text-text-muted">Balance</p>
                      <p className="font-mono">{money(a.balance, a.currency)}</p>
                    </div>
                    <div>
                      <p className="text-[11px] uppercase tracking-wide text-text-muted">Unrealized</p>
                      <p className={`font-mono ${(a.unrealized_pl ?? 0) >= 0 ? "text-green" : "text-red"}`}>
                        {signedMoney(a.unrealized_pl, a.currency)}
                      </p>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </Card>

          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <CardTitle>Account Equity</CardTitle>
                <Select
                  value={selectedAccount}
                  onChange={(e) => setSelectedAccount(e.target.value)}
                  options={accounts.accounts.map((a) => ({
                    value: a.connection_id,
                    label: `${a.exchange.toUpperCase()} ${a.account_id ?? ""} (${a.is_paper ? "demo" : "live"})`,
                  }))}
                />
              </div>
            </CardHeader>
            {equityPoints.length >= 2 ? (
              <LineChart
                data={{
                  labels: equityPoints.map((p) =>
                    p.captured_at
                      ? new Date(p.captured_at).toLocaleString(undefined, {
                          month: "short",
                          day: "numeric",
                          hour: "2-digit",
                          minute: "2-digit",
                        })
                      : ""
                  ),
                  datasets: [
                    {
                      label: `${selectedLabel?.exchange?.toUpperCase() ?? "Broker"} equity`,
                      data: equityPoints.map((p) => p.equity ?? p.balance ?? 0),
                      color: "#00D68F",
                    },
                  ],
                }}
              />
            ) : (
              <p className="py-8 text-center text-sm text-text-muted">
                Waiting for at least two scheduled snapshots to draw the account curve.
              </p>
            )}
          </Card>
        </section>
      ) : accounts ? (
        <Card>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-sm text-text-muted">
              No broker account data yet.{" "}
              <Link href="/exchanges" className="text-green underline">Connect MT5</Link>{" "}
              and refresh to show live equity, balance and P&amp;L here.
            </p>
            <Button variant="secondary" size="sm" onClick={refreshAccounts} disabled={refreshing}>
              {refreshing ? "Refreshing..." : "Refresh balances"}
            </Button>
          </div>
        </Card>
      ) : null}

      {loading && (
        <div className="space-y-6">
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            {Array.from({ length: 4 }).map((_, i) => (
              <Card key={i}>
                <Skeleton className="h-3 w-20" />
                <Skeleton className="mt-3 h-7 w-28" />
              </Card>
            ))}
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <Card className="lg:col-span-2"><Skeleton className="h-56 w-full" /></Card>
            <Card><Skeleton className="h-56 w-full" /></Card>
          </div>
        </div>
      )}
      {!loading && !error && perf && (
        <>
          <div>
            <h2 className="text-lg font-semibold">Strategy Performance</h2>
            <p className="text-sm text-text-secondary mt-1">
              Your portfolio balance is read directly from the connected broker.
              Win rate, trades and P&amp;L below are ORQEVA-recorded results.
            </p>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <StatCard
              label="Portfolio Balance"
              value={
                brokerTotals
                  ? money(brokerTotals.balance, brokerTotals.currency)
                  : `$${perf.portfolio_value.toLocaleString(undefined, { minimumFractionDigits: 2 })}`
              }
              change={brokerTotals ? "From connected broker" : "No broker connected — ORQEVA ledger"}
            />
            <StatCard label="Win Rate" value={`${perf.win_rate}%`} change={`${perf.wins}W / ${perf.losses}L`} />
            <StatCard label="Closed Trades" value={(perf.wins + perf.losses).toString()} />
            <StatCard
              label="Total P&L"
              value={`${perf.total_pnl >= 0 ? "+" : "-"}$${Math.abs(perf.total_pnl).toLocaleString(undefined, { minimumFractionDigits: 2 })}`}
              change={perf.max_drawdown < 0 ? `max DD -$${Math.abs(perf.max_drawdown).toLocaleString()}` : undefined}
            />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <Card className="lg:col-span-2">
              <CardHeader>
                <CardTitle>Equity Curve</CardTitle>
              </CardHeader>
              {perf.equity_curve.length > 0 ? (
                <LineChart
                  data={{
                    labels: perf.equity_curve.map((p) => p.label),
                    datasets: [{ label: "Equity", data: perf.equity_curve.map((p) => p.value), color: "#00D68F" }],
                  }}
                />
              ) : (
                <EmptyState title="No closed trades yet" description="The equity curve appears once your first trade closes." />
              )}
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>Allocation by Market</CardTitle>
              </CardHeader>
              {perf.allocation.length > 0 ? (
                <DonutChart
                  labels={perf.allocation.map((a) => a.market)}
                  data={perf.allocation.map((a) => a.value)}
                  colors={DONUT_COLORS}
                />
              ) : (
                <EmptyState title="No allocation data" description="Allocation by market shows after your first positions." />
              )}
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
