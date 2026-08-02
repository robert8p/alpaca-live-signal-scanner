from datetime import datetime, timedelta, timezone

import pytest

from app.signals import (
    CoarseSymbolState,
    DailyScannerState,
    FrozenPreopenAccumulator,
    MIDDAY_THRESHOLD_PCT,
    PREOPEN_THRESHOLD,
    frozen_preopen_score,
    midday_matches,
    realized_log_vol,
    shortlist_preopen,
)

UTC = timezone.utc


def test_frozen_score_reproduces_mean_point():
    # Each component at its discovery mean gives a score of zero.
    volume = round(__import__("math").exp(8.183824) - 1)
    spread = __import__("math").exp(6.35332542) - 1
    score = frozen_preopen_score(volume, spread, 0.18287512)
    assert abs(score) < 0.001


def test_higher_volume_increases_preopen_score():
    low = frozen_preopen_score(100, 50, 0.1)
    high = frozen_preopen_score(100_000, 50, 0.1)
    assert high > low


def test_wider_spread_reduces_preopen_score():
    tight = frozen_preopen_score(10_000, 10, 0.1)
    wide = frozen_preopen_score(10_000, 1000, 0.1)
    assert tight > wide


def test_higher_volatility_increases_preopen_score():
    low = frozen_preopen_score(10_000, 50, 0.01)
    high = frozen_preopen_score(10_000, 50, 0.5)
    assert high > low


def test_realized_log_vol_zero_with_one_price():
    assert realized_log_vol({1: 10.0}) == 0.0


def test_accumulator_uses_last_trade_per_second():
    end = datetime(2026, 7, 1, 14, 0, 1, tzinfo=UTC)
    acc = FrozenPreopenAccumulator(end)
    acc.add_trade({"t": "2026-07-01T13:59:58.100Z", "p": 10, "s": 10})
    acc.add_trade({"t": "2026-07-01T13:59:58.900Z", "p": 11, "s": 20})
    acc.add_trade({"t": "2026-07-01T13:59:59.100Z", "p": 12, "s": 30})
    acc.add_quote({"t": "2026-07-01T13:59:58.100Z", "bp": 10, "ap": 10.2})
    acc.add_quote({"t": "2026-07-01T13:59:59.100Z", "bp": 11.9, "ap": 12.1})
    summary = acc.summary()
    assert summary is not None
    assert summary["trade_volume"] == 60
    assert summary["trade_seconds"] == 2
    assert summary["realized_second_log_vol"] == pytest.approx(__import__("math").log(12 / 11))


def test_accumulator_excludes_feature_end():
    end = datetime(2026, 7, 1, 14, 0, 1, tzinfo=UTC)
    acc = FrozenPreopenAccumulator(end)
    acc.add_trade({"t": end.isoformat(), "p": 10, "s": 10})
    assert acc.trade_volume == 0


def test_accumulator_uses_minimum_spread_in_second():
    end = datetime(2026, 7, 1, 14, 0, 1, tzinfo=UTC)
    acc = FrozenPreopenAccumulator(end)
    acc.add_trade({"t": "2026-07-01T13:59:58Z", "p": 10, "s": 10})
    acc.add_quote({"t": "2026-07-01T13:59:58.100Z", "bp": 9, "ap": 11})
    acc.add_quote({"t": "2026-07-01T13:59:58.900Z", "bp": 9.9, "ap": 10.1})
    summary = acc.summary()
    assert summary["median_spread_bps"] == pytest.approx(200.0)


def test_coarse_state_does_not_double_count_same_minute():
    state = CoarseSymbolState()
    bar = {"t": "2026-07-01T13:00:00Z", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 100}
    state.update_bar(bar)
    state.update_bar({**bar, "c": 10.7, "v": 120})
    assert state.volume == 120
    assert state.last_price == 10.7


def test_daily_state_round_trip():
    state = DailyScannerState("2026-07-01", prior_closes={"ABC": 10.0})
    state.update_bar("ABC", {"t": "2026-07-01T13:00:00Z", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 100})
    state.update_trade("ABC", {"t": "2026-07-01T13:00:30Z", "p": 10.6})
    restored = DailyScannerState.from_json(state.to_json())
    assert restored.prior_closes == state.prior_closes
    assert restored.coarse["ABC"].volume == 100
    assert restored.exact_trade_prices["ABC"][1] == 10.6


def test_shortlist_respects_limit():
    state = DailyScannerState("2026-07-01")
    for idx in range(20):
        symbol = f"S{idx}"
        state.prior_closes[symbol] = 10
        state.update_bar(symbol, {"t": f"2026-07-01T13:{idx:02d}:00Z", "o": 10, "h": 10 + idx, "l": 9, "c": 10 + idx / 10, "v": idx + 1})
    rows = shortlist_preopen(state, limit=5)
    assert len(rows) == 5


def test_midday_threshold_is_strictly_exceeded():
    state = DailyScannerState("2026-07-01", prior_closes={"ABC": 10.0})
    target = 10 * (1 + (MIDDAY_THRESHOLD_PCT + 0.0001) / 100)
    state.update_bar("ABC", {"t": "2026-07-01T15:59:00Z", "o": target, "h": target, "l": target, "c": target, "v": 100})
    rows = midday_matches(state)
    assert rows and rows[0]["symbol"] == "ABC"


def test_midday_prefers_exact_trade():
    state = DailyScannerState("2026-07-01", prior_closes={"ABC": 10.0})
    state.update_bar("ABC", {"t": "2026-07-01T15:59:00Z", "o": 11, "h": 11, "l": 11, "c": 11, "v": 100})
    state.update_trade("ABC", {"t": "2026-07-01T16:00:00.5Z", "p": 12})
    rows = midday_matches(state, cutoff=datetime(2026, 7, 1, 16, 0, tzinfo=UTC))
    assert rows[0]["price"] == 12
    assert rows[0]["quality"] == "exact_trade"


