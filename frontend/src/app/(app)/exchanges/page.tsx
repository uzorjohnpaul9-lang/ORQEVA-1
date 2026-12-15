"use client";

import { useCallback, useEffect, useState } from "react";
import { Card, CardHeader, CardTitle } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Stagger, StaggerItem } from "@/components/motion/Reveal";
import type { BrokerAccountsOverview } from "@/lib/types";

interface ExchangeConn {
  id: string;
  exchange: string;
  display_name?: string;
  markets?: string[];
  is_paper: boolean;
  is_active: boolean;
  key_masked: string;
  connected_at: string;
  last_checked: string | null;
}

interface AdapterMeta {
  name: string;
  display_name: string;
  markets: string[];
  needs_secret: boolean;
  key_label?: string;
  key_hint?: string | null;
  secret_label?: string;
  needs_server?: boolean;
  server_label?: string;
  server_hint?: string | null;
}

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

export default function ExchangesPage() {
  const { token } = useAuth();
  const [conns, setConns] = useState<ExchangeConn[] | null>(null);
  const [accounts, setAccounts] = useState<BrokerAccountsOverview | null>(null);
  const [adapters, setAdapters] = useState<AdapterMeta[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // connect form
  const [showForm, setShowForm] = useState(false);
  const [exchange, setExchange] = useState("alpaca");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [server, setServer] = useState("");
  const [isPaper, setIsPaper] = useState(true);
  const [busy, setBusy] = useState(false);
  const [testingId, setTestingId] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    if (!token) return;
    try {
      const [list, accountOverview] = await Promise.all([
        api<ExchangeConn[]>("/api/exchanges", { token }),
        api<BrokerAccountsOverview>("/api/portfolio/accounts", { token }).catch(() => null),
      ]);
      setConns(list);
      setAccounts(accountOverview);
      setError(null);
    } catch {
      setError("Could not load exchange connections");
    }
  }, [token]);

  useEffect(() => {
    if (!token) return;
    refresh();
    api<AdapterMeta[]>("/api/exchanges/meta", { token })
      .then((list) => {
        setAdapters(list);
        if (list.length && !list.some((a) => a.name === "alpaca")) {
          setExchange(list[0].name);
        }
      })
      .catch(() => {});
  }, [token, refresh]);

  async function connect(e: React.FormEvent) {
    e.preventDefault();
    if (!token) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const selected = adapters.find((a) => a.name === exchange);
      const credential = selected?.needs_server ? `${apiKey}|${server}` : apiKey;
      await api("/api/exchanges/connect", {
        method: "POST",
        token,
        body: JSON.stringify({ exchange, api_key: credential, api_secret: apiSecret, is_paper: isPaper }),
      });
      setNotice("Connected. Run Test to validate credentials.");
      setShowForm(false);
      setApiKey("");
      setApiSecret("");
      setServer("");
      await refresh();
      api<BrokerAccountsOverview>("/api/portfolio/accounts/refresh", {
        method: "POST",
        token,
      }).then(setAccounts).catch(() => {});
    } catch (err) {
      setError(err instanceof Error ? err.message : "Connect failed");
    } finally {
      setBusy(false);
    }
  }

  async function disconnect(id: string) {
    if (!token) return;
    setError(null);
    try {
      await api(`/api/exchanges/${id}`, { method: "DELETE", token });
      setNotice("Disconnected");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Disconnect failed");
    }
  }

  async function testConn(id: string) {
    if (!token) return;
    setTestingId(id);
    setError(null);
    try {
      const res = await api<{ ok: boolean; detail: string }>(`/api/exchanges/${id}/test`, { method: "POST", token, timeoutMs: 90000 });
      setNotice(res.ok ? `Connection OK: ${res.detail}` : `Test failed: ${res.detail}`);
      await refresh();
      if (res.ok) {
        api<BrokerAccountsOverview>("/api/portfolio/accounts/refresh", {
          method: "POST",
          token,
        }).then(setAccounts).catch(() => {});
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Test failed");
    } finally {
      setTestingId(null);
    }
  }

  const connectedExchanges = new Set((conns ?? []).map((c) => c.exchange));
  const selected = adapters.find((a) => a.name === exchange);

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-bold">Exchange Connections</h1>
        {!showForm && (
          <Button onClick={() => setShowForm(true)} disabled={connectedExchanges.size >= adapters.length}>
            + Connect Exchange
          </Button>
        )}
      </div>

      {error && <p className="text-sm text-red">{error}</p>}
      {notice && <p className="text-sm text-green">{notice}</p>}

      {showForm && (
        <Card>
          <CardHeader><CardTitle>New Connection</CardTitle></CardHeader>
          <form onSubmit={connect} className="space-y-4 max-w-md">
            <Select
              label="Exchange"
              value={exchange}
              onChange={(e) => { setExchange(e.target.value); setServer(""); }}
              options={adapters
                .filter((a) => !connectedExchanges.has(a.name))
                .map((a) => ({ value: a.name, label: `${a.display_name} (${a.markets.join("/")})` }))}
              required
            />
            <Input
              label={selected?.key_label ?? "API Key"}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              minLength={selected?.needs_secret === false || selected?.needs_server ? 1 : 10}
              required
            />
            {selected?.key_hint && <p className="text-xs text-text-muted -mt-2">{selected.key_hint}</p>}
            {selected?.needs_server && (
              <>
                <Input
                  label={selected.server_label ?? "Server"}
                  value={server}
                  onChange={(e) => setServer(e.target.value)}
                  required
                />
                {selected.server_hint && <p className="text-xs text-text-muted -mt-2">{selected.server_hint}</p>}
              </>
            )}
            {selected?.needs_secret !== false && (
              <Input
                label={selected?.secret_label ?? "API Secret"}
                type="password"
                value={apiSecret}
                onChange={(e) => setApiSecret(e.target.value)}
                required
              />
            )}
            <label className="flex items-center gap-2 text-sm text-text-secondary">
              <input type="checkbox" checked={isPaper} onChange={(e) => setIsPaper(e.target.checked)} />
              Paper trading mode
            </label>
            {selected?.needs_server && (
              <p className="text-xs text-text-muted -mt-2">
                MT5: keep this on for a demo account; turn it off to connect a real one.
              </p>
            )}
            {selected?.name === "ibkr" && (
              <p className="text-xs text-text-muted -mt-2">
                IBKR: enter the operator-managed account id. No IBKR password is stored in ORQEVA.
              </p>
            )}
            {selected?.name === "bybit" && (
              <p className="text-xs text-text-muted -mt-2">
                Bybit: use a Demo Trading API key with Paper mode on; use a live key with it off.
              </p>
            )}
            <div className="flex gap-2">
              <Button type="submit" disabled={busy} className="flex-1">
                {busy ? "Connecting..." : "Save Connection"}
              </Button>
              <Button type="button" variant="secondary" onClick={() => setShowForm(false)}>Cancel</Button>
            </div>
            <p className="text-xs text-text-muted">Keys are encrypted at rest by the credential vault and never shown in full.</p>
          </form>
        </Card>
      )}

      {conns === null ? (
        <p className="text-sm text-text-muted">Loading connections...</p>
      ) : conns.length === 0 ? (
        <Card>
          <p className="text-sm text-text-muted py-8 text-center">
            No exchanges connected yet. Connect a broker to trade.
          </p>
        </Card>
      ) : (
        <Stagger className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {conns.map((conn) => {
            const adapter = adapters.find((a) => a.name === conn.exchange);
            const snapshot = accounts?.accounts.find((a) => a.connection_id === conn.id);
            const label = conn.display_name ?? adapter?.display_name ?? (conn.exchange as string).charAt(0).toUpperCase() + (conn.exchange as string).slice(1);
            const type = (adapter?.markets ?? []).join("/") || "-";
            return (
              <StaggerItem key={conn.id}>
              <Card>
                <div className="flex items-start justify-between mb-4">
                  <div>
                    <h3 className="font-semibold text-lg">{label}</h3>
                    <p className="text-sm text-text-secondary">{type}</p>
                  </div>
                  <Badge variant={conn.is_active ? "green" : conn.last_checked ? "red" : "yellow"} dot>
                    {conn.is_active ? "validated" : conn.last_checked ? "failed" : "untested"}
                  </Badge>
                </div>

                <div className="space-y-3 text-sm">
                  <div className="flex justify-between">
                    <span className="text-text-muted">Mode</span>
                    <span>{conn.is_paper ? "Paper Trading" : "Live Trading"}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-text-muted">API Key</span>
                    <span className="font-mono">{conn.key_masked}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-text-muted">Last checked</span>
                    <span>{conn.last_checked ? new Date(conn.last_checked).toLocaleString() : "never"}</span>
                  </div>
                  {snapshot && (
                    <>
                      <div className="flex justify-between">
                        <span className="text-text-muted">Equity / Balance</span>
                        <span className="font-mono">
                          {snapshot.equity === null ? "-" : formatAmount(snapshot.equity, snapshot.currency)}
                          {" / "}
                          {snapshot.balance === null ? "-" : formatAmount(snapshot.balance, snapshot.currency)}
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-text-muted">Unrealized P&L</span>
                        <span className={`font-mono ${(snapshot.unrealized_pl ?? 0) >= 0 ? "text-green" : "text-red"}`}>
                          {snapshot.unrealized_pl === null
                            ? "-"
                            : `${snapshot.unrealized_pl >= 0 ? "+" : "-"}${formatAmount(Math.abs(snapshot.unrealized_pl), snapshot.currency)}`}
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-text-muted">Snapshot</span>
                        <span className={snapshot.is_stale ? "text-yellow" : ""}>
                          {new Date(snapshot.captured_at).toLocaleString()}
                        </span>
                      </div>
                    </>
                  )}
                </div>

                <div className="mt-4 flex gap-2">
                  <Button variant="secondary" size="sm" className="flex-1" onClick={() => testConn(conn.id)} disabled={testingId === conn.id}>
                    {testingId === conn.id ? "Testing..." : "Test"}
                  </Button>
                  <Button variant="danger" size="sm" onClick={() => disconnect(conn.id)}>Disconnect</Button>
                </div>
              </Card>
              </StaggerItem>
            );
          })}
        </Stagger>
      )}
    </div>
  );
}
