# Market Radar

> **North Star:** Read **[DESIGN.md](DESIGN.md)** first. It is the authoritative high-level design — product philosophy, two-tier architecture, and hard boundaries. Future contributors and AI agents must follow it before changing this project.

Self-hosted monitor for stocks, ETFs, and crypto. Market Radar watches a watchlist you define and wakes a personal AI agent — for example a **Grok Bot** webhook routine — only when a symbol looks like an **emotional, overheated short-term rally**, or, when buy-side rules are enabled, a **rare capitulation-style panic drop**. The decision is a fixed set of rules. A scan uses **zero LLM tokens**.

It is meant to run on your own Ubuntu server. It is not a hosted web app, and it is not a trading system.

Market Radar grew out of MarketPulse. The FastAPI server, SQLite fallback, background scheduler, dark dashboard, and REST API are still here. Fixed price-target alerts are replaced by group thresholds, an overheat score, and token-saving gates.

## What it does

- Loads symbols and thresholds from `config.yaml` (`config.example.yaml` is the safe template).
- Pulls free daily bars and the latest quote from Yahoo Finance. No paid market-data key.
- Covers US symbols (`VOO`, `TSLA`), Canadian listings (`VFV.TO`), and crypto (`BTC-USD`, `ETH-USD`).
- Scores each symbol from 0 to 100 and fires a rally only on a strong one-day surge, or on a multi-day / near-high move that is also overbought or on high volume.
- Optional buy-side `panic_drop` rules fire only on a capitulation crash, or on a down day that is already a sharp 1-day / multi-day drop **and** oversold or on high volume **and** washed out versus the band, SMA, or recent high.
- Skips equity scans outside North American cash hours, suppresses repeat alerts, batches each side of a scan into its own webhook, and caps wakes per day.
- Shows the latest scans, scores, cooldown state, and webhook deliveries on a local dark dashboard.

## Architecture

Direction and boundaries: [DESIGN.md](DESIGN.md). Implementation map:

```mermaid
flowchart LR
  cfg[config.yaml] --> scan[Scan cycle]
  yahoo[Yahoo Finance chart API] --> scan
  scan --> engine[Overheat and panic rules]
  engine --> gates[Market hours, cooldown, daily cap]
  gates --> batch[JSON batch per side]
  batch --> hook[Grok Bot webhook]
  scan --> db[(SQLite)]
  db --> ui[Dashboard and REST API]
```

| Piece | Role |
| --- | --- |
| `app/indicators.py` | 1d / 5d / 10d change, consecutive up / down days, RSI(14), Bollinger bands, volume ratio, distance from prior highs |
| `app/detector.py` | Composite rally / panic triggers, `overheat_score`, and `panic_score` |
| `app/gates.py` | Session clock, per-side cooldown, step-up and step-down re-arm, daily cap, one batch per side |
| `app/webhook.py` | Payload, optional HMAC-SHA256, optional auth header, retries |
| `app/scanner.py` | One cycle: fetch, score, gate, deliver |
| `app/db.py` | SQLite by default, Postgres if `DATABASE_URL` is set |
| `app/main.py` | FastAPI dashboard and API |
| `app/cli.py` | `scan` and `test-webhook` |

## Quick start

Requires Python 3.12.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.yaml config.yaml
cp .env.example .env
# Edit config.yaml (symbols) and .env (webhook). Do not commit either file.
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`. The dashboard refreshes every 30 seconds.

Useful commands:

```bash
# One scan. Add --now to ignore market hours. Cooldown and the daily cap still apply.
python -m app.cli scan --now

# Print the webhook JSON and do not send it or arm cooldown.
python -m app.cli scan --now --dry-run

