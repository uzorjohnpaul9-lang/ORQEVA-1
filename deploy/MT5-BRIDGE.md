# Exness live routing - MT5 bridge runbook

Exness has no public REST/FIX API. Orders can only be placed by a MetaTrader 5
terminal, and the `MetaTrader5` Python package only works on Windows next to a
running terminal. The backend on Railway cannot run that, so live Exness orders
go through a small bridge service on an always-on Windows VPS:

```
Railway backend (exness adapter)
        |  HTTPS + X-Bridge-Token
        v
Cloudflare Tunnel -> 127.0.0.1:8100 (bridge/mt5_bridge.py)
        |  MetaTrader5 Python API
        v
Exness MT5 terminal -> Exness servers
```

The bridge holds no credentials: each request carries the user's MT5 login,
server and password, which the backend stores encrypted in
`exchange_connections` like every other venue.

## 1. Windows VPS prerequisites

- Windows Server 2019+ or Windows 10/11 VPS that stays on 24/7.
- Exness MetaTrader 5 terminal installed and logged into the account once.
- In MT5: **Tools -> Options -> Expert Advisors -> Allow algorithmic trading**
  enabled. Keep the terminal running (you may minimise it, but do not log out).
- Python 3.11 **64-bit** (the MT5 package ships 64-bit wheels only).

## 2. Install the bridge

```bat
cd C:\orqeva
python -m venv .venv
.venv\Scripts\activate
pip install -r bridge\requirements.txt
```

Set the environment (Machine-level or in the shell that runs the bridge):

| Variable | Required | Meaning |
|---|---|---|
| `MT5_BRIDGE_TOKEN` | yes | Shared secret; must match Railway's `EXNESS_BRIDGE_TOKEN`. |
| `MT5_TERMINAL_PATH` | no | `terminal64.exe` path when MT5 is not found automatically. |
| `MT5_SYMBOL_SUFFIX` | no | Broker suffix, default `m` (`EURUSD` -> `EURUSDm`). |
| `MT5_DEFAULT_SERVER` | no | Fallback server when a connection is stored as a bare login. |
| `MT5_MAGIC` | no | Magic number on ORQEVA orders, default `20261021`. |
| `MT5_DEVIATION` | no | Max slippage in points, default `20`. |
| `MT5_INIT_TIMEOUT_MS` | no | Login timeout, default `30000`. |

Start it:

```bat
set MT5_BRIDGE_TOKEN=<long-random-secret>
bridge\run_bridge.bat
```

Check locally: `curl http://127.0.0.1:8100/health` ->
`{"status":"ok","mt5_available":true}`.

## 3. Expose it to Railway

The bridge must not listen on a public interface. Use a Cloudflare Tunnel (the
same pattern as `LOCAL-RUN.md`). A quick tunnel is fine for development but
prints a **new** `https://<random>.trycloudflare.com` URL every time
`cloudflared` starts:

```bat
cloudflared tunnel --url http://127.0.0.1:8100
```

Read the URL from that console, or from the redirected log
(`logs\cloudflared.err.log`) when running it as a background process. Then set
these on the Railway backend service and redeploy:

```
EXNESS_BRIDGE_URL=https://<tunnel-hostname>
EXNESS_BRIDGE_TOKEN=<same secret as MT5_BRIDGE_TOKEN>
```

Optional: `EXNESS_MT5_SERVER` if you want bare-login credentials to default to
one server.

### Keep-alive + URL sync (recommended for quick tunnels)

`deploy/bridge-stack.ps1` starts MT5, the uvicorn bridge and cloudflared if they
are missing, watches them, reads the current tunnel URL, and updates Railway
(and redeploys) only when that URL changes:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\bridge-stack.ps1
```

Install it to start at logon so it survives reboots:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install-bridge-task.ps1 -StartNow
```

The installer registers a per-user Scheduled Task. If Task Scheduler is locked
down (common on managed machines), it falls back to a hidden `.vbs` launcher in
the user's Startup folder.

The watchdog writes `logs\bridge-watchdog.log` and `logs\bridge-stack.json`.
It needs the user-level `MT5_BRIDGE_TOKEN` and the Railway CLI login, which is
why it runs in the user session rather than as a Windows service.

For a URL that never changes, use a **named** tunnel with a domain in your
Cloudflare account (for example `mt5.example.com`) and set
`EXNESS_BRIDGE_URL` once. The current account has no Cloudflare zones, so a
named tunnel needs a domain added first. Without one, the watchdog is the free
alternative.

## 4. Connect an account

Dashboard -> **Exchanges** -> **Exness**:

- **MT5 account**: the numeric Exness account, e.g. `12345678`
- **MT5 server**: from the MT5 login window, e.g. `Exness-MT5Real8`
- **MT5 password**: the trading password (not the investor password)
- **Paper trading mode**: ON for a demo MT5 account; OFF for a real account.
  The adapter refuses to activate a REAL account while paper mode is on.

