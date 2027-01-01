from app.config import PanicDrop, Thresholds
from app.detector import evaluate, overheat_score, panic_score
from app.models import Indicators


def _ind(**overrides) -> Indicators:
    base = dict(
        price=100.0,
        pct_change_1d=0.2,
        pct_change_5d=0.4,
        pct_change_10d=0.5,
        consecutive_up_days=1,
        consecutive_down_days=0,
        rsi_14=55.0,
        sma_20=99.0,
        bb_upper=104.0,
        bb_lower=94.0,
        pct_above_sma20=1.0,
        above_upper_band=False,
        below_lower_band=False,
        volume_ratio_20d=1.0,
        pct_from_52w_high=-8.0,
        pct_from_20d_high=-4.0,
    )
    base.update(overrides)
    return Indicators(**base)


GROWTH = Thresholds(
    pct_change_1d=4.0,
    pct_change_5d=8.0,
    pct_change_10d=12.0,
    consecutive_up_days=4,
    rsi_14=70.0,
    volume_ratio_20d=1.5,
    pct_above_sma20=5.0,
    near_52w_high_pct=2.0,
    near_20d_high_pct=1.0,
)


def test_strong_single_day_surge_triggers_alone():
    verdict = evaluate(_ind(pct_change_1d=4.0), GROWTH)
    assert verdict.triggered is True
    assert verdict.side == "rally"
    assert "surge_1d" in verdict.triggered_rules


def test_rsi_alone_does_not_trigger():
    verdict = evaluate(_ind(rsi_14=80.0), GROWTH)
    assert verdict.triggered is False
    assert "overbought_rsi" in verdict.triggered_rules


def test_volume_alone_does_not_trigger():
    verdict = evaluate(_ind(volume_ratio_20d=2.2), GROWTH)
    assert verdict.triggered is False
    assert "volume_spike" in verdict.triggered_rules


def test_five_day_rally_alone_does_not_trigger():
    verdict = evaluate(_ind(pct_change_5d=9.0), GROWTH)
    assert verdict.triggered is False
    assert "rally_5d" in verdict.triggered_rules


def test_five_day_rally_plus_overbought_rsi_triggers():
    verdict = evaluate(_ind(pct_change_5d=8.0, rsi_14=74.0), GROWTH)
    assert verdict.triggered is True
    assert verdict.side == "rally"
    assert verdict.triggered_rules == ["rally_5d", "overbought_rsi"]


def test_near_high_plus_volume_triggers():
    verdict = evaluate(_ind(pct_from_52w_high=-1.0, volume_ratio_20d=1.8), GROWTH)
    assert verdict.triggered is True
    assert "near_52w_high" in verdict.triggered_rules
    assert "volume_spike" in verdict.triggered_rules


def test_score_is_deterministic_and_bounded():
    hot = _ind(pct_change_1d=8.0, pct_change_5d=16.0, rsi_14=90.0)
    quiet = _ind()
    hot_score = overheat_score(hot, GROWTH)
    quiet_score = overheat_score(quiet, GROWTH)
    # 1d at 2× threshold → 25, 5d at 2× → 15, RSI 90 → 15. Other components stay small but non-zero
    # only if the quiet defaults also contribute. Compare the explicit hot components instead.
    assert 0.0 <= quiet_score <= 100.0
    assert hot_score > quiet_score
    assert hot_score <= 100.0
    # Recompute: ramp(8, 4)=1 → 25; ramp(16, 8)=1 → 15; rsi (90-50)/40=1 → 15.
    # Remaining components use the quiet defaults, so subtract the quiet score's
    # contribution from those same defaults by evaluating a copy with the hot fields cleared.
    baseline = overheat_score(
        _ind(pct_change_1d=0.2, pct_change_5d=0.4, rsi_14=55.0),
        GROWTH,
    )
    # The hot score replaces three components. Compute expected from the function itself
    # on a version where only those three are hot and the rest match `hot`.
    assert overheat_score(hot, GROWTH) == hot_score
    assert baseline < hot_score


def test_score_hand_total_when_only_surge_and_rsi_are_maxed():
    # Neutralize every other component so the weighted sum is exact.
    ind = _ind(
        pct_change_1d=8.0,  # 2× growth threshold → component 1 → 25
        pct_change_5d=0.0,
        pct_change_10d=0.0,
        consecutive_up_days=0,
        consecutive_down_days=0,
        rsi_14=90.0,  # component 1 → 15
        pct_above_sma20=0.0,
        above_upper_band=False,
        below_lower_band=False,
        sma_20=100.0,
        bb_upper=120.0,  # price 100 is below the midline contribution... price equals sma, position 0
        volume_ratio_20d=0.0,
        pct_from_52w_high=-20.0,
        pct_from_20d_high=-20.0,
    )
    # price 100, sma 100 → extension position 0. near_high is 0 because -20% is outside the 10% ramp.
    assert overheat_score(ind, GROWTH) == 40.0