# POST a synthetic payload. This does not count toward the daily wake cap.
python -m app.cli test-webhook
python -m app.cli test-webhook --dry-run
```

If `config.yaml` is missing, the process falls back to `config.example.yaml` and logs a warning. Those symbols are examples, not a portfolio.

## Configuration

Copy `config.example.yaml` to `config.yaml`.

### Groups

Four presets ship in the example. Add any other group name; the engine does not special-case the preset names.

| Group | Session | 1-day surge | 5-day rally | 10-day rally |
| --- | --- | --- | --- | --- |
| `broad_etf` | Market hours | +1.8% | +3.5% | +6.0% |
| `growth_stock` | Market hours | +4.0% | +8.0% | +12.0% |
| `crypto` | 24/7 | +6.0% | +12.0% | +20.0% |
| `crypto_equity` | Market hours | +5.0% | +10.0% | +16.0% |

Each group also sets:

- `consecutive_up_days` (default 4)
- `rsi_14` (default 70)
- `volume_ratio_20d` (default 1.5, current volume versus the prior 20-session average)
- `pct_above_sma20` (how far price sits above the 20-day average)
- `near_52w_high_pct` and `near_20d_high_pct` (how close price is to the prior high)
- `market_hours_only`
- `panic_drop` (disabled in the example). See [When a panic-drop alert fires](#when-a-panic-drop-alert-fires).

`market_hours` defaults to `America/Toronto`, Monday–Friday, 09:30–16:00 inclusive. Exchange holidays are not modeled. A holiday scan usually sees an unchanged daily bar and stays quiet.

### When a rally alert fires

A symbol triggers when either of these is true:

1. **Single-day surge.** `pct_change_1d` is at or above the group threshold.
2. **Combination.** At least one extension rule and at least one confirmation rule.
   - Extension: 5-day rally, 10-day rally, consecutive up days, close at or above the upper Bollinger band, stretch above SMA(20), or price near the prior 20-day or 52-week high.
   - Confirmation: RSI(14) at or above the threshold, or volume at or above the volume ratio.

RSI alone, volume alone, or a multi-day gain alone does not fire. That is the noise filter.

`overheat_score` is a 0–100 weighted blend of the same inputs. The score is context for the agent and for the dashboard. The rules above are what actually fire. Weights are fixed so scores stay comparable; tune the per-group thresholds.

### When a panic-drop alert fires

Buy-side rules stay off until `panic_drop.enabled` is `true` for that group. They are stricter than the sell side because a cash reserve is small. A panic fires when either of these is true:

1. **Capitulation crash.** `pct_change_1d` is at or below `crash_1d`.
2. **Confirmed washout.** All of the following:
   - today is a down day (`pct_change_1d` < 0)
   - at least one drop rule: `pct_change_1d` ≤ `panic_drop.pct_change_1d`, or 5-day drop, or 10-day drop
   - at least one hard confirmation: RSI(14) at or below `rsi_14`, or volume at or above `volume_ratio_20d`
   - at least one washout tag: close at or below the lower Bollinger band, stretch below SMA(20) of at least `pct_below_sma20`, drawdown from the prior 20-day high of at least `drawdown_20d_pct`, or `consecutive_down_days`

A 1-day drop alone, RSI alone, volume alone, or a bounce day after a selloff does not fire.

| Group | 1-day drop | Crash day | 5-day drop | 10-day drop | RSI | Volume |
| --- | --- | --- | --- | --- | --- | --- |
| `broad_etf` | −2.5% | −4.0% | −5.5% | −8.0% | 30 | 1.6× |
| `growth_stock` | −6.5% | −10.0% | −11.0% | −16.0% | 28 | 1.8× |
| `crypto` | −8.5% | −12.0% | −15.0% | −22.0% | 26 | 1.8× |
| `crypto_equity` | −7.5% | −11.0% | −13.0% | −19.0% | 27 | 1.8× |

`panic_score` is a 0–100 weighted blend of the same inputs. Like `overheat_score`, it is context. The rules fire.

A replay of these example thresholds on Yahoo daily bars from January 2025 through December 2026, with the default 120-hour panic cooldown and 5% step-down, produced about **1.1 wake-days per month** across TSLA, GOOG, BTC-USD, ETH-USD, and VOO (27 wake dates in 24 months). Quiet months had zero. Stress months such as April 2025 and December 2026 had about four.

The 1-day change is the live price versus the previous session close taken from the daily bars. Yahoo's `chartPreviousClose` is the close before the requested window, so a one-year chart would otherwise look like a huge one-day move.

Distance from a high uses the highest high of the **previous** sessions, not including the current bar. A breakout above that high is a positive percent. `0` means price equals the prior high.

Bollinger bands use a 20-day SMA and population standard deviation, with a 2-sigma upper band.

### Token-saving gates

These are stored in SQLite (or Postgres):

- **Market hours.** Equity and ETF groups are not fetched outside the session. `Scan Now`, `POST /api/check-now`, and `python -m app.cli scan --now` bypass this gate only.
- **Cooldown and step-up.** After a successful rally alert, the same symbol stays quiet for `cooldown_hours` (default 24) unless price rises at least `step_up_pct` (default 3%) above the last rally-alerted price.
- **Panic cooldown and step-down.** After a successful panic alert, the same symbol stays quiet for `panic_cooldown_hours` (default 120) unless price falls at least `step_down_pct` (default 5%) below the last panic-alerted price. Rally and panic cooldowns are stored separately.
- **Cycle batching.** Every rally that clears the gates in one scan is one `emotional_rally_batch`. Every panic is one `panic_drop_batch`. A mixed cycle can send both, rally first.
- **Daily wake cap.** At most `max_wakes_per_day` successful rally or panic deliveries per local calendar day (default 5), shared by both sides. `0` means unlimited. Test webhooks do not count. A failed delivery does not count and does not start cooldown, so the next cycle can retry.

### Enable buy-side alerts on a live server

The committed example keeps panic rules off. On the machine that already runs Market Radar, edit the local `config.yaml` (never commit it) and add or update these keys:

```yaml
scan:
  panic_cooldown_hours: 120
  step_down_pct: 5.0
  max_wakes_per_day: 5   # shared rally + panic cap; leave as-is unless you want a different budget

