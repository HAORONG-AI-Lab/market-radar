from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PriceSeries:
    """Daily OHLCV plus the latest quote, oldest bar first."""

    symbol: str
    currency: str
    closes: list[float]
    highs: list[float]
    lows: list[float]
    volumes: list[float]
    previous_close: float | None
    source: str


@dataclass
class Indicators:
    price: float
    pct_change_1d: float | None
    pct_change_5d: float | None
    pct_change_10d: float | None
    consecutive_up_days: int
    consecutive_down_days: int
    rsi_14: float | None
    sma_20: float | None
    bb_upper: float | None
    bb_lower: float | None
    pct_above_sma20: float | None
    above_upper_band: bool
    below_lower_band: bool
    volume_ratio_20d: float | None
    pct_from_52w_high: float | None
    pct_from_20d_high: float | None


@dataclass
class Verdict:
    triggered: bool
    side: str  # "rally", "panic", or "none"
    overheat_score: float
    triggered_rules: list[str] = field(default_factory=list)
    indicators: Indicators | None = None
    panic_score: float = 0.0


@dataclass
class Signal:
    symbol: str
    group: str
    price: float
    currency: str
    pct_change_1d: float | None
    pct_change_5d: float | None
    pct_change_10d: float | None
    consecutive_up_days: int
    rsi_14: float | None
    volume_ratio_20d: float | None
    pct_from_52w_high: float | None
    overheat_score: float
    triggered_rules: list[str]
    side: str
    panic_score: float = 0.0
    consecutive_down_days: int = 0
    pct_from_20d_high: float | None = None
