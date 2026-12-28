# DESIGN.md — North Star

**Read this file first.** It is the authoritative high-level design for Market Radar. Future contributors and AI agents must follow it before changing code, config, or docs. If a proposed change conflicts with this document, stop and ask the owner.

Setup steps live in [README.md](README.md). This file owns direction, not how-to.

---

## 1. North Star & Core Philosophy（核心理念）

**TL;DR:** 本地雷达 0 token 盯盘；只有真正过热才叫醒个人 AI；人做最终交易决定。抓情绪高点，不抓固定价位，也不按仓位比例再平衡。

Market Radar exists to help a human raise cash near short-term emotional highs. It is a **zero-token local radar** plus an **on-demand personal AI agent**.

### Zero-token local radar + on-demand personal AI agent

High-frequency market monitoring must cost **0 LLM tokens**. Scanning is deterministic Python on an always-on local server: fetch public bars, score overheat, apply gates, and stay quiet.

A personal AI agent (such as Grok Bot) is woken via webhook **only** when a genuine emotional / overheated signal fires. Quiet markets, ordinary drift, and already-alerted symbols must not spend tokens.

### Emotional peaks, not fixed price targets

The goal is to catch short-term overheated, hype / FOMO-driven rallies — sharp one-day spikes, or multi-day runs such as a pre-holiday grind — so the human can consider taking profit at local highs.

Do **not** rebuild this as a static price-alert hub (`price_above`, `price_below`, or a hardcoded target). The previous MarketPulse model of fixed price targets is out of scope.

### Price, valuation, P&L, and fundamentals — not target portfolio weights

Sell recommendations are judged from price action, valuation context, real cost basis / P&L, and whether the move is news-driven or rumor-driven.

Never design sell logic around rigid allocation percentages, target weights, or rebalancing ratios. This is not a portfolio optimizer.

### Human stays in the loop

The system surfaces high-signal decisions and prepares context. The human always makes the final trade decision and approval. The radar never places an order. The agent never places an order unless the human separately and explicitly approves that specific action.

---

## 2. Two-Tier Funnel Architecture（两层漏斗架构）

**TL;DR:** 第一层本地代码过滤噪音；第二层低频 AI 核对持仓与新闻；人批准后才交易。