groups:
  broad_etf:
    panic_drop:
      enabled: true
      pct_change_1d: -2.5
      crash_1d: -4.0
      pct_change_5d: -5.5
      pct_change_10d: -8.0
      consecutive_down_days: 4
      rsi_14: 30
      volume_ratio_20d: 1.6
      pct_below_sma20: 3.0
      drawdown_20d_pct: 6.0
  growth_stock:
    panic_drop:
      enabled: true
      pct_change_1d: -6.5
      crash_1d: -10.0
      pct_change_5d: -11.0
      pct_change_10d: -16.0
      consecutive_down_days: 5
      rsi_14: 28
      volume_ratio_20d: 1.8
      pct_below_sma20: 7.5
      drawdown_20d_pct: 12.0
  crypto:
    panic_drop:
      enabled: true
      pct_change_1d: -8.5
      crash_1d: -12.0
      pct_change_5d: -15.0
      pct_change_10d: -22.0
      consecutive_down_days: 5
      rsi_14: 26
      volume_ratio_20d: 1.8
      pct_below_sma20: 11.0
      drawdown_20d_pct: 16.0
```

If the live watchlist has a `crypto_equity` group, enable the matching block from `config.example.yaml` as well. Restart the service after saving `config.yaml`. No `.env` change is required: panic alerts use the same `WEBHOOK_URL`, auth header, and optional HMAC secret.

Update the Grok Bot routine so it also wakes on `event_type` `panic_drop_batch`, not only `emotional_rally_batch`. Ask it to check cash, cost basis, and news, and not to place an order unless you approve.

## Connect a Grok Bot webhook routine

Grok Bot accepts an HTTP POST on a routine webhook. A `200` means the routine accepted the request and started a run. It does not mean the run has finished; check the Bot chat.

1. In your chat with the Bot, ask for a routine that runs when its webhook fires. A useful instruction is: read the JSON body, and only then review the symbols in `signals`. If `event_type` is `emotional_rally_batch`, consider a take-profit. If it is `panic_drop_batch`, check cash, cost basis, and news before suggesting any buy. Ask it not to place orders unless you separately approve that.
2. You can narrow the trigger so a run starts only when `body.source` is `market-radar` and `body.event_type` is `emotional_rally_batch` or `panic_drop_batch`. The dashboard test button sends `webhook_test`, which that filter ignores.
3. Save the routine and leave it active.
4. Open the routine and find the **Webhook** section. On desktop, open the routine or right-click it and choose **Webhook**. Copy **POST to**, the key, and the full `Authorization: Bearer …` header.
5. Put those values in `.env`, not in `config.yaml`:

```bash
WEBHOOK_URL=https://paste-the-post-url-here
WEBHOOK_AUTH_HEADER=Authorization
WEBHOOK_AUTH_VALUE=Bearer paste-the-key-here
```

`WEBHOOK_AUTH_VALUE` is the full header value, including the word `Bearer`.

6. Restart Market Radar so it reloads `.env`.
7. Send a connectivity check:

```bash
python -m app.cli test-webhook
```

Or click **Test Webhook** on the dashboard. Confirm the Bot chat shows the run.

Optional HMAC signing, for your own receiver or an extra check:

```bash
WEBHOOK_SECRET=choose-a-long-random-string
WEBHOOK_SIGNATURE_HEADER=X-Webhook-Signature
```

Market Radar then sends `X-Webhook-Signature: sha256=<hex>` over the exact JSON body (sorted keys, compact separators). Grok Bot authorizes the call with the bearer header. The signature is additional.

Retries use exponential backoff (3 attempts by default) on network errors, HTTP 429, and HTTP 5xx. Other 4xx responses are not retried. Each attempt of one delivery reuses the same `alert_id`.

### Payload

```json
{
  "alert_id": "3f0c2c1e-6b7a-4c2e-9d1a-0b8f4c2a91aa",
  "timestamp": "2026-01-06T15:00:00+00:00",
  "source": "market-radar",
  "event_type": "emotional_rally_batch",
  "summary": "1 overheated symbol: TSLA +5.2% 1d (score 71)",
  "signals": [
    {
      "symbol": "TSLA",
      "group": "growth_stock",
      "price": 250.5,
      "currency": "USD",
      "pct_change_1d": 5.25,
      "pct_change_5d": 9.5,
      "pct_change_10d": 11.0,
      "consecutive_up_days": 4,
      "rsi_14": 74.2,
      "volume_ratio_20d": 1.8,
      "pct_from_52w_high": -0.4,
      "pct_from_20d_high": -0.2,
      "consecutive_down_days": 0,
      "overheat_score": 71.0,
      "panic_score": 0.0,
      "side": "rally",
      "triggered_rules": ["surge_1d", "overbought_rsi"]
    }
  ]
}
```

`event_type` is `emotional_rally_batch` for rallies, `panic_drop_batch` for panic drops, and `webhook_test` for the connectivity check. Each signal also carries `side` (`rally` or `panic`). Panic summaries use `panic_score`.

## Environment

| Variable | Default | Purpose |
| --- | --- | --- |
| `CONFIG_PATH` | `config.yaml`, else `config.example.yaml` | Watchlist and thresholds |
| `SQLITE_PATH` | `data/market-radar.db` | SQLite file when `DATABASE_URL` is empty |
| `DATABASE_URL` | empty | Optional Postgres URL |
| `CHECK_INTERVAL_SECONDS` | value in `config.yaml` (300) | Seconds between scans, minimum 15 |
| `ADMIN_API_KEY` | empty | If set, scan and test endpoints require `X-API-Key` |
| `WEBHOOK_URL` | empty | POST URL. Overrides `webhook.url` |
| `WEBHOOK_AUTH_HEADER` | empty | Optional header name, usually `Authorization` |
| `WEBHOOK_AUTH_VALUE` | empty | Optional header value, usually `Bearer …` |
| `WEBHOOK_SECRET` | empty | Optional HMAC secret |
| `WEBHOOK_SIGNATURE_HEADER` | `X-Webhook-Signature` | Signature header name |
| `PORT` | `8000` | Listen port |
| `DISABLE_SCHEDULER` | `0` | Set to `1` to serve the API without background scans |

Keep the dashboard on localhost, or set `ADMIN_API_KEY` and firewall the port. Anyone who can call `POST /api/check-now` can cause a webhook wake.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness, market session, wake count |
| `GET` | `/api/meta` | Runtime settings with secrets omitted |
| `GET` | `/api/overview` | Meta, groups, latest scans, cooldowns |
| `GET` | `/api/scans` | Latest snapshot per symbol |
| `GET` | `/api/groups` | Groups and thresholds from config |
| `GET` | `/api/cooldowns` | Last alerted price and time per symbol |
| `GET` | `/api/deliveries` | Recent webhook deliveries |
| `GET` | `/api/quote/{symbol}` | Live indicators for one Yahoo symbol |
| `POST` | `/api/check-now` | Scan now, ignoring market hours |
| `POST` | `/api/test-webhook` | Send a synthetic payload. Body: `{"dry_run": false, "as_rally": false}` |

```bash
curl -s http://127.0.0.1:8000/health
curl -s -X POST http://127.0.0.1:8000/api/check-now
curl -s -X POST http://127.0.0.1:8000/api/test-webhook -H "Content-Type: application/json" -d '{"dry_run":true}'
```

If `ADMIN_API_KEY` is set, add `-H "X-API-Key: …"` on the POST calls.

## Ubuntu with systemd

```bash
sudo useradd --system --home /opt/market-radar --shell /usr/sbin/nologin marketradar
sudo mkdir -p /opt/market-radar
sudo cp -a . /opt/market-radar/
cd /opt/market-radar
sudo -u marketradar python3 -m venv .venv
sudo -u marketradar .venv/bin/pip install -r requirements.txt
sudo -u marketradar cp config.example.yaml config.yaml
sudo -u marketradar cp .env.example .env
# Edit config.yaml and .env, then:
sudo cp deploy/market-radar.service /etc/systemd/system/market-radar.service
sudo systemctl daemon-reload
sudo systemctl enable --now market-radar
sudo systemctl status market-radar
```

The unit binds `127.0.0.1:8000`. Put a reverse proxy in front only if you also set `ADMIN_API_KEY`.

Logs: `journalctl -u market-radar -f`.

## Docker

Create `config.yaml` and `.env` first. Compose mounts `config.yaml`; if that path does not exist, Docker creates a directory instead of a file.

```bash
cp config.example.yaml config.yaml
cp .env.example .env
docker compose up --build -d
```

SQLite lives in the `radar-data` volume at `/app/data/market-radar.db`. The container listens on port 8000.

## Tests

Tests use fixture bars and a fake webhook. They do not call Yahoo Finance.

```bash
pip install -r requirements-dev.txt
pytest
```

The suite covers indicator math, composite rally and panic scoring, cooldown with step-up and step-down, cycle batching, the daily wake cap, market-hours gating, the webhook payload, and HMAC-SHA256 signing.

## Data and privacy

`config.example.yaml` and `.env.example` contain no account numbers, positions, or keys. `.gitignore` excludes `config.yaml`, `.env`, SQLite files, and logs. Do not commit those files.

Yahoo Finance is a public, unofficial chart endpoint. It can rate-limit or change shape. A failed symbol is recorded on the dashboard and does not stop the rest of the scan.

This software does not place orders and is not investment advice.