The dashboard sends the account as `ACCOUNT|SERVER`; API clients may do the
same and leave the server field empty.

## 5. Auto-trade behaviour

- Route **live** + Exness connection => orders are sent to the MT5 account.
- Route **paper** (or a plan below the live-routing tier) => orders stay in the
  ORQEVA paper ledger; Exness is never contacted.
- The Automation page can connect MT5 inline. The optional symbol allowlist is
  enforced before sizing: an empty list means every pair in the enabled
  markets; otherwise only the configured pairs are auto-traded.
- The scheduler stores equity, balance, unrealized P&L and open-position counts
  in `broker_account_snapshots` on each scan tick (default every 15 minutes; a
  connection is re-read at most once per `ACCOUNT_SNAPSHOT_INTERVAL_SECONDS`)
  and is capped per tick so the shared bridge is not monopolised. The Portfolio
  page shows the latest snapshot per connection plus the account equity curve.
  `POST /api/portfolio/accounts/refresh` forces a fresh read.
- Order size is converted from ORQEVA base-asset units into MT5 lots using the
  symbol's `trade_contract_size`, floored to `volume_step`. If normal sizing is
  below the broker minimum and the signal has a stop, the backend asks the
  bridge's `/size` endpoint for minimum-lot sizing. Min-lot mode uses only the
  broker's `volume_min` (never upsizing above it), tightens the stop toward
  entry so the loss at the stop fits `min_lot_risk_pct`% of equity, and skips
  with a clear reason if that would violate the broker's minimum stop distance
  or free margin. It enforces one open position at a time and the user's daily
  loss/trade limits, and bypasses platform notional percentages, which assume a
  much larger account.
- Stop-loss and take-profit are attached in the same `order_send` request, so
  protection exists at the broker even if the backend goes down.
- Closing a live trade closes the MT5 position **by ticket** (magic number
  filtered). On hedging accounts this avoids leaving an offsetting duplicate
  position behind.

## 5b. Manual close

`scripts/manual_close.py` closes a live trade at the broker and records the
actual fill (the bridge now returns `close_price`). Run it with the backend's
production environment so the encrypted credentials decrypt:

```powershell
railway run --service ORQEVA-1 -- python scripts/manual_close.py <trade_id>
```

Add `--dry-run` to check the trade/connection without sending an order, or
`--exit-price` when the broker position is already gone and no fill can be read.
The local trade is only marked closed after the broker confirms the close.

## 6. Troubleshooting

| Bridge message | Meaning / fix |
|---|---|
| `MT5 login failed [10004]` | Wrong account, password or server, or the terminal is logged out. |
| `MT5 is not installed` | Install `bridge/requirements.txt` with 64-bit Python on Windows. |
| `<SYMBOL> is not available` | Wrong suffix: check the exact name in MT5 Market Watch, set `MT5_SYMBOL_SUFFIX`. |
| `no live quote ... market open` | Market closed / no tick yet; retry during the session. |
| `calculated volume ... below the broker minimum` | Normal risk sizing is below `volume_min`. Update the bridge so `/size` can use minimum-lot mode. |
| `MT5 rejected order [10030]` | Filling-mode mismatch; the bridge retries IOC/FOK/RETURN automatically. |
| `invalid bridge token` | `MT5_BRIDGE_TOKEN` and Railway `EXNESS_BRIDGE_TOKEN` differ. |
| `stop-loss is inside the broker's minimum stop distance` | Widen the signal stop; Exness requires a minimum distance. |

## Operational notes

- One MT5 terminal can be logged into one account at a time. The bridge
  serialises requests and logs in per call, so concurrent users queue behind a
  single lock; expect 1-3 s per order while the market is open.
- **Multi-user capacity:** the current phase uses one shared bridge. Every
  order, close, validation and account snapshot logs in and out under that
  single lock, so throughput is bounded and one slow broker call delays the
  queue. This is suitable for a small number of live accounts. For scale or
  stronger isolation, run one bridge + MT5 terminal + tunnel per broker account
  (or a pool keyed by login/server) and route each `exchange_connections` row to
  its own bridge URL. Keep `ACCOUNT_SNAPSHOT_MAX_PER_TICK` and the scheduler
  cadence in mind as the number of connected accounts grows.
- The VPS must stay online. If the bridge is down, live orders are skipped
  (`could not read live account equity`) and the scheduler alerts the affected
  user in-app / on Telegram when the bridge goes down and when it recovers.
  `/api/health` exposes a `broker_bridge` summary, and the Auto-Trade page shows
  an offline banner.
- Investor (read-only) passwords validate but cannot trade: use the trading
  password.
- The bridge is intentionally not part of the Docker/Railway image: it needs
  Windows, a GUI-less but running MT5 terminal, and broker network access.
