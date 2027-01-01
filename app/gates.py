from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.config import MarketHoursConfig, parse_hhmm


@dataclass(frozen=True)
class CooldownState:
    last_alert_price: float
    last_alert_at: datetime


def _aware(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts


def market_is_open(now: datetime, hours: MarketHoursConfig, timezone_name: str) -> bool:
    """True during the configured session, inclusive of start and end."""
    local = _aware(now).astimezone(ZoneInfo(timezone_name))
    if local.weekday() not in set(hours.days):
        return False
    start = parse_hhmm(hours.start)
    end = parse_hhmm(hours.end)
    clock = local.timetz().replace(tzinfo=None)
    return start <= clock <= end


def cooldown_decision(
    state: CooldownState | None,
    now: datetime,
    price: float,
    cooldown_hours: float,
    step_up_pct: float,
) -> tuple[bool, str]:
    """Return (suppressed, reason).

    reason is "" when a new alert may fire, "step_up" when a higher price
    re-arms inside the cooldown, and "cooldown" when the alert is suppressed.
    """
    if state is None or cooldown_hours <= 0:
        return False, ""
    elapsed = _aware(now) - _aware(state.last_alert_at)
    if elapsed >= timedelta(hours=cooldown_hours):
        return False, ""
    if state.last_alert_price > 0 and price >= state.last_alert_price * (1.0 + step_up_pct / 100.0):
        return False, "step_up"
    return True, "cooldown"


def panic_cooldown_decision(
    state: CooldownState | None,
    now: datetime,
    price: float,
    cooldown_hours: float,
    step_down_pct: float,
) -> tuple[bool, str]:
    """Buy-side cooldown. A deeper drop re-arms; a bounce does not.

    reason is "" when a new alert may fire, "step_down" when price falls at
    least step_down_pct below the last panic alert, and "cooldown" otherwise.
    """
    if state is None or cooldown_hours <= 0:
        return False, ""
    elapsed = _aware(now) - _aware(state.last_alert_at)
    if elapsed >= timedelta(hours=cooldown_hours):
        return False, ""
    if state.last_alert_price > 0 and price <= state.last_alert_price * (1.0 - step_down_pct / 100.0):
        return False, "step_down"
    return True, "cooldown"


def wake_allowed(wakes_today: int, max_wakes_per_day: int) -> bool:
    """max_wakes_per_day of 0 means unlimited."""
    if max_wakes_per_day <= 0:
        return True
    return wakes_today < max_wakes_per_day


def local_day_bounds(now: datetime, timezone_name: str) -> tuple[str, str]:
    """UTC ISO bounds [start, end) for the local calendar day containing `now`."""
    local = _aware(now).astimezone(ZoneInfo(timezone_name))
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    start = start_local.astimezone(timezone.utc).isoformat(timespec="seconds")
    end = end_local.astimezone(timezone.utc).isoformat(timespec="seconds")
    return start, end


def batch_signals(signals: list) -> list[list]:
    """One scan cycle produces at most one webhook batch."""
    if not signals:
        return []
    return [list(signals)]