```mermaid
flowchart TB
  subgraph L1["Layer 1 — Local Radar · 0 LLM tokens"]
    yahoo["Yahoo Finance<br/>US equities / ETFs, TSX .TO, crypto"]
    engine["Overheat Engine<br/>app/indicators.py + app/detector.py"]
    gates["SQLite Gates<br/>app/gates.py + app/db.py<br/>hours · cooldown · step-up · batch · daily cap"]
    hook["Batched Signed Webhook<br/>app/webhook.py"]
    yahoo --> engine --> gates --> hook
  end

  subgraph L2["Layer 2 — Personal AI Agent · low frequency"]
    pnl["Real brokerage cost / P&amp;L check<br/>drop deep-underwater bounces"]
    news["24h news filter<br/>hard fundamentals vs rumor / FOMO"]
    call["Concise take-profit call"]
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
| 1 | Local code | Every scan cycle (default 300s) | Detect overheat with fixed rules. Spend 0 tokens. Wake the agent at most once per cycle, and only after gates. |
| 2 | Personal AI agent | Only after a real wake | Check whether selling even makes sense, separate news from hype, send one short recommendation. |
| 3 | Human | After the agent's call | Approve, reject, or ignore. Execute the trade personally if they choose. |

### Layer 1 — Local code, 0 tokens

Implemented modules:

| Piece | File | Role |
| --- | --- | --- |
| Market data | `app/market.py` | Free Yahoo Finance chart API. US symbols, Canadian `.TO`, crypto pairs such as `BTC-USD`. |
| Indicators | `app/indicators.py` | 1d / 5d / 10d momentum, consecutive up days, RSI(14), Bollinger / SMA(20) stretch, volume ratio vs 20 sessions, proximity to prior 20-day and 52-week highs. |
| Overheat engine | `app/detector.py` | Composite trigger + `overheat_score` (0–100). Score is context; rules fire. |
| Gates | `app/gates.py` | Market-hours clock, per-symbol cooldown, step-up re-arm, daily wake cap, one batch per cycle. |
| Persistence | `app/db.py` | SQLite by default (`SQLITE_PATH`, default `data/market-radar.db`). Optional Postgres if `DATABASE_URL` is set. |
| Scan cycle | `app/scanner.py` | Fetch → score → gate → one webhook. |
| Webhook | `app/webhook.py` | Compact JSON batch, optional HMAC-SHA256, optional auth header, retries. |
| Dashboard / API | `app/main.py`, `app/static/index.html` | Local dark dashboard and REST API. |
| CLI | `app/cli.py` | `scan`, `scan --dry-run`, `test-webhook`. |
| Config templates | `config.example.yaml`, `.env.example` | Safe public templates. Real files are local only. |

**Market-hours gating.** Equity and ETF groups (`market_hours_only: true`) are not fetched outside the configured session. Default session: `America/Toronto`, Monday–Friday, 09:30–16:00. Crypto runs 24/7. `Scan Now` / `POST /api/check-now` / `python -m app.cli scan --now` bypass hours only.

**Asset-group sensitivity.** Presets in `config.example.yaml`:

- `broad_etf` — lower sensitivity
- `growth_stock` — higher-volatility single names
- `crypto` — widest bands, 24/7

Groups are extensible. The engine does not special-case preset names. Tune **per-group thresholds**, not the fixed score weights.

**Deterministic overheat scoring.** Inputs: 1d / 5d / 10d momentum, consecutive up days, RSI(14), Bollinger / SMA stretch, volume ratio, proximity to highs. `overheat_score` is a fixed-weight 0–100 blend so scores stay comparable. The score does not fire the alert by itself.

**Composite trigger rules.** A rally fires when either:

1. **Single-day surge** — `pct_change_1d` at or above the group threshold, or
2. **Combination** — at least one extension rule **and** at least one confirmation rule.
   - Extension: 5-day rally, 10-day rally, consecutive up days, close at/above the upper Bollinger band, stretch above SMA(20), or price near the prior 20-day or 52-week high.
   - Confirmation: RSI(14) at/above threshold, or volume at/above the volume ratio.

RSI alone, volume alone, or a multi-day gain alone does **not** fire. That is the noise filter.

**SQLite gates after a trigger:**

- **Per-symbol cooldown** — default 24 hours after a successful alert.
- **Step-up re-arm** — during cooldown, the same symbol may fire again only if price rises at least `step_up_pct` (default 3%) above the last alerted price.
- **Single-cycle batching** — every symbol that clears the gates in one scan is one webhook. The agent wakes once.
- **Daily wake cap** — default `max_wakes_per_day: 5` successful deliveries per local calendar day. `0` means unlimited. Test webhooks do not count. A failed delivery does not count and does not start cooldown.

Webhook `event_type` for the primary path is `emotional_rally_batch`. Payload `source` is `market-radar`. Secrets belong in `.env` (`WEBHOOK_URL`, `WEBHOOK_AUTH_*`, optional `WEBHOOK_SECRET`), never in committed YAML.

### Layer 2 — Personal AI agent, low frequency

This repository does **not** implement brokerage access, cost-basis math, or news reading. After a wake, the personal agent must:

1. **Verify real holdings and cost basis.** Filter out deep-underwater bounces where selling makes no sense. A local-high print on a position still far below cost is not a take-profit.
2. **Check ~24h news.** Separate hard fundamentals / earnings from rumor, social hype, and FOMO.
3. **Send one short actionable recommendation.** Price, P&L context, why the move looks emotional or not, and a clear suggested action. No essay. No order placement.

The agent instruction should tell it to read the webhook JSON, review `signals`, and **not** place orders unless the human separately approves.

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

`panic_drop` exists in config as an **optional, disabled-by-default** reverse path (`panic_drop_batch`). It is not the Stage 1 product. Leave it off unless the owner explicitly asks to pursue Stage 3 dip-buying alerts.

---

## 4. Evolution Roadmap（演进方向）

**TL;DR:** 先把卖出雷达跑稳，再按实盘噪音调参；新闻预筛和抄底提醒以后再说。

Keep later stages lightweight until they are needed. Do not build Stage 3 while Stage 1 is still noisy.

### Stage 1 — Current

- Core overheat sell-signal radar (Layer 1, 0 tokens)
- Grok Bot webhook integration (batched, optionally signed)
- Local dark dashboard

### Stage 2 — Tuning

Calibrate with live noise vs signal:

- per-group thresholds (`broad_etf`, `growth_stock`, `crypto`)
- cooldown hours and step-up percent
- daily wake cap

Change thresholds in local `config.yaml`. Do not commit a personal tuned file. If example defaults should change for everyone, update `config.example.yaml` and say why.

### Stage 3 — Optional future extensions

Only after Stage 2 is calm:

- **Optional local news pre-filter.** An inexpensive / free local or external LLM agent pre-screens news before waking the main personal agent, to save even more tokens. The scan loop itself still stays 0-token.
- **Optional reverse-direction rules.** `panic_drop` / oversold dip-buying alerts. The config hooks already exist and ship disabled.

---

## Change checklist for future agents

Before opening a PR, confirm:

1. Scan path still uses **0 LLM tokens**.
2. Alerts still mean **emotional overheat**, not a fixed price or a target weight.
3. Wake path is still **gated, batched, and capped**.
4. No holdings, accounts, cost basis, `config.yaml`, `.env`, or DB files are in the diff.
5. No order execution was added.
6. Free Yahoo Finance still works with no paid key.
7. README still points here as the North Star.
