import pandas as pd

from guidance import estimate_guidance


def dataset() -> pd.DataFrame:
    rows = []
    outcomes = ["strong rejection"] * 6 + ["strong breakthrough"] * 3 + ["chop/control"]
    for index, outcome in enumerate(outcomes):
        rows.append({
            "event_id": index, "captured_at": f"2026-01-{index + 1:02d}", "ticker": "BTC",
            "timeframes": "15m", "zone_side": "Upper", "directions": "Rising",
            "distance_atr": .2, "outcome": outcome, "source": "price_backfill",
            "cvd_share": None, "open_interest_change_pct": None,
            "book_imbalance": None, "spread_bps": None,
        })
    return pd.DataFrame(rows)


def test_guidance_is_timeframe_and_side_specific():
    estimate = estimate_guidance(
        dataset(), ticker="BTC", timeframe="15m", side="Upper",
        direction="Rising", distance_atr=.2,
    )
    assert estimate["available"]
    assert estimate["events"] == 10
    probabilities = {row["Outcome"]: row["Estimate"] for row in estimate["rows"]}
    assert probabilities["Rejection"] > probabilities["Breakthrough"] > probabilities["Unresolved / chop"]
    assert abs(sum(probabilities.values()) - 1) < 1e-9


def test_guidance_withholds_when_no_comparable_events_exist():
    estimate = estimate_guidance(
        dataset(), ticker="BTC", timeframe="1d", side="Lower",
        direction="Falling", distance_atr=.2,
    )
    assert not estimate["available"]
