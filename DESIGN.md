# DESIGN.md — North Star

**Read this file first.** It is the authoritative high-level design for Market Radar. Future contributors and AI agents must follow it before changing code, config, or docs. If a proposed change conflicts with this document, stop and ask the owner.

Setup steps live in [README.md](README.md). This file owns direction, not how-to.

---

## 1. North Star & Core Philosophy（核心理念）

**TL;DR:** 本地雷达 0 token 盯盘；只有真正过热或恐慌抛售才叫醒个人 AI；人做最终交易决定。抓情绪高点和情绪低点，不抓固定价位，也不按仓位比例再平衡。

Market Radar exists to help a human raise cash near short-term emotional highs, and to flag rare capitulation-style selloffs when a small cash reserve might be deployed. It is a **zero-token local radar** plus an **on-demand personal AI agent**.

### Zero-token local radar + on-demand personal AI agent

High-frequency market monitoring must cost **0 LLM tokens**. Scanning is deterministic Python on an always-on local server: fetch public bars, score overheat and panic, apply gates, and stay quiet.

A personal AI agent (such as Grok Bot) is woken via webhook **only** when a genuine emotional / overheated rally or a genuine panic-drop signal fires. Quiet markets, ordinary drift, and already-alerted symbols must not spend tokens.

### Emotional peaks, not fixed price targets

The sell-side goal is to catch short-term overheated, hype / FOMO-driven rallies — sharp one-day spikes, or multi-day runs such as a pre-holiday grind — so the human can consider taking profit at local highs.

Do **not** rebuild this as a static price-alert hub (`price_above`, `price_below`, or a hardcoded target). The previous MarketPulse model of fixed price targets is out of scope.

### Rare panic-drop alerts, not ordinary dips

The buy-side goal is the mirror of the rally engine: catch genuine emotional / capitulation-style selloffs in a watched symbol. The owner holds only a small cash reserve, so buy alerts must stay rare — on the order of a few wakes per month across the whole watchlist in normal markets, and more only when several names wash out together.

A panic alert is a prompt to look, not a buy order. After a wake, the personal agent checks true cost basis, remaining cash, and ~24h news. The human decides.

Do **not** turn the buy side into a dip-every-red-day scanner, a fixed `price_below` target, or an automatic scale-in.

### Price, valuation, P&L, and fundamentals — not target portfolio weights

Sell recommendations are judged from price action, valuation context, real cost basis / P&L, and whether the move is news-driven or rumor-driven. Buy recommendations are judged from the same facts plus remaining cash.

Never design sell or buy logic around rigid allocation percentages, target weights, or rebalancing ratios. This is not a portfolio optimizer.

### Human stays in the loop

The system surfaces high-signal decisions and prepares context. The human always makes the final trade decision and approval. The radar never places an order. The agent never places an order unless the human separately and explicitly approves that specific action.

---

## 2. Two-Tier Funnel Architecture（两层漏斗架构）

**TL;DR:** 第一层本地代码过滤噪音；第二层低频 AI 核对持仓与新闻；人批准后才交易。

```mermaid
flowchart TB
  subgraph L1["Layer 1 — Local Radar · 0 LLM tokens"]
    yahoo["Yahoo Finance<br/>US equities / ETFs, TSX .TO, crypto"]
    engine["Overheat + Panic Engine<br/>app/indicators.py + app/detector.py"]
    gates["SQLite Gates<br/>app/gates.py + app/db.py<br/>hours · cooldown · step-up / step-down · batch · daily cap"]
    hook["Batched Signed Webhook<br/>app/webhook.py"]
    yahoo --> engine --> gates --> hook
  end

  subgraph L2["Layer 2 — Personal AI Agent · low frequency"]
    pnl["Real brokerage cost / P&amp;L / cash check<br/>drop deep-underwater sells; size any buy to the cash reserve"]
    news["24h news filter<br/>hard fundamentals vs rumor / FOMO / panic"]
    call["Concise take-profit or buy-watch call"]
    pnl --> news --> call
  end

  human["Human final approval"]
  hook --> pnl
  call --> human
```

Layer 1 lives in this repository. Layer 2 lives in the personal agent (for example a Grok Bot webhook routine). Holdings, cost basis, and brokerage sessions stay with the agent and the human — never in this git repo.

### Division of labor

| Layer | Who | Frequency | Job |
| --- | --- | --- | --- |
| 1 | Local code | Every scan cycle (default 300s) | Detect overheat and panic-drop with fixed rules. Spend 0 tokens. Wake the agent only after gates. A mixed cycle may send one rally batch and one panic batch. |
| 2 | Personal AI agent | Only after a real wake | Check whether selling or buying even makes sense, separate news from hype or panic, send one short recommendation. |
| 3 | Human | After the agent's call | Approve, reject, or ignore. Execute the trade personally if they choose. |

### Layer 1 — Local code, 0 tokens

Implemented modules:

