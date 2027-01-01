import math

import pytest

from app.indicators import (
    bollinger,
    compute_indicators,
    compute_rsi,
    consecutive_down_days,
    consecutive_up_days,
    pct_change,
    pct_from_prior_high,
    volume_ratio,
)

# Hand-checked series used by the RSI assertion.
RSI_CLOSES = [10, 11, 12, 13, 14, 15, 14, 13, 14, 15, 16, 17, 18, 19, 20, 21]


def test_pct_change_windows():
    closes = [float(x) for x in RSI_CLOSES]
    assert pct_change(closes, 1) == pytest.approx(5.0)
    assert pct_change(closes, 5) == pytest.approx(31.25)
    assert pct_change(closes, 10) == pytest.approx(40.0)
    assert pct_change(closes, 20) is None


def test_consecutive_up_days_counts_trailing_green_closes():
    assert consecutive_up_days([float(x) for x in RSI_CLOSES]) == 8
    assert consecutive_up_days([5, 4, 3]) == 0
    assert consecutive_up_days([1, 2, 2, 3]) == 1


def test_consecutive_down_days_counts_trailing_red_closes():
    assert consecutive_down_days([5.0, 4.0, 3.0, 2.0]) == 3
    assert consecutive_down_days([1.0, 2.0, 3.0]) == 0
    assert consecutive_down_days([3.0, 2.0, 2.0, 1.0]) == 1


def test_rsi_matches_wilder_hand_calculation():
    rsi = compute_rsi([float(x) for x in RSI_CLOSES], 14)
    assert rsi is not None
    # First 14 changes: 12 gains of 1 and 2 losses of 1, then one more +1.
    # RS = 85/13, RSI = 100 - 1300/98 = 86.734693...
    assert round(rsi, 2) == 86.73


def test_rsi_flat_series_is_neutral():
    assert compute_rsi([100.0] * 20, 14) == 50.0


def test_rsi_requires_period_plus_one():
    assert compute_rsi([1, 2, 3], 14) is None


def test_volume_ratio_uses_prior_twenty_sessions():
    volumes = [100.0] * 20 + [250.0]
    assert volume_ratio(volumes, 20) == pytest.approx(2.5)
    assert volume_ratio([100.0] * 20, 20) is None


def test_bollinger_and_sma_on_known_window():
    closes = [100.0] * 19 + [120.0]
    mean, upper, lower, std = bollinger(closes, 20, 2.0)
    assert mean == pytest.approx(101.0)
    expected_std = math.sqrt(380.0 / 20.0)
    assert std == pytest.approx(expected_std)
    assert upper == pytest.approx(101.0 + 2.0 * expected_std)
    assert lower == pytest.approx(101.0 - 2.0 * expected_std)


def test_flat_band_is_not_treated_as_a_breach():
    closes = [100.0] * 21
    highs = [100.0] * 21
    volumes = [1000.0] * 21
    ind = compute_indicators(closes, highs, volumes)
    assert ind.sma_20 == pytest.approx(100.0)
    assert ind.above_upper_band is False
    assert ind.below_lower_band is False
    assert ind.pct_above_sma20 == pytest.approx(0.0)
    assert ind.rsi_14 == 50.0


def test_prior_high_excludes_the_current_bar():
    highs = [10.0, 12.0, 11.0, 15.0, 14.0]
    # Prior peak is 15; price 14 is 6.666...% below it.
    assert pct_from_prior_high(14.0, highs, 20) == pytest.approx((14.0 - 15.0) / 15.0 * 100.0)
    # A breakout above the prior peak is positive.
    assert pct_from_prior_high(16.0, highs, 20) == pytest.approx((16.0 - 15.0) / 15.0 * 100.0)


def test_compute_indicators_on_short_series():
    closes = [float(x) for x in RSI_CLOSES]
    highs = list(closes)
    volumes = [100.0] * len(closes)
    ind = compute_indicators(closes, highs, volumes)
    assert ind.price == 21.0
    assert ind.pct_change_1d == pytest.approx(5.0)
    assert ind.pct_change_5d == pytest.approx(31.25)
    assert ind.pct_change_10d == pytest.approx(40.0)
    assert ind.consecutive_up_days == 8
    assert ind.consecutive_down_days == 0
    assert round(ind.rsi_14 or 0, 2) == 86.73
    # Prior high among the first 15 closes is 20; latest price 21 is a breakout.
    assert ind.pct_from_20d_high == pytest.approx(5.0)
    assert ind.volume_ratio_20d is None
    assert ind.sma_20 is None


def test_previous_close_overrides_one_day_change():
    closes = [100.0, 100.0, 110.0]
    ind = compute_indicators(closes, closes, [1.0, 1.0, 1.0], previous_close=100.0)
    assert ind.pct_change_1d == pytest.approx(10.0)


def test_mismatched_series_rejected():
    with pytest.raises(ValueError):
        compute_indicators([1.0, 2.0], [1.0], [1.0, 1.0])
