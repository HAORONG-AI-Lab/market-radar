"""Deterministic overheat and panic-drop rules. No model calls; thresholds come from config."""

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

# Mirror of WEIGHTS for the buy-side panic_score. Also fixed.
PANIC_WEIGHTS: dict[str, float] = {
    "pct_change_1d": 25.0,
    "pct_change_5d": 15.0,
    "pct_change_10d": 10.0,
    "consecutive_down_days": 10.0,
    "rsi_14": 15.0,
    "washout": 10.0,
    "volume_ratio_20d": 10.0,
    "drawdown": 5.0,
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
    "crash_1d",
    "panic_1d",
    "panic_5d",
    "panic_10d",
    "consecutive_down",
    "oversold_rsi",
    "below_lower_band",
    "stretched_below_sma",
    "drawdown_20d",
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

# Buy-side drop rules. Consecutive down days, band, SMA, and drawdown support
# the score and the washout check; they do not count as the drop itself.
PANIC_DROP_RULES = frozenset({"panic_1d", "panic_5d", "panic_10d"})
PANIC_HARD_CONFIRM = frozenset({"oversold_rsi", "volume_spike"})
PANIC_WASHOUT_RULES = frozenset(
    {
        "below_lower_band",
        "stretched_below_sma",
        "drawdown_20d",
        "consecutive_down",
    }
)


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


def ramp(value: float | None, threshold: float, cap_multiple: float = 2.0) -> float:
    """0 when the metric is not positive, 0.5 at the threshold, 1 at cap_multiple × threshold."""
    if value is None or threshold <= 0 or value <= 0:
        return 0.0
    return _clamp(value / (threshold * cap_multiple))


def ramp_drop(value: float | None, threshold: float, cap_multiple: float = 2.0) -> float:
    """0 when the metric is not a drop, 0.5 at the (negative) threshold, 1 at cap_multiple × threshold."""
    if value is None or threshold >= 0 or value >= 0:
        return 0.0
    return _clamp(value / (threshold * cap_multiple))


def rsi_component(rsi: float | None, threshold: float) -> float:
    """0 at threshold-20, 0.5 at the threshold, 1 at threshold+20."""
    if rsi is None:
        return 0.0
    return _clamp((rsi - (threshold - 20.0)) / 40.0)


def rsi_oversold_component(rsi: float | None, threshold: float) -> float:
    """0 at threshold+20, 0.5 at the oversold threshold, 1 at threshold-20."""
    if rsi is None:
        return 0.0
    return _clamp(((threshold + 20.0) - rsi) / 40.0)


def near_component(pct_from_high: float | None) -> float:
    """1 at or above the prior high, 0 at 10% or more below it."""
    if pct_from_high is None:
        return 0.0
    if pct_from_high >= 0:
        return 1.0
    return _clamp((pct_from_high + 10.0) / 10.0)


def drawdown_component(pct_from_high: float | None, threshold_pct: float) -> float:
    """0 when price is at the high, 0.5 at the drawdown threshold, 1 at 2× that drawdown."""
    if pct_from_high is None or threshold_pct <= 0:
        return 0.0
    if pct_from_high >= 0:
        return 0.0
    return _clamp((-pct_from_high) / (threshold_pct * 2.0))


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


def washout_component(ind: Indicators, panic: PanicDrop) -> float:
    stretch = None if ind.pct_above_sma20 is None else -ind.pct_above_sma20
    sma_score = ramp(stretch, panic.pct_below_sma20)
    if ind.bb_lower is None or ind.sma_20 is None:
        return sma_score
    band = ind.sma_20 - ind.bb_lower
    if band <= 1e-12:
        return 1.0 if ind.price < ind.bb_lower else sma_score
    position = (ind.sma_20 - ind.price) / band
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


def panic_component_scores(ind: Indicators, panic: PanicDrop) -> dict[str, float]:
    return {
        "pct_change_1d": ramp_drop(ind.pct_change_1d, panic.pct_change_1d),
        "pct_change_5d": ramp_drop(ind.pct_change_5d, panic.pct_change_5d),
        "pct_change_10d": ramp_drop(ind.pct_change_10d, panic.pct_change_10d),
        "consecutive_down_days": ramp(float(ind.consecutive_down_days), float(panic.consecutive_down_days)),
        "rsi_14": rsi_oversold_component(ind.rsi_14, panic.rsi_14),
        "washout": washout_component(ind, panic),
        "volume_ratio_20d": ramp(ind.volume_ratio_20d, panic.volume_ratio_20d),
        "drawdown": drawdown_component(ind.pct_from_20d_high, panic.drawdown_20d_pct),
    }


def overheat_score(ind: Indicators, thresholds: Thresholds) -> float:
    parts = component_scores(ind, thresholds)
    total = sum(WEIGHTS[name] * parts[name] for name in WEIGHTS)
    return round(max(0.0, min(100.0, total)), 1)


def panic_score(ind: Indicators, panic: PanicDrop) -> float:
    parts = panic_component_scores(ind, panic)
    total = sum(PANIC_WEIGHTS[name] * parts[name] for name in PANIC_WEIGHTS)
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
    crash = panic.crash_1d if panic.crash_1d is not None else panic.pct_change_1d * 1.5
    if _le(ind.pct_change_1d, crash):
        hits.append("crash_1d")
    if _le(ind.pct_change_1d, panic.pct_change_1d):
        hits.append("panic_1d")
    if _le(ind.pct_change_5d, panic.pct_change_5d):
        hits.append("panic_5d")
    if _le(ind.pct_change_10d, panic.pct_change_10d):
        hits.append("panic_10d")
    if ind.consecutive_down_days >= panic.consecutive_down_days:
        hits.append("consecutive_down")
    if _le(ind.rsi_14, panic.rsi_14):
        hits.append("oversold_rsi")
    if ind.below_lower_band:
        hits.append("below_lower_band")
    stretch = None if ind.pct_above_sma20 is None else -ind.pct_above_sma20
    if _ge(stretch, panic.pct_below_sma20):
        hits.append("stretched_below_sma")
    if _ge(ind.volume_ratio_20d, panic.volume_ratio_20d):
        hits.append("volume_spike")
    if ind.pct_from_20d_high is not None and ind.pct_from_20d_high <= -abs(panic.drawdown_20d_pct):
        hits.append("drawdown_20d")
    return hits


def _ordered(names: list[str]) -> list[str]:
    present = set(names)
    return [name for name in RULE_ORDER if name in present]


def rally_triggered(rules: list[str]) -> bool:
    present = set(rules)
    if "surge_1d" in present:
        return True
    return bool(present & EXTENSION_RULES) and bool(present & CONFIRMATION_RULES)


def panic_triggered(rules: list[str], pct_change_1d: float | None = None) -> bool:
    """Capitulation crash, or a down day with a real drop plus confirmation and washout.

    RSI, volume, a lower-band tag, or a drawdown alone does not fire. A bounce
    day after a selloff also stays quiet.
    """
    present = set(rules)
    if "crash_1d" in present:
        return True
    if pct_change_1d is None or pct_change_1d >= 0:
        return False
    has_drop = bool(present & PANIC_DROP_RULES)
    hard = bool(present & PANIC_HARD_CONFIRM)
    washout = bool(present & PANIC_WASHOUT_RULES)
    return has_drop and hard and washout


def evaluate(ind: Indicators, thresholds: Thresholds, panic: PanicDrop | None = None) -> Verdict:
    panic = panic or PanicDrop()
    score = overheat_score(ind, thresholds)
    pscore = panic_score(ind, panic) if panic.enabled else 0.0
    rally_rules = rally_rule_hits(ind, thresholds)
    if rally_triggered(rally_rules):
        return Verdict(
            triggered=True,
            side="rally",
            overheat_score=score,
            triggered_rules=_ordered(rally_rules),
            indicators=ind,
            panic_score=pscore,
        )
    panic_rules = panic_rule_hits(ind, panic)
    if panic_triggered(panic_rules, ind.pct_change_1d):
        return Verdict(
            triggered=True,
            side="panic",
            overheat_score=score,
            triggered_rules=_ordered(panic_rules),
            indicators=ind,
            panic_score=pscore,
        )
    # Rules that fired but did not meet the composite gate stay visible as context.
    return Verdict(
        triggered=False,
        side="none",
        overheat_score=score,
        triggered_rules=_ordered(rally_rules + panic_rules),
        indicators=ind,
        panic_score=pscore,
    )
