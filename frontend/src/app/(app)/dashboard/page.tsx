"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Card, CardHeader, CardTitle, StatCard } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/EmptyState";
import type { DashboardOverview } from "@/lib/types";

interface AccuracyResponse {
  overall: { closed_trades: number; win_rate: number; total_pnl: number };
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

function money(value: number, digits = 2): string {
  return `$${value.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

function signedMoney(value: number): string {
  return `${value >= 0 ? "+" : "-"}$${Math.abs(value).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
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

const shortcuts = [
  { href: "/portfolio", label: "Portfolio", hint: "Equity, positions and history" },
  { href: "/trading/automation", label: "Automation", hint: "Auto-trade settings and routing" },
  { href: "/exchanges", label: "Broker connections", hint: "MT5 and exchange credentials" },
];

export default function OverviewPage() {
  const { token } = useAuth();
  const [overview, setOverview] = useState<DashboardOverview | null>(null);
  const [accuracy, setAccuracy] = useState<AccuracyResponse | null>(null);
  const [trades, setTrades] = useState<AutoTradeEntry[]>([]);
  const [tradesLoaded, setTradesLoaded] = useState(false);

  useEffect(() => {
    if (!token) return;
    api<DashboardOverview>("/api/dashboard/overview", { token }).then(setOverview).catch(() => {});
    api<AccuracyResponse>("/api/signals/accuracy", { token }).then(setAccuracy).catch(() => {});
    api<{ entries: AutoTradeEntry[] }>("/api/auto-trade/log?limit=5", { token })
      .then((res) => setTrades(res.entries ?? []))
      .catch(() => {})
      .finally(() => setTradesLoaded(true));
  }, [token]);

  const pnl = overview?.total_pnl ?? 0;

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          label="Balance"
          value={overview ? money(overview.portfolio_value) : <Skeleton className="h-7 w-28" />}
          change={overview ? `${overview.open_trades} open trade${overview.open_trades === 1 ? "" : "s"}` : undefined}
        />
        <StatCard
          label="P&L"
          value={overview ? signedMoney(pnl) : <Skeleton className="h-7 w-24" />}
          change={overview && pnl !== 0 ? (pnl >= 0 ? "In profit" : "In drawdown") : undefined}
          changeTone={pnl >= 0 ? "up" : "down"}
        />
        <StatCard
          label="Win rate"
          value={overview ? `${overview.win_rate}%` : <Skeleton className="h-7 w-16" />}
          change={overview ? `${overview.active_signals} active signals` : undefined}
        />
        <StatCard
          label="Signal accuracy"
          value={accuracy ? `${accuracy.overall.win_rate}%` : <Skeleton className="h-7 w-16" />}
          change={accuracy ? `${accuracy.overall.closed_trades} closed trades` : undefined}
        />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Last 5 auto trades</CardTitle>
          <Link
            href="/trading/automation"
            className="text-xs text-text-muted transition-colors hover:text-text-primary"
          >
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
                        {t.route} route · {timeAgo(t.created_at)}
                        {t.reason ? ` · ${t.reason}` : ""}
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

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        {shortcuts.map((s) => (
          <Link
            key={s.href}
            href={s.href}
            className="rounded-xl border border-border bg-bg-secondary px-4 py-3 transition-colors hover:border-green/40 hover:bg-bg-hover"
          >
            <p className="text-sm font-medium text-text-primary">{s.label}</p>
            <p className="mt-0.5 text-xs text-text-muted">{s.hint}</p>
          </Link>
        ))}
      </div>
    </div>
  );
}
