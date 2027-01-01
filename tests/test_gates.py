from datetime import datetime, timedelta, timezone

from app.config import MarketHoursConfig
from app.gates import (
    CooldownState,
    batch_signals,
    cooldown_decision,
    local_day_bounds,
    market_is_open,
    panic_cooldown_decision,
    wake_allowed,
)

HOURS = MarketHoursConfig(timezone="America/Toronto", start="09:30", end="16:00", days=[0, 1, 2, 3, 4])


def test_market_open_during_toronto_session_in_winter_and_summer():
    # Tuesday 2026-01-06 14:30 UTC = 09:30 EST.
    assert market_is_open(datetime(2026, 1, 6, 14, 30, tzinfo=timezone.utc), HOURS, "America/Toronto")
    # 16:00 EST is still inside the inclusive window.
    assert market_is_open(datetime(2026, 1, 6, 21, 0, tzinfo=timezone.utc), HOURS, "America/Toronto")
    # 16:01 EST is closed.
    assert not market_is_open(datetime(2026, 1, 6, 21, 1, tzinfo=timezone.utc), HOURS, "America/Toronto")
    # 09:29 EST is closed.
    assert not market_is_open(datetime(2026, 1, 6, 14, 29, tzinfo=timezone.utc), HOURS, "America/Toronto")
    # Tuesday 2026-07-07 13:30 UTC = 09:30 EDT.
    assert market_is_open(datetime(2026, 7, 7, 13, 30, tzinfo=timezone.utc), HOURS, "America/Toronto")


def test_market_closed_on_weekend():
    # Saturday 2026-01-10 15:00 UTC.
    assert not market_is_open(datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc), HOURS, "America/Toronto")


def test_cooldown_suppresses_until_expiry_or_step_up():
    alerted = datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc)
    state = CooldownState(last_alert_price=100.0, last_alert_at=alerted)
    now = alerted + timedelta(hours=2)

    held, reason = cooldown_decision(state, now, 102.0, 24, 3.0)
    assert held is True
    assert reason == "cooldown"

    # Exactly +3% re-arms.
    held, reason = cooldown_decision(state, now, 103.0, 24, 3.0)
    assert held is False
    assert reason == "step_up"

    held, reason = cooldown_decision(state, now, 102.99, 24, 3.0)
    assert held is True

    later = alerted + timedelta(hours=24)
    held, reason = cooldown_decision(state, later, 100.0, 24, 3.0)
    assert held is False
    assert reason == ""


def test_panic_cooldown_rearms_only_on_step_down():
    alerted = datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc)
    state = CooldownState(last_alert_price=100.0, last_alert_at=alerted)
    now = alerted + timedelta(hours=2)

    held, reason = panic_cooldown_decision(state, now, 98.0, 120, 5.0)
    assert held is True
    assert reason == "cooldown"

    # Exactly -5% re-arms. A bounce does not.
    held, reason = panic_cooldown_decision(state, now, 95.0, 120, 5.0)
    assert held is False
    assert reason == "step_down"

    held, reason = panic_cooldown_decision(state, now, 95.01, 120, 5.0)
    assert held is True

    held, reason = panic_cooldown_decision(state, now, 104.0, 120, 5.0)
    assert held is True

    later = alerted + timedelta(hours=120)
    held, reason = panic_cooldown_decision(state, later, 99.0, 120, 5.0)
    assert held is False
    assert reason == ""


def test_no_prior_alert_is_not_suppressed():
    held, reason = cooldown_decision(None, datetime.now(timezone.utc), 10.0, 24, 3.0)
    assert held is False
    assert reason == ""


def test_daily_wake_cap():
    assert wake_allowed(4, 5) is True
    assert wake_allowed(5, 5) is False
    assert wake_allowed(0, 0) is True  # 0 means unlimited


def test_cycle_batching_merges_signals():
    assert batch_signals([]) == []
    batch = batch_signals(["VOO", "TSLA"])
    assert batch == [["VOO", "TSLA"]]


def test_local_day_bounds_follow_toronto_not_utc():
    # 2026-01-05 23:30 in Toronto is 2026-01-06 04:30 UTC, still the Jan 5 local day.
    now = datetime(2026, 1, 6, 4, 30, tzinfo=timezone.utc)
    start, end = local_day_bounds(now, "America/Toronto")
    assert start == "2026-01-05T05:00:00+00:00"
    assert end == "2026-01-06T05:00:00+00:00"
