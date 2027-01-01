from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import httpx

from app.config import WebhookSettings
from app.models import Signal

logger = logging.getLogger("marketradar")

Poster = Callable[[str, bytes, dict[str, str]], Awaitable["PostResult"]]
Sleeper = Callable[[float], Awaitable[None]]


@dataclass
class PostResult:
    status_code: int
    text: str = ""


@dataclass
class DeliveryResult:
    delivered: bool
    status: str
    attempts: int
    body: bytes
    headers: dict[str, str]


def round_price(price: float) -> float:
    if price >= 100:
        return round(price, 2)
    if price >= 1:
        return round(price, 4)
    return round(price, 6)


def _round_opt(value: float | None, digits: int = 2) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def signal_payload(signal: Signal) -> dict[str, Any]:
    return {
        "symbol": signal.symbol,
        "group": signal.group,
        "price": round_price(signal.price),
        "currency": signal.currency,
        "pct_change_1d": _round_opt(signal.pct_change_1d),
        "pct_change_5d": _round_opt(signal.pct_change_5d),
        "pct_change_10d": _round_opt(signal.pct_change_10d),
        "consecutive_up_days": int(signal.consecutive_up_days),
        "rsi_14": _round_opt(signal.rsi_14),
        "volume_ratio_20d": _round_opt(signal.volume_ratio_20d),
        "pct_from_52w_high": _round_opt(signal.pct_from_52w_high),
        "pct_from_20d_high": _round_opt(signal.pct_from_20d_high),
        "consecutive_down_days": int(signal.consecutive_down_days),
        "overheat_score": round(float(signal.overheat_score), 1),
        "panic_score": round(float(signal.panic_score), 1),
        "side": signal.side,
        "triggered_rules": list(signal.triggered_rules),
    }


def event_type_for(signals: list[Signal]) -> str:
    if signals and all(s.side == "panic" for s in signals):
        return "panic_drop_batch"
    return "emotional_rally_batch"


def summarize_signals(signals: list[Signal], event_type: str) -> str:
    if not signals:
        return "No signals"
    parts: list[str] = []
    panic_batch = event_type == "panic_drop_batch"
    for signal in signals[:5]:
        change = signal.pct_change_1d
        change_txt = f"{change:+.1f}% 1d" if change is not None else "1d n/a"
        score = signal.panic_score if panic_batch else signal.overheat_score
        parts.append(f"{signal.symbol} {change_txt} (score {score:.0f})")
    extra = len(signals) - len(parts)
    if event_type == "panic_drop_batch":
        noun = "drop" if len(signals) == 1 else "drops"
        prefix = f"{len(signals)} panic {noun}"
    elif any(s.side == "panic" for s in signals) and any(s.side == "rally" for s in signals):
        prefix = f"{len(signals)} signals"
    else:
        noun = "symbol" if len(signals) == 1 else "symbols"
        prefix = f"{len(signals)} overheated {noun}"
    text = f"{prefix}: " + ", ".join(parts)
    if extra > 0:
        text += f", +{extra} more"
    return text


def build_payload(
    signals: list[Signal],
    *,
    now: datetime | None = None,
    alert_id: str | None = None,
    event_type: str | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    kind = event_type or event_type_for(signals)
    if kind == "panic_drop_batch":
        ordered = sorted(signals, key=lambda s: (-s.panic_score, s.symbol))
    else:
        ordered = sorted(signals, key=lambda s: (-s.overheat_score, s.symbol))
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    return {
        "alert_id": alert_id or str(uuid.uuid4()),
        "timestamp": stamp,
        "source": "market-radar",
        "event_type": kind,
        "summary": summary or summarize_signals(ordered, kind),
        "signals": [signal_payload(s) for s in ordered],
    }


def sample_test_payload(*, as_rally: bool = False, now: datetime | None = None) -> dict[str, Any]:
    """Synthetic payload for wiring checks. Not a live market signal."""
    signal = Signal(
        symbol="TEST",
        group="broad_etf",
        price=100.0,
        currency="USD",
        pct_change_1d=2.4,
        pct_change_5d=4.1,
        pct_change_10d=5.0,
        consecutive_up_days=4,
        rsi_14=72.0,
        volume_ratio_20d=1.8,
        pct_from_52w_high=-0.4,
        overheat_score=80.0,
        triggered_rules=["surge_1d", "rally_5d", "overbought_rsi", "volume_spike"],
        side="rally",
    )
    kind = "emotional_rally_batch" if as_rally else "webhook_test"
    summary = (
        "Sample rally payload from Market Radar (not a live signal)"
        if as_rally
        else "Test webhook from Market Radar (not a live signal)"
    )
    return build_payload([signal], now=now, event_type=kind, summary=summary)


def canonical_body(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")


def sign_body(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def build_headers(settings: WebhookSettings, body: bytes) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "MarketRadar/2.0",
    }
    if settings.secret:
        headers[settings.signature_header or "X-Webhook-Signature"] = sign_body(body, settings.secret)
    if settings.auth_header and settings.auth_value:
        headers[settings.auth_header] = settings.auth_value
    return headers


def _redact(text: str, settings: WebhookSettings) -> str:
    cleaned = text
    for secret in (settings.secret, settings.auth_value):
        if secret:
            cleaned = cleaned.replace(secret, "***")
    return cleaned[:240]


async def httpx_poster(timeout: float) -> Poster:
    async def _post(url: str, content: bytes, headers: dict[str, str]) -> PostResult:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, content=content, headers=headers)
            return PostResult(status_code=resp.status_code, text=resp.text[:200])

    return _post


async def send_webhook(
    payload: dict[str, Any],
    settings: WebhookSettings,
    *,
    poster: Poster | None = None,
    sleep: Sleeper | None = None,
) -> DeliveryResult:
    body = canonical_body(payload)
    headers = build_headers(settings, body)
    if not settings.url:
        return DeliveryResult(False, "webhook URL not configured", 0, body, headers)

    if poster is None:
        poster = await httpx_poster(settings.timeout_seconds)
    sleeper = sleep or asyncio.sleep

    delay = settings.retry_backoff_seconds
    attempts = 0
    last_status = "no attempt"
    for attempt in range(1, settings.max_retries + 1):
        attempts = attempt
        retry = False
        try:
            result = await poster(settings.url, body, headers)
            if result.status_code < 300:
                return DeliveryResult(True, f"HTTP {result.status_code}", attempts, body, headers)
            last_status = f"HTTP {result.status_code}"
            retry = result.status_code == 429 or result.status_code >= 500
        except Exception as exc:
            last_status = _redact(str(exc), settings)
            retry = True
        if not retry or attempt >= settings.max_retries:
            break
        if delay > 0:
            await sleeper(delay)
        delay *= 2
    logger.warning("Webhook delivery failed after %s attempt(s): %s", attempts, last_status)
    return DeliveryResult(False, last_status, attempts, body, headers)
