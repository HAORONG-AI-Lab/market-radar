from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from app import db
from app.config import GroupConfig, RadarConfig, load_radar_config, resolve_webhook
from app.detector import evaluate
from app.gates import (
    CooldownState,
    batch_signals,
    cooldown_decision,
    local_day_bounds,
    market_is_open,
    panic_cooldown_decision,
    wake_allowed,
)
from app.indicators import indicators_from_series
from app.market import fetch_price_series
from app.models import PriceSeries, Signal, Verdict
from app.webhook import DeliveryResult, WebhookSettings, build_payload, send_webhook

logger = logging.getLogger("marketradar")

Fetcher = Callable[[str], Awaitable[PriceSeries]]
Deliver = Callable[[dict[str, Any], WebhookSettings], Awaitable[DeliveryResult]]

_cycle_lock = asyncio.Lock()


def _parse_iso(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _round_opt(value: float | None, digits: int = 2) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def _signal_from(symbol: str, group: str, currency: str, verdict: Verdict) -> Signal:
    ind = verdict.indicators
    assert ind is not None
    return Signal(
        symbol=symbol,
        group=group,
        price=ind.price,
        currency=currency,
        pct_change_1d=ind.pct_change_1d,
        pct_change_5d=ind.pct_change_5d,
        pct_change_10d=ind.pct_change_10d,
        consecutive_up_days=ind.consecutive_up_days,
        rsi_14=ind.rsi_14,
        volume_ratio_20d=ind.volume_ratio_20d,
        pct_from_52w_high=ind.pct_from_52w_high,
        overheat_score=verdict.overheat_score,
        triggered_rules=list(verdict.triggered_rules),
        side=verdict.side,
        panic_score=verdict.panic_score,
        consecutive_down_days=ind.consecutive_down_days,
        pct_from_20d_high=ind.pct_from_20d_high,
    )


def _snapshot_row(
    *,
    symbol: str,
    group: str,
    currency: str,
    verdict: Verdict,
    scanned_at: str,
    suppress_reason: str = "",
) -> dict[str, Any]:
    ind = verdict.indicators
    assert ind is not None
    return {
        "symbol": symbol,
        "group_name": group,
        "currency": currency,
        "price": ind.price,
        "pct_change_1d": _round_opt(ind.pct_change_1d),
        "pct_change_5d": _round_opt(ind.pct_change_5d),
        "pct_change_10d": _round_opt(ind.pct_change_10d),
        "consecutive_up_days": ind.consecutive_up_days,
        "rsi_14": _round_opt(ind.rsi_14),
        "volume_ratio_20d": _round_opt(ind.volume_ratio_20d),
        "pct_from_52w_high": _round_opt(ind.pct_from_52w_high),
        "pct_from_20d_high": _round_opt(ind.pct_from_20d_high),
        "pct_above_sma20": _round_opt(ind.pct_above_sma20),
        "above_upper_band": ind.above_upper_band,
        "overheat_score": verdict.overheat_score,
        "panic_score": verdict.panic_score,
        "triggered": verdict.triggered,
        "triggered_rules": verdict.triggered_rules,
        "side": verdict.side,
        "status": "ok",
        "suppress_reason": suppress_reason,
        "last_error": "",
        "scanned_at": scanned_at,
    }


def _cooldown_state(symbol: str, side: str = "rally") -> CooldownState | None:
    row = db.get_cooldown(symbol, side)
    if not row:
        return None
    return CooldownState(
        last_alert_price=float(row["last_alert_price"]),
        last_alert_at=_parse_iso(str(row["last_alert_at"])),
    )


async def _default_deliver(payload: dict[str, Any], settings: WebhookSettings) -> DeliveryResult:
    return await send_webhook(payload, settings)


async def run_scan(
    *,
    force: bool = False,
    dry_run: bool = False,
    now: datetime | None = None,
    fetcher: Fetcher | None = None,
    deliver: Deliver | None = None,
    config: RadarConfig | None = None,
) -> dict[str, Any]:
    """Evaluate every configured symbol and, if gates allow, send one webhook batch per side."""
    async with _cycle_lock:
        return await _run_scan(
            force=force,
            dry_run=dry_run,
            now=now,
            fetcher=fetcher,
            deliver=deliver,
            config=config,
        )


async def _run_scan(
    *,
    force: bool,
    dry_run: bool,
    now: datetime | None,
    fetcher: Fetcher | None,
    deliver: Deliver | None,
    config: RadarConfig | None,
) -> dict[str, Any]:
    cfg = config or load_radar_config()
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    scanned_at = moment.astimezone(timezone.utc).isoformat(timespec="seconds")
    tz_name = cfg.market_timezone
    session_open = market_is_open(moment, cfg.market_hours, tz_name)
    fetch = fetcher or fetch_price_series
    send = deliver or _default_deliver

    # Dry-run still reads cooldown and the daily cap so the printed payload matches a real scan.
    db.init_db()

    checked = 0
    triggered = 0
    suppressed = 0
    skipped = 0
    errors = 0
    candidates: list[Signal] = []
    symbol_rows: list[dict[str, Any]] = []

    for group_name, group in cfg.groups.items():
        for spec in group.symbols:
            closed = group.market_hours_only and not session_open and not force
            if closed:
                skipped += 1
                symbol_rows.append(
                    {
                        "symbol": spec.symbol,
                        "group": group_name,
                        "status": "market_closed",
                        "triggered": False,
                        "suppress_reason": "",
                        "overheat_score": None,
                        "error": "",
                    }
                )
                if not dry_run:
                    db.mark_market_closed(spec.symbol, group_name, spec.currency, scanned_at)
                continue

            checked += 1
            try:
                series = await fetch(spec.symbol)
                indicators = indicators_from_series(series)
                verdict = evaluate(indicators, group.thresholds, group.panic_drop)
            except Exception as exc:
                errors += 1
                message = str(exc)[:200]
                logger.warning("Scan failed for %s: %s", spec.symbol, message)
                symbol_rows.append(
                    {
                        "symbol": spec.symbol,
                        "group": group_name,
                        "status": "error",
                        "triggered": False,
                        "suppress_reason": "",
                        "overheat_score": None,
                        "error": message,
                    }
                )
                if not dry_run:
                    db.save_snapshot(
                        {
                            "symbol": spec.symbol,
                            "group_name": group_name,
                            "currency": spec.currency,
                            "status": "error",
                            "triggered": False,
                            "triggered_rules": [],
                            "last_error": message,
                            "scanned_at": scanned_at,
                        }
                    )
                continue

            currency = series.currency or spec.currency
            suppress_reason = ""
            if verdict.triggered:
                triggered += 1
                side = verdict.side if verdict.side in ("rally", "panic") else "rally"
                state = _cooldown_state(spec.symbol, side)
                if side == "panic":
                    held, reason = panic_cooldown_decision(
                        state,
                        moment,
                        indicators.price,
                        cfg.scan.panic_cooldown_hours,
                        cfg.scan.step_down_pct,
                    )
                else:
                    held, reason = cooldown_decision(
                        state,
                        moment,
                        indicators.price,
                        cfg.scan.cooldown_hours,
                        cfg.scan.step_up_pct,
                    )
                if held:
                    suppressed += 1
                    suppress_reason = reason
                else:
                    candidates.append(_signal_from(spec.symbol, group_name, currency, verdict))

            if not dry_run:
                db.save_snapshot(
                    _snapshot_row(
                        symbol=spec.symbol,
                        group=group_name,
                        currency=currency,
                        verdict=verdict,
                        scanned_at=scanned_at,
                        suppress_reason=suppress_reason,
                    )
                )
            symbol_rows.append(
                {
                    "symbol": spec.symbol,
                    "group": group_name,
                    "status": "ok",
                    "triggered": verdict.triggered,
                    "suppress_reason": suppress_reason,
                    "overheat_score": verdict.overheat_score,
                    "side": verdict.side,
                    "triggered_rules": verdict.triggered_rules,
                    "price": indicators.price,
                    "error": "",
                }
            )

    day_start, day_end = local_day_bounds(moment, tz_name)
    wakes = db.count_wakes(day_start, day_end)
    payload: dict[str, Any] | None = None
    payloads: list[dict[str, Any]] = []
    alert_id: str | None = None
    sent = 0
    delivery_status = "no signals"
    # Rally first so sell-side batching stays the primary path. A mixed cycle
    # can send a second panic_drop_batch if the shared daily cap still allows it.
    rally_candidates = [s for s in candidates if s.side != "panic"]
    panic_candidates = [s for s in candidates if s.side == "panic"]
    side_batches = batch_signals(rally_candidates) + batch_signals(panic_candidates)

    for batch in side_batches:
        if not wake_allowed(wakes, cfg.scan.max_wakes_per_day):
            delivery_status = "suppressed_daily_cap"
            payload = build_payload(batch, now=moment, alert_id=str(uuid.uuid4()))
            payloads.append(payload)
            alert_id = payload["alert_id"]
            if not dry_run:
                for signal in batch:
                    db.set_suppress_reason(signal.symbol, "daily_cap")
                db.upsert_cap_delivery(
                    alert_id=alert_id,
                    event_type=payload["event_type"],
                    summary=payload["summary"],
                    payload=payload,
                    signal_count=len(batch),
                    created_at=scanned_at,
                    day_start=day_start,
                )
            continue
        payload = build_payload(batch, now=moment, alert_id=str(uuid.uuid4()))
        payloads.append(payload)
        alert_id = payload["alert_id"]
        if dry_run:
            delivery_status = "dry_run"
            continue
        webhook = resolve_webhook(cfg)
        result = await send(payload, webhook)
        delivery_status = result.status
        db.record_delivery(
            alert_id=alert_id,
            event_type=payload["event_type"],
            summary=payload["summary"],
            payload=payload,
            signal_count=len(batch),
            delivered=result.delivered,
            counts_as_wake=result.delivered,
            delivery_status=result.status,
            attempts=result.attempts,
            created_at=scanned_at,
        )
        if result.delivered:
            sent += 1
            wakes += 1
            for signal in batch:
                db.set_cooldown(signal.symbol, signal.price, scanned_at, alert_id, side=signal.side)
        else:
            for signal in batch:
                db.set_suppress_reason(signal.symbol, "delivery_failed")

    if len(payloads) == 1:
        payload = payloads[0]
    elif len(payloads) > 1:
        # Keep `payload` as the sell-side batch when both sides fire, matching
        # the historical single-payload field. Full set is in `payloads`.
        payload = payloads[0]

    summary = {
        "ran_at": scanned_at,
        "market_open": session_open,
        "forced": force,
        "dry_run": dry_run,
        "checked": checked,
        "triggered": triggered,
        "sent": sent,
        "suppressed": suppressed,
        "skipped_closed": skipped,
        "errors": errors,
        "wakes_today": wakes,
        "max_wakes_per_day": cfg.scan.max_wakes_per_day,
        "delivery_status": delivery_status,
        "alert_id": alert_id,
        "payload": payload,
        "payloads": payloads,
        "symbols": symbol_rows,
        "summary": (payload or {}).get("summary", ""),
    }
    if not dry_run:
        db.record_cycle(summary)
    return summary