| Piece | File | Role |
| --- | --- | --- |
| Market data | `app/market.py` | Free Yahoo Finance chart API. US symbols, Canadian `.TO`, crypto pairs such as `BTC-USD`. |
| Indicators | `app/indicators.py` | 1d / 5d / 10d momentum, consecutive up / down days, RSI(14), Bollinger / SMA(20) stretch, volume ratio vs 20 sessions, proximity to prior 20-day and 52-week highs. |
| Overheat + panic engine | `app/detector.py` | Composite rally trigger + `overheat_score`, and composite panic trigger + `panic_score` (both 0–100). Score is context; rules fire. |
| Gates | `app/gates.py` | Market-hours clock, per-symbol per-side cooldown, step-up / step-down re-arm, daily wake cap, one batch per side per cycle. |
| Persistence | `app/db.py` | SQLite by default (`SQLITE_PATH`, default `data/market-radar.db`). Optional Postgres if `DATABASE_URL` is set. |
| Scan cycle | `app/scanner.py` | Fetch → score → gate → one webhook per side. |
| Webhook | `app/webhook.py` | Compact JSON batch, optional HMAC-SHA256, optional auth header, retries. |
| Dashboard / API | `app/main.py`, `app/static/index.html` | Local dark dashboard and REST API. |
| CLI | `app/cli.py` | `scan`, `scan --dry-run`, `test-webhook`. |
| Config templates | `config.example.yaml`, `.env.example` | Safe public templates. Real files are local only. |

**Market-hours gating.** Equity and ETF groups (`market_hours_only: true`) are not fetched outside the configured session. Default session: `America/Toronto`, Monday–Friday, 09:30–16:00. Crypto runs 24/7. `Scan Now` / `POST /api/check-now` / `python -m app.cli scan --now` bypass hours only.

**Asset-group sensitivity.** Presets in `config.example.yaml`:

- `broad_etf` — lower sensitivity
- `growth_stock` — higher-volatility single names
- `crypto` — widest bands, 24/7
- `crypto_equity` — crypto-linked stocks, cash session only, bands between growth and crypto

Groups are extensible. The engine does not special-case preset names. Tune **per-group thresholds**, not the fixed score weights.

**Deterministic overheat scoring.** Inputs: 1d / 5d / 10d momentum, consecutive up days, RSI(14), Bollinger / SMA stretch, volume ratio, proximity to highs. `overheat_score` is a fixed-weight 0–100 blend so scores stay comparable. The score does not fire the alert by itself.

**Composite trigger rules.** A rally fires when either:

1. **Single-day surge** — `pct_change_1d` at or above the group threshold, or
2. **Combination** — at least one extension rule **and** at least one confirmation rule.
   - Extension: 5-day rally, 10-day rally, consecutive up days, close at/above the upper Bollinger band, stretch above SMA(20), or price near the prior 20-day or 52-week high.
   - Confirmation: RSI(14) at/above threshold, or volume at/above the volume ratio.

RSI alone, volume alone, or a multi-day gain alone does **not** fire. That is the noise filter.

**Panic-drop scoring and trigger.** Buy-side rules ship **disabled**. When `panic_drop.enabled` is true for a group, a panic fires when either:

1. **Capitulation crash** — `pct_change_1d` at or below `crash_1d` (stricter than the ordinary 1-day drop), or
2. **Confirmed washout** — today is a down day, **and** at least one drop rule (`panic_1d`, `panic_5d`, `panic_10d`), **and** at least one hard confirmation (oversold RSI or volume spike), **and** at least one washout tag (close at/below the lower Bollinger band, stretch below SMA(20), drawdown from the prior 20-day high, or consecutive down days).

A 1-day drop alone, RSI alone, volume alone, a lower-band tag alone, or a bounce day after a selloff does **not** fire. `panic_score` is a fixed-weight 0–100 blend and does not fire the alert by itself.

These bars are intentionally stricter than the sell-side 1-day surge. Cash is scarce; ordinary red days are noise.

**SQLite gates after a trigger:**

- **Per-symbol, per-side cooldown** — rally default 24 hours; panic default `panic_cooldown_hours: 120`. A rally cooldown does not block a later panic on the same symbol, and the reverse is also true.
- **Step-up re-arm** — during rally cooldown, the same symbol may fire again only if price rises at least `step_up_pct` (default 3%) above the last rally-alerted price.
- **Step-down re-arm** — during panic cooldown, the same symbol may fire again only if price falls at least `step_down_pct` (default 5%) below the last panic-alerted price.
- **Single-cycle batching** — every rally that clears the gates in one scan is one `emotional_rally_batch`. Every panic that clears the gates is one `panic_drop_batch`. The agent can tell the sides apart from `event_type` and from each signal's `side`.
- **Daily wake cap** — default `max_wakes_per_day: 5` successful deliveries per local calendar day, shared by rally and panic. `0` means unlimited. Test webhooks do not count. A failed delivery does not count and does not start cooldown.

Webhook `event_type` is `emotional_rally_batch` for the sell side and `panic_drop_batch` for the buy side. Payload `source` is `market-radar`. Secrets belong in `.env` (`WEBHOOK_URL`, `WEBHOOK_AUTH_*`, optional `WEBHOOK_SECRET`), never in committed YAML.

