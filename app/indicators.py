from __future__ import annotations

from app.models import Indicators, PriceSeries


def pct_change(closes: list[float], periods: int) -> float | None:
    """Percent change from the close `periods` bars ago to the latest close."""
    if periods < 1 or len(closes) <= periods:
        return None
    base = closes[-1 - periods]
    if base == 0:
        return None
    return (closes[-1] - base) / base * 100.0


def consecutive_up_days(closes: list[float]) -> int:
    """Count of trailing sessions whose close is strictly above the prior close."""
    count = 0
    for i in range(len(closes) - 1, 0, -1):
        if closes[i] > closes[i - 1]:
            count += 1
        else:
            break
    return count


def consecutive_down_days(closes: list[float]) -> int:
    """Count of trailing sessions whose close is strictly below the prior close."""
    count = 0
    for i in range(len(closes) - 1, 0, -1):
        if closes[i] < closes[i - 1]:
            count += 1
        else:
            break
    return count


def compute_rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder RSI. A perfectly flat window returns 50 rather than 100."""
    if len(closes) < period + 1:
        return None
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        delta = closes[i] - closes[i - 1]
        if delta >= 0:
            gains += delta
        else:
            losses += -delta
    avg_gain = gains / period
    avg_loss = losses / period
    for i in range(period + 1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gain = delta if delta > 0 else 0.0
        loss = -delta if delta < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_gain == 0 and avg_loss == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def sma(values: list[float], window: int) -> float | None:
    if window < 1 or len(values) < window:
        return None
    chunk = values[-window:]
    return sum(chunk) / window


def bollinger(closes: list[float], window: int = 20, mult: float = 2.0) -> tuple[float | None, float | None, float | None, float | None]:
    """Return (sma, upper, lower, population std)."""
    mean = sma(closes, window)
    if mean is None:
        return None, None, None, None
    chunk = closes[-window:]
    var = sum((x - mean) ** 2 for x in chunk) / window
    std = var ** 0.5
    return mean, mean + mult * std, mean - mult * std, std


def volume_ratio(volumes: list[float], window: int = 20) -> float | None:
    """Latest volume divided by the average of the prior `window` sessions."""
    if window < 1 or len(volumes) < window + 1:
        return None
    prior = volumes[-(window + 1) : -1]
    avg = sum(prior) / window
    if avg <= 0:
        return None
    return volumes[-1] / avg


def pct_from_prior_high(price: float, highs: list[float], lookback: int) -> float | None:
    """Distance from the highest high of the previous `lookback` sessions.

    The current bar is excluded so a fresh high reads as a breakout (positive)
    instead of always sitting at 0. 0 means price equals that prior high.
    """
    if len(highs) < 2 or lookback < 1:
        return None
    prior = highs[:-1]
    window = prior[-lookback:]
    if not window:
        return None
    peak = max(window)
    if peak <= 0:
        return None
    return (price - peak) / peak * 100.0


def compute_indicators(
    closes: list[float],
    highs: list[float],
    volumes: list[float],
    *,
    previous_close: float | None = None,
) -> Indicators:
    if len(closes) < 2:
        raise ValueError("need at least 2 daily closes")
    if not (len(closes) == len(highs) == len(volumes)):
        raise ValueError("closes, highs, and volumes must be the same length")

    price = closes[-1]
    if previous_close is not None and previous_close > 0:
        pct_1d: float | None = (price - previous_close) / previous_close * 100.0
    else:
        pct_1d = pct_change(closes, 1)

    mean, upper, lower, std = bollinger(closes, 20, 2.0)
    pct_above: float | None = None
    if mean is not None and mean != 0:
        pct_above = (price - mean) / mean * 100.0

    above = False
    below = False
    if upper is not None and mean is not None:
        if std is None or std <= 1e-12:
            above = price > upper + 1e-9
            below = price < (lower if lower is not None else mean) - 1e-9
        else:
            above = price >= upper - 1e-8
            below = lower is not None and price <= lower + 1e-8

    return Indicators(
        price=price,
        pct_change_1d=pct_1d,
        pct_change_5d=pct_change(closes, 5),
        pct_change_10d=pct_change(closes, 10),
        consecutive_up_days=consecutive_up_days(closes),
        consecutive_down_days=consecutive_down_days(closes),
        rsi_14=compute_rsi(closes, 14),
        sma_20=mean,
        bb_upper=upper,
        bb_lower=lower,
        pct_above_sma20=pct_above,
        above_upper_band=above,
        below_lower_band=below,
        volume_ratio_20d=volume_ratio(volumes, 20),
        pct_from_52w_high=pct_from_prior_high(price, highs, 252),
        pct_from_20d_high=pct_from_prior_high(price, highs, 20),
    )


def indicators_from_series(series: PriceSeries) -> Indicators:
    return compute_indicators(
        series.closes,
        series.highs,
        series.volumes,
        previous_close=series.previous_close,
    )