def test_midday_excludes_trade_after_cutoff_second():
    state = DailyScannerState("2026-07-01", prior_closes={"ABC": 10.0})
    state.update_bar("ABC", {"t": "2026-07-01T15:59:00Z", "o": 10, "h": 10, "l": 10, "c": 10, "v": 100})
    state.update_trade("ABC", {"t": "2026-07-01T16:00:01.1Z", "p": 20})
    rows = midday_matches(state, cutoff=datetime(2026, 7, 1, 16, 0, tzinfo=UTC))
    assert rows == []


def test_frozen_threshold_is_preserved():
    assert PREOPEN_THRESHOLD == pytest.approx(-0.007082378439967338)
    assert MIDDAY_THRESHOLD_PCT == pytest.approx(13.776879223878035)

from datetime import datetime, timedelta, timezone

from app.signals import EmpiricalContinuationModel, calculate_net_target_outcome, wilson_lower_bound


def test_wilson_lower_bound_is_conservative():
    assert 0 < wilson_lower_bound(0.7, 50) < 0.7


def test_net_target_outcome_midday_target_hit():
    start = datetime(2026, 7, 29, 16, 0, tzinfo=UTC)
    bars = [
        {"t": start.isoformat(), "o": 10, "h": 10.1, "l": 9.9, "c": 10, "v": 100},
        {"t": (start + timedelta(minutes=1)).isoformat(), "o": 10.1, "h": 10.4, "l": 10.0, "c": 10.3, "v": 100},
    ]
    result = calculate_net_target_outcome(
        scan_type="midday", signal_at=start, signal_price=10,
        market_open_at=start - timedelta(hours=2), target_net_pct=3.0,
        cost_buffer_pct=0.5, bars=bars,
    )
    assert result["target_hit"] is True
    assert result["net_return_pct"] == pytest.approx(3.0)
    assert result["simulated_exit_reason"] == "net_target_limit_assumed_filled"


def test_net_target_outcome_preopen_enters_at_regular_open():
    alert = datetime(2026, 7, 29, 13, 0, tzinfo=UTC)
    market_open = datetime(2026, 7, 29, 13, 30, tzinfo=UTC)
    bars = [
        {"t": (alert + timedelta(minutes=5)).isoformat(), "o": 8, "h": 9, "l": 7, "c": 8, "v": 100},
        {"t": market_open.isoformat(), "o": 10, "h": 10.2, "l": 9.8, "c": 10.1, "v": 100},
        {"t": (market_open + timedelta(minutes=1)).isoformat(), "o": 10.1, "h": 10.4, "l": 10.0, "c": 10.3, "v": 100},
    ]
    result = calculate_net_target_outcome(
        scan_type="preopen", signal_at=alert, signal_price=8,
        market_open_at=market_open, target_net_pct=3.0,
        cost_buffer_pct=0.5, bars=bars,
    )
    assert result["entry_price"] == 10
    assert result["entry_source"] == "first_regular_session_bar_open_proxy"


def test_model_stays_research_without_history():
    model = EmpiricalContinuationModel(
        [], model_version="test", current_trade_date=datetime(2026, 7, 2, tzinfo=UTC),
        target_net_pct=3.0, cost_buffer_pct=0.5, min_effective_samples=30,
        min_distinct_dates=10, max_neighbours=75, min_probability=.65,
        min_lower_bound=.55, min_expected_net_return_pct=1.0,
        max_probability_loss_5pct=.25, recency_half_life_days=60,
        exclude_same_symbol=True,
    )
    pred = model.predict({"scan_type":"midday", "symbol":"ABC", "signal_value":20,
                          "price":2, "details":{"coarse_metrics":{"coarse_volume":10000,
                          "coarse_range_pct":5, "coarse_minute_rv":.1}}})
    assert pred.decision == "research"
    assert "no_prior_calibration_examples" in pred.reasons


def test_net_target_outcome_stop_precedes_later_target():
    start = datetime(2026, 7, 29, 16, 0, tzinfo=UTC)
    bars = [
        {"t": start.isoformat(), "o": 10, "h": 10.1, "l": 9.4, "c": 9.6, "v": 100},
        {"t": (start + timedelta(minutes=1)).isoformat(), "o": 9.6, "h": 10.5, "l": 9.5, "c": 10.4, "v": 100},
    ]
    result = calculate_net_target_outcome(
        scan_type="midday", signal_at=start, signal_price=10,
        market_open_at=start - timedelta(hours=2), target_net_pct=3.0,
        cost_buffer_pct=0.5, bars=bars, stop_loss_pct=5.0,
    )
    assert result["target_hit"] is False
    assert result["stop_hit"] is True
    assert result["success_net_target"] is False
    assert result["net_return_pct"] == pytest.approx(-5.5)
    assert result["simulated_exit_reason"] == "stop_loss_assumed_filled"


def test_net_target_outcome_same_bar_assumes_stop_first():
    start = datetime(2026, 7, 29, 16, 0, tzinfo=UTC)
    bars = [
        {"t": start.isoformat(), "o": 10, "h": 10.5, "l": 9.4, "c": 10.1, "v": 100},
    ]
    result = calculate_net_target_outcome(
        scan_type="midday", signal_at=start, signal_price=10,
        market_open_at=start - timedelta(hours=2), target_net_pct=3.0,
        cost_buffer_pct=0.5, bars=bars, stop_loss_pct=5.0,
    )
    assert result["stop_hit"] is True
    assert result["target_hit"] is False