### Layer 2 — Personal AI agent, low frequency

This repository does **not** implement brokerage access, cost-basis math, or news reading. After a wake, the personal agent must:

1. **Verify real holdings, cost basis, and cash.** On a rally wake, filter out deep-underwater bounces where selling makes no sense. On a panic wake, check remaining cash and whether adding even a small amount is reasonable. A local-high print on a position still far below cost is not a take-profit. A panic print with no cash left is not a buy.
2. **Check ~24h news.** Separate hard fundamentals / earnings from rumor, social hype, FOMO, and panic.
3. **Send one short actionable recommendation.** Price, P&L or cash context, why the move looks emotional or not, and a clear suggested action. No essay. No order placement.

The agent instruction should tell it to read the webhook JSON, review `signals` and `event_type`, and **not** place orders unless the human separately approves.

---

## 3. Hard Boundaries & Non-Goals（原则与边界）

**TL;DR:** 仓库保持通用、无私有持仓；不自动下单；不绑定付费行情。

### Privacy-first

This repository stays **100% generic**.

Never commit:

- real holdings or watchlists that reveal a personal portfolio
- brokerage accounts or account numbers
- cost basis or P&L
- `config.yaml`
- `.env`
- SQLite / Postgres state (`data/`, `*.db`, `*.sqlite*`)
- webhook URLs, bearer tokens, HMAC secrets, or API keys

Public templates only: `config.example.yaml` and `.env.example`. Example symbols (`VOO`, `VFV.TO`, `TSLA`, `AAPL`, `BTC-USD`, `ETH-USD`) are illustrations, not a portfolio.

`.gitignore` already excludes `config.yaml`, `.env`, SQLite files, `data/`, and logs. Keep it that way.

### No unattended auto-trading

This is not a day-trading bot. It never executes orders. It never talks to a broker. Human approval is mandatory for any trade.

Do not add order-routing, broker SDKs that can submit trades, or "auto-sell when score > N" paths.

### No paid market-data lock-in

The radar must run out of the box on free public Yahoo Finance feeds covering:

- US equities and ETFs
- Canadian TSX listings (`.TO`)
- crypto

Do not require a paid market-data key to boot or scan. Optional paid sources may be added later only as extras; the free path stays the default.

### Other non-goals

- Fixed price-target alerts as the product.
- Target-weight / rebalance engines.
- Hosted multi-tenant SaaS. This is a self-hosted local server.
- LLM calls inside the scan loop.
- Putting personal agent prompts, brokerage tokens, or holdings into this repo.

`panic_drop` is the buy-side path (`panic_drop_batch`). It ships **disabled** in `config.example.yaml`. Enable it only in the local `config.yaml`. It must stay rare: capitulation-style washouts, not ordinary dips.

---

## 4. Evolution Roadmap（演进方向）

**TL;DR:** 卖出雷达先跑稳；买入侧只报罕见恐慌抛售；再按实盘噪音调参。新闻预筛以后再说。

### Stage 1 — Sell-side radar

- Core overheat sell-signal radar (Layer 1, 0 tokens)
- Grok Bot webhook integration (batched, optionally signed)
- Local dark dashboard

### Stage 2 — Tuning

Calibrate with live noise vs signal:

- per-group thresholds (`broad_etf`, `growth_stock`, `crypto`, `crypto_equity`)
- cooldown hours, step-up percent, panic cooldown, step-down percent
- daily wake cap

Change thresholds in local `config.yaml`. Do not commit a personal tuned file. If example defaults should change for everyone, update `config.example.yaml` and say why.

### Stage 3 — Buy-side panic drops (implemented, opt-in)

- Rare `panic_drop` / capitulation alerts, distinct `panic_drop_batch` event
- Agent checks true cost, cash, and news; human decides
- Example config keeps `enabled: false` until the live file turns it on

A replay of the example thresholds on Yahoo daily bars from 2025-01 through 2026-12, with the 120-hour panic cooldown and 5% step-down, produced about **1.1 wake-days per month** across TSLA, GOOG, BTC-USD, ETH-USD, and VOO (27 wake dates in 24 months). Quiet months had zero wakes. Stress months such as 2025-04 and 2026-12 had about four. That is the intended rarity.

### Stage 4 — Optional future extensions

- **Optional local news pre-filter.** An inexpensive / free local or external LLM agent pre-screens news before waking the main personal agent, to save even more tokens. The scan loop itself still stays 0-token.

---

## Change checklist for future agents

Before opening a PR, confirm:

1. Scan path still uses **0 LLM tokens**.
2. Alerts still mean **emotional overheat** or **capitulation panic**, not a fixed price or a target weight.
3. Wake path is still **gated, batched, and capped**. Buy-side alerts stay rare.
4. No holdings, accounts, cost basis, `config.yaml`, `.env`, or DB files are in the diff.
5. No order execution was added.
6. Free Yahoo Finance still works with no paid key.
7. README still points here as the North Star.
