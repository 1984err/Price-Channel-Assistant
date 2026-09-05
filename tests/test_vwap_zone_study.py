import pandas as pd

import journal
import vwap_zone_study


def _candles() -> pd.DataFrame:
    times = pd.date_range("2026-01-01", periods=40, freq="15min", tz="UTC")
    close = [100.0] * 39 + [97.0]
    return pd.DataFrame({
        "time": times, "open": close, "high": [value + .2 for value in close],
        "low": [value - .2 for value in close], "close": close, "volume": [1000.0] * 40,
    })


def test_detects_completed_lower_band_cross():
    result = vwap_zone_study.levels(_candles())
    assert result is not None
    assert result["crossed"] is True
    assert result["vwap"] > result["lower_band"]
    assert result["atr"] > 0


def test_records_only_one_event_per_episode(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "study.db")
    created, _ = vwap_zone_study.record_scan("TEST", _candles(), 97.0, {"of_30s_sell_share": .7})
    duplicate, _ = vwap_zone_study.record_scan("TEST", _candles(), 96.5, {"of_30s_sell_share": .6})
    assert created is True
    assert duplicate is False
    assert vwap_zone_study.study_summary()["events"] == 1
    assert vwap_zone_study.study_summary()["observations"] == 1
