"""Deterministic overheat rules. No model calls; thresholds come from config."""

from __future__ import annotations

from app.config import PanicDrop, Thresholds
from app.models import Indicators, Verdict

# Fixed weights so overheat_score stays comparable across groups.
# Thresholds are what you tune per group; the weights are not.
WEIGHTS: dict[str, float] = {
    "pct_change_1d": 25.0,
    "pct_change_5d": 15.0,
    "pct_change_10d": 10.0,
    "consecutive_up_days": 10.0,
    "rsi_14": 15.0,
    "extension": 10.0,
    "volume_ratio_20d": 10.0,
    "near_high": 5.0,
}

RULE_ORDER: tuple[str, ...] = (
    "surge_1d",
    "rally_5d",
    "rally_10d",
    "consecutive_up",
    "overbought_rsi",
    "above_upper_band",
    "extended_above_sma",
    "volume_spike",
    "near_52w_high",
    "near_20d_high",
    "panic_1d",
    "panic_5d",
    "oversold_rsi",
)

# A rally fires on a strong single-day surge, or on an extension rule plus a
# confirmation rule. RSI or volume alone is not enough.
EXTENSION_RULES = frozenset(
    {
        "rally_5d",
        "rally_10d",
        "consecutive_up",
        "above_upper_band",
        "extended_above_sma",
        "near_52w_high",
        "near_20d_high",
    }
)
CONFIRMATION_RULES = frozenset({"overbought_rsi", "volume_spike"})


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


def ramp(value: float | None, threshold: float, cap_multiple: float = 2.0) -> float:
    """0 when the metric is not positive, 0.5 at the threshold, 1 at cap_multiple × threshold."""
    if value is None or threshold <= 0 or value <= 0:
        return 0.0
    return _clamp(value / (threshold * cap_multiple))


def rsi_component(rsi: float | None, threshold: float) -> float:
    """0 at threshold-20, 0.5 at the threshold, 1 at threshold+20."""
    if rsi is None:
        return 0.0
    return _clamp((rsi - (threshold - 20.0)) / 40.0)


def near_component(pct_from_high: float | None) -> float:
    """1 at or above the prior high, 0 at 10% or more below it."""
    if pct_from_high is None:
        return 0.0
    if pct_from_high >= 0:
        return 1.0
    return _clamp((pct_from_high + 10.0) / 10.0)


def extension_component(ind: Indicators, thresholds: Thresholds) -> float:
    sma_score = ramp(ind.pct_above_sma20, thresholds.pct_above_sma20)
    if ind.bb_upper is None or ind.sma_20 is None:
        return sma_score
    band = ind.bb_upper - ind.sma_20
    if band <= 1e-12:
        return 1.0 if ind.price > ind.bb_upper else sma_score
    # 0 at the midline, 2/3 at the upper band, 1 at 1.5× the upper-band distance.
    position = (ind.price - ind.sma_20) / band
    bb_score = _clamp(position / 1.5)
    return max(sma_score, bb_score)


def component_scores(ind: Indicators, thresholds: Thresholds) -> dict[str, float]:
    near = max(near_component(ind.pct_from_52w_high), near_component(ind.pct_from_20d_high))
    return {
        "pct_change_1d": ramp(ind.pct_change_1d, thresholds.pct_change_1d),
        "pct_change_5d": ramp(ind.pct_change_5d, thresholds.pct_change_5d),
        "pct_change_10d": ramp(ind.pct_change_10d, thresholds.pct_change_10d),
        "consecutive_up_days": ramp(float(ind.consecutive_up_days), float(thresholds.consecutive_up_days)),
        "rsi_14": rsi_component(ind.rsi_14, thresholds.rsi_14),
        "extension": extension_component(ind, thresholds),
        "volume_ratio_20d": ramp(ind.volume_ratio_20d, thresholds.volume_ratio_20d),
        "near_high": near,
    }


def overheat_score(ind: Indicators, thresholds: Thresholds) -> float:
    parts = component_scores(ind, thresholds)
    total = sum(WEIGHTS[name] * parts[name] for name in WEIGHTS)
    return round(max(0.0, min(100.0, total)), 1)


def _ge(value: float | None, threshold: float) -> bool:
    return value is not None and value >= threshold


def _le(value: float | None, threshold: float) -> bool:
    return value is not None and value <= threshold


def rally_rule_hits(ind: Indicators, thresholds: Thresholds) -> list[str]:
    hits: list[str] = []
    if _ge(ind.pct_change_1d, thresholds.pct_change_1d):
        hits.append("surge_1d")
    if _ge(ind.pct_change_5d, thresholds.pct_change_5d):
        hits.append("rally_5d")
    if _ge(ind.pct_change_10d, thresholds.pct_change_10d):
        hits.append("rally_10d")
    if ind.consecutive_up_days >= thresholds.consecutive_up_days:
        hits.append("consecutive_up")
    if _ge(ind.rsi_14, thresholds.rsi_14):
        hits.append("overbought_rsi")
    if ind.above_upper_band:
        hits.append("above_upper_band")
    if _ge(ind.pct_above_sma20, thresholds.pct_above_sma20):
        hits.append("extended_above_sma")
    if _ge(ind.volume_ratio_20d, thresholds.volume_ratio_20d):
        hits.append("volume_spike")
    if ind.pct_from_52w_high is not None and ind.pct_from_52w_high >= -abs(thresholds.near_52w_high_pct):
        hits.append("near_52w_high")
    if ind.pct_from_20d_high is not None and ind.pct_from_20d_high >= -abs(thresholds.near_20d_high_pct):
        hits.append("near_20d_high")
    return hits


def panic_rule_hits(ind: Indicators, panic: PanicDrop) -> list[str]:
    if not panic.enabled:
        return []
    hits: list[str] = []
    if _le(ind.pct_change_1d, panic.pct_change_1d):
        hits.append("panic_1d")
    if _le(ind.pct_change_5d, panic.pct_change_5d):
        hits.append("panic_5d")
    if _le(ind.rsi_14, panic.rsi_14):
        hits.append("oversold_rsi")
    return hits


def _ordered(names: list[str]) -> list[str]:
    present = set(names)
    return [name for name in RULE_ORDER if name in present]


def rally_triggered(rules: list[str]) -> bool:
    present = set(rules)
    if "surge_1d" in present:
        return True
    return bool(present & EXTENSION_RULES) and bool(present & CONFIRMATION_RULES)


def panic_triggered(rules: list[str]) -> bool:
    present = set(rules)
    if "panic_1d" in present:
        return True
    return "panic_5d" in present and "oversold_rsi" in present


def evaluate(ind: Indicators, thresholds: Thresholds, panic: PanicDrop | None = None) -> Verdict:
    panic = panic or PanicDrop()
    score = overheat_score(ind, thresholds)
    rally_rules = rally_rule_hits(ind, thresholds)
    if rally_triggered(rally_rules):
        return Verdict(
            triggered=True,
            side="rally",
            overheat_score=score,
            triggered_rules=_ordered(rally_rules),
            indicators=ind,
        )
    panic_rules = panic_rule_hits(ind, panic)
    if panic_triggered(panic_rules):
        return Verdict(
            triggered=True,
            side="panic",
            overheat_score=score,
            triggered_rules=_ordered(panic_rules),
            indicators=ind,
        )
    # Rules that fired but did not meet the composite gate stay visible as context.
    return Verdict(
        triggered=False,
        side="none",
        overheat_score=score,
        triggered_rules=_ordered(rally_rules + panic_rules),
        indicators=ind,
    )
