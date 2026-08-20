import pandas as pd
import json

from trade_simulator import chronological_validation, discover_patterns, performance, simulate_history


def events(count=40):
    winning = int(count * .75)
    return pd.DataFrame({
        "event_id": range(count), "ticker": [f"A{i % 8}" for i in range(count)],
        "started_at": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
        "status": "complete", "timeframes": "15m", "zone_side": "Lower", "directions": "Rising",
        "asset_class": "crypto", "liquidity_group": "high", "reference_atr": 2.0, "zone_center": 100.0,
        "max_inward_move_atr": [1.0] * winning + [.1] * (count - winning),
        "max_outward_move_atr": [.1] * winning + [1.0] * (count - winning),
        "contact_cvd_share_median": [.2 if i < count / 2 else -.2 for i in range(count)],
        "contact_open_interest_change_pct_median": [.1] * count,
        "contact_book_imbalance_median": [.1] * count, "contact_spread_bps_median": [1.0] * count,
        "volume_percentile": [.9] * count,
    })


def test_history_simulation_uses_excursions_and_rr():
    stats = performance(simulate_history(events(), stop_atr=.5, rr_ratio=1.5, trade_value=1000))
    assert stats["trades"] == 40 and stats["win_rate"] == .75 and stats["expectancy_r"] == .875


def test_both_levels_hit_is_ambiguous_not_assumed_win():
    frame = events(1); frame["max_inward_move_atr"] = 2; frame["max_outward_move_atr"] = 2
    stats = performance(simulate_history(frame, stop_atr=.5, rr_ratio=1.5, trade_value=1000))
    assert stats["trades"] == 0 and stats["ambiguous"] == 1


def test_opposite_boundary_target_uses_each_channels_width():
    frame = events(2)
    frame["channel_json"] = [json.dumps({"opposite_offset": 3.0}),
                             json.dumps({"opposite_offset": 1.0})]
    frame["max_inward_move_atr"] = [1.4, .6]
    frame["max_outward_move_atr"] = [.1, .1]
    result = simulate_history(frame, stop_atr=.5, rr_ratio=3, trade_value=1000,
                              target_mode="Opposite channel boundary")
    assert result.target_atr.tolist() == [1.5, .5]
    assert result.sim_result.tolist() == ["Unresolved", "Win"]


def test_validation_is_chronological_and_pattern_search_runs():
    simulated = simulate_history(events(), stop_atr=.5, rr_ratio=1.5, trade_value=1000)
    first, later = chronological_validation(simulated)
    assert first["trades"] == 28 and later["trades"] == 12
    assert discover_patterns(events(), stop_atr=.5, rr_ratio=1.5, trade_value=1000)
