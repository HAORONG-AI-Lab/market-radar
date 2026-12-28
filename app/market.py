from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from app.config import get_settings
from app.models import PriceSeries

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
USER_AGENT = "MarketRadar/2.0 (self-hosted; free Yahoo Finance chart data)"


def parse_yahoo_chart(payload: dict[str, Any], symbol: str) -> PriceSeries:
    chart = payload.get("chart") or {}
    results = chart.get("result") or []
    if not results:
        err = chart.get("error") or "empty result"
        raise ValueError(f"No market data for {symbol}: {err}")
    result = results[0]
    meta = result.get("meta") or {}
    quote_block = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes_raw = quote_block.get("close") or []
    highs_raw = quote_block.get("high") or []
    lows_raw = quote_block.get("low") or []
    volumes_raw = quote_block.get("volume") or []

    timestamps = result.get("timestamp") or []
    closes: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    volumes: list[float] = []
    bar_dates: list[date | None] = []
    tz = _exchange_tz(meta)
    for i, close in enumerate(closes_raw):
        if close is None:
            continue
        close_f = float(close)
        high = highs_raw[i] if i < len(highs_raw) and highs_raw[i] is not None else close_f
        low = lows_raw[i] if i < len(lows_raw) and lows_raw[i] is not None else close_f
        volume = volumes_raw[i] if i < len(volumes_raw) and volumes_raw[i] is not None else 0.0
        closes.append(close_f)
        highs.append(float(high))
        lows.append(float(low))
        volumes.append(float(volume))
        if i < len(timestamps) and timestamps[i] is not None:
            bar_dates.append(datetime.fromtimestamp(int(timestamps[i]), tz).date())
        else:
            bar_dates.append(None)

    if not closes:
        raise ValueError(f"No daily closes returned for {symbol}")

    live = meta.get("regularMarketPrice")
    live_f = float(live) if live is not None else None
    session_volume = meta.get("regularMarketVolume")
    session_date = None
    market_time = meta.get("regularMarketTime")
    if market_time is not None:
        session_date = datetime.fromtimestamp(int(market_time), tz).date()

    previous_close = _previous_session_close(closes, bar_dates, session_date, meta)

    if live_f is not None:
        last_date = bar_dates[-1] if bar_dates else None
        if session_date is not None and last_date is not None and last_date < session_date:
            # Today's bar is not in the chart yet. Append it so lookbacks include the live price.
            closes.append(live_f)
            highs.append(live_f)
            lows.append(live_f)
            volumes.append(float(session_volume) if session_volume is not None else 0.0)
        else:
            closes[-1] = live_f
            highs[-1] = max(highs[-1], live_f)
            if session_volume is not None:
                volumes[-1] = float(session_volume)

    currency = str(meta.get("currency") or "").strip().upper()
    return PriceSeries(
        symbol=symbol.upper(),
        currency=currency,
        closes=closes,
        highs=highs,
        lows=lows,
        volumes=volumes,
        previous_close=previous_close,
        source="yahoo_finance",
    )


def _exchange_tz(meta: dict[str, Any]):
    name = str(meta.get("exchangeTimezoneName") or "UTC")
    try:
        return ZoneInfo(name)
    except Exception:
        return timezone.utc


def _previous_session_close(
    closes: list[float],
    bar_dates: list[date | None],
    session_date: date | None,
    meta: dict[str, Any],
) -> float | None:
    """Close of the session before the latest one.

    Yahoo's chart endpoint often omits ``previousClose``. ``chartPreviousClose``
    is the close before the requested range, which for ``range=1y`` is about a
    year ago, so it must not be used as yesterday's close.
    """
    official = meta.get("previousClose")
    if official is not None:
        return float(official)

    last_date = bar_dates[-1] if bar_dates else None
    if session_date is not None and last_date is not None and last_date < session_date:
        # Latest printed bar is the previous session; the live quote is newer.
        return closes[-1]
    if len(closes) >= 2:
        return closes[-2]
    return None


async def fetch_price_series(symbol: str, *, client: httpx.AsyncClient | None = None) -> PriceSeries:
    sym = symbol.upper().strip()
    url = YAHOO_CHART.format(symbol=quote(sym, safe=".-^"))
    params = {"interval": "1d", "range": "1y", "events": "div,splits"}
    headers = {"User-Agent": USER_AGENT}
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=get_settings().request_timeout_seconds)
    try:
        resp = await client.get(url, params=params, headers=headers)
        resp.raise_for_status()
        series = parse_yahoo_chart(resp.json(), sym)
        return series
    finally:
        if owns_client:
            await client.aclose()