PANIC = PanicDrop(
    enabled=True,
    pct_change_1d=-6.5,
    crash_1d=-10.0,
    pct_change_5d=-11.0,
    pct_change_10d=-16.0,
    consecutive_down_days=5,
    rsi_14=28,
    volume_ratio_20d=1.8,
    pct_below_sma20=7.5,
    drawdown_20d_pct=12.0,
)


def test_panic_rules_stay_off_by_default():
    crash = _ind(pct_change_1d=-12.0, pct_change_5d=-18.0, rsi_14=18.0, below_lower_band=True)
    verdict = evaluate(crash, GROWTH, PanicDrop(enabled=False, pct_change_1d=-6.5, crash_1d=-10.0))
    assert verdict.triggered is False
    assert verdict.side == "none"
    assert "panic_1d" not in verdict.triggered_rules
    assert "crash_1d" not in verdict.triggered_rules


def test_panic_crash_day_triggers_alone_when_enabled():
    crash = _ind(pct_change_1d=-10.5, rsi_14=40.0)
    verdict = evaluate(crash, GROWTH, PANIC)
    assert verdict.triggered is True
    assert verdict.side == "panic"
    assert "crash_1d" in verdict.triggered_rules
    assert verdict.panic_score > 0


def test_ordinary_one_day_drop_does_not_fire_alone():
    drop = _ind(pct_change_1d=-7.0, rsi_14=40.0, volume_ratio_20d=1.0)
    verdict = evaluate(drop, GROWTH, PANIC)
    assert verdict.triggered is False
    assert "panic_1d" in verdict.triggered_rules


def test_confirmed_washout_triggers():
    washout = _ind(
        pct_change_1d=-7.0,
        pct_change_5d=-12.0,
        rsi_14=26.0,
        volume_ratio_20d=2.0,
        below_lower_band=True,
        pct_above_sma20=-9.0,
        pct_from_20d_high=-14.0,
        consecutive_down_days=5,
    )
    verdict = evaluate(washout, GROWTH, PANIC)
    assert verdict.triggered is True
    assert verdict.side == "panic"
    assert "panic_1d" in verdict.triggered_rules
    assert "oversold_rsi" in verdict.triggered_rules
    assert "drawdown_20d" in verdict.triggered_rules


def test_rsi_or_volume_alone_does_not_trigger_panic():
    assert evaluate(_ind(rsi_14=20.0, pct_change_1d=-1.0), GROWTH, PANIC).triggered is False
    assert evaluate(_ind(volume_ratio_20d=2.5, pct_change_1d=-1.0), GROWTH, PANIC).triggered is False


def test_five_day_drop_needs_confirmation_and_washout():
    drop = _ind(pct_change_1d=-1.0, pct_change_5d=-12.0, rsi_14=45.0)
    assert evaluate(drop, GROWTH, PANIC).triggered is False

    rsi_only = _ind(pct_change_1d=-1.0, pct_change_5d=-12.0, rsi_14=26.0)
    assert evaluate(rsi_only, GROWTH, PANIC).triggered is False

    confirmed = _ind(
        pct_change_1d=-1.5,
        pct_change_5d=-12.0,
        rsi_14=26.0,
        below_lower_band=True,
        pct_above_sma20=-8.0,
    )
    verdict = evaluate(confirmed, GROWTH, PANIC)
    assert verdict.triggered is True
    assert verdict.side == "panic"
    assert "panic_5d" in verdict.triggered_rules
    assert "oversold_rsi" in verdict.triggered_rules


def test_bounce_day_after_selloff_does_not_fire():
    bounce = _ind(
        pct_change_1d=1.2,
        pct_change_5d=-12.0,
        rsi_14=26.0,
        below_lower_band=True,
        pct_from_20d_high=-14.0,
    )
    verdict = evaluate(bounce, GROWTH, PANIC)
    assert verdict.triggered is False
    assert "panic_5d" in verdict.triggered_rules


def test_rally_takes_precedence_over_panic():
    # A positive surge cannot also be a panic drop; this checks the rally branch wins
    # when panic is enabled and the day is a surge.
    verdict = evaluate(
        _ind(pct_change_1d=5.0),
        GROWTH,
        PANIC,
    )
    assert verdict.side == "rally"


def test_panic_score_is_bounded_and_higher_on_crash():
    quiet = panic_score(_ind(), PANIC)
    crash = panic_score(
        _ind(pct_change_1d=-13.0, pct_change_5d=-22.0, rsi_14=18.0, volume_ratio_20d=2.4),
        PANIC,
    )
    assert 0.0 <= quiet <= 100.0
    assert crash > quiet
    assert crash <= 100.0
