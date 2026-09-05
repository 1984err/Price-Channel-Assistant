from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


ENGINE_CATALOG: dict[str, dict[str, Any]] = {
    "band_mean_reversion": {
        "name": "Band excursion and mean reversion",
        "purpose": "Test whether excursions beyond VWAP, Bollinger or Keltner bands revert under defined conditions.",
        "events": ["close outside band", "re-entry inside band"],
        "references": ["VWAP", "Bollinger Bands", "Keltner Channels"],
        "controls": "Matched non-event bars from the same market, volatility regime and UTC session.",
        "measurements": ["excursion depth in ATR", "band width", "trend slope", "volume z-score",
                         "realized volatility", "order flow", "open interest", "funding", "liquidity"],
    },
    "compression_breakout": {
        "name": "Compression and breakout",
        "purpose": "Test whether volatility compression followed by a range break produces continuation after costs.",
        "events": ["Bollinger bandwidth compression", "Donchian range break"],
        "references": ["Bollinger bandwidth", "Donchian Channels", "ATR"],
        "controls": "Matched range breaks without prior compression and matched compressed periods without a break.",
        "measurements": ["compression percentile", "break distance in ATR", "volume z-score", "ADX",
                         "trend slope", "order flow", "open interest", "funding", "liquidity"],
    },
    "reference_reaction": {
        "name": "Reference cross and reclaim",
        "purpose": "Test crosses, reclaims and rejected crosses around causal EMA, SMA or rolling VWAP references.",
        "events": ["cross above or below", "reclaim after remaining beyond the reference"],
        "references": ["EMA", "SMA", "rolling VWAP"],
        "controls": "Same-market approaches to the same reference that did not cross, matched by session, trend and volatility.",
        "measurements": ["distance in ATR", "reference slope", "volume z-score", "realized volatility", "order flow"],
    },
    "momentum_continuation": {
        "name": "Momentum continuation",
        "purpose": "Test whether a frozen multi-bar move continues or reverses after costs.",
        "events": ["return threshold crossed"],
        "references": ["multi-bar return", "ATR-normalized displacement", "ADX"],
        "controls": "Same-direction moves below the event threshold, matched by session, trend and volatility.",
        "measurements": ["lookback return", "ATR displacement", "ADX", "volume z-score", "liquidity"],
    },
    "relative_strength": {
        "name": "Relative strength divergence",
        "purpose": "Test whether an asset's return relative to a frozen benchmark predicts continuation or convergence.",
        "events": ["relative return threshold crossed"],
        "references": ["BTC or selected benchmark return"],
        "controls": "Same asset-direction moves with neutral relative return, matched by session and volatility.",
        "measurements": ["asset return", "benchmark return", "relative return", "volume z-score", "correlation"],
    },
    "volume_participation": {
        "name": "Volume and participation event",
        "purpose": "Test whether unusually high completed-candle participation changes continuation or reversion outcomes.",
        "events": ["volume z-score crossed with a minimum price displacement"],
        "references": ["rolling volume distribution", "ATR displacement"],
        "controls": "Similar price moves without unusual volume, matched by session, trend and volatility.",
        "measurements": ["volume z-score", "price displacement", "trade count", "realized volatility", "order flow"],
    },
    "condition_sequence": {
        "name": "Multi-condition sequence",
        "purpose": "Test whether one completed-candle condition followed by another within a frozen window changes later outcomes.",
        "events": ["step one becomes true", "step two becomes true within the allowed bars"],
        "references": ["Any causal candle feature already in the catalog"],
        "controls": "The same second condition without the first condition in its preceding window, matched by session, trend and volatility.",
        "measurements": ["sequence delay", "step-one value", "step-two value", "ATR", "volume", "trend", "volatility"],
    },
    "orderflow_transition": {
        "name": "Prospective order-flow transition",
        "purpose": "Test whether a frozen change in aggressive flow, visible liquidity or spread precedes a directional move.",
        "events": ["live order-flow measurement crosses a fixed threshold"],
        "references": ["Hyperliquid WebSocket trades and visible order book"],
        "controls": "Same-market ordinary live windows without the threshold crossing, later matched by UTC session, activity and volatility.",
        "measurements": ["taker imbalance", "trade notional", "price impact", "spread", "bid/ask depth change", "liquidity added or removed"],
        "historical_support": False,
    },
}

# Small, causal and asset-comparable discovery catalog. Searches are limited to
# these completed-bar measurements and never receive validation outcomes.
CAUSAL_DISCOVERY_FEATURES: dict[str, str] = {
    "ema_slope_atr": "Trend slope normalized by recent range",
    "bollinger_width_atr": "Band width normalized by recent range",
    "volume_zscore": "Unusual completed-candle volume",
    "realized_volatility_ratio": "Recent volatility versus its prior local norm",
    "return_5": "Five-bar return",
    "displacement_5_atr": "Five-bar movement normalized by recent range",
    "rsi_14": "Fourteen-bar relative strength",
    "macd_histogram_atr": "MACD separation normalized by recent range",
    "stochastic_14": "Close location within its recent range",
    "adx_14": "Directional-trend strength",
    "excursion_atr": "Distance outside a studied band",
    "break_distance_atr": "Distance beyond a studied range",
}


def add_research_features(candles: pd.DataFrame, lookback: int = 20) -> pd.DataFrame:
    """Create causal candle features; every reference uses current or earlier completed bars."""
    required = {"open", "high", "low", "close", "volume"}
    missing = required.difference(candles.columns)
    if missing:
        raise ValueError("Missing candle columns: " + ", ".join(sorted(missing)))
    frame = candles.copy()
    for column in required:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    close, high, low, volume = frame.close, frame.high, frame.low, frame.volume
    previous = close.shift(1)
    true_range = pd.concat([(high - low), (high - previous).abs(), (low - previous).abs()], axis=1).max(axis=1)
    frame["atr"] = true_range.rolling(lookback, min_periods=lookback).mean()
    frame["ema"] = close.ewm(span=lookback, adjust=False, min_periods=lookback).mean()
    frame["sma"] = close.rolling(lookback, min_periods=lookback).mean()
    typical = (high + low + close) / 3
    rolling_volume = volume.rolling(lookback, min_periods=lookback).sum().replace(0, np.nan)
    frame["rolling_vwap"] = typical.mul(volume).rolling(lookback, min_periods=lookback).sum() / rolling_volume
    frame["ema_slope_atr"] = frame.ema.diff(5) / frame.atr.replace(0, np.nan)

    mean = close.rolling(lookback, min_periods=lookback).mean()
    deviation = close.rolling(lookback, min_periods=lookback).std(ddof=0)
    frame["bollinger_mid"] = mean
    frame["bollinger_upper"] = mean + 2 * deviation
    frame["bollinger_lower"] = mean - 2 * deviation
    frame["bollinger_width_atr"] = (frame.bollinger_upper - frame.bollinger_lower) / frame.atr.replace(0, np.nan)
    frame["bandwidth_percentile"] = frame.bollinger_width_atr.rolling(100, min_periods=40).rank(pct=True)

    frame["keltner_mid"] = frame.ema
    frame["keltner_upper"] = frame.ema + 1.5 * frame.atr
    frame["keltner_lower"] = frame.ema - 1.5 * frame.atr
    # Shift the Donchian reference so the breakout candle cannot define its own threshold.
    frame["donchian_upper"] = high.shift(1).rolling(lookback, min_periods=lookback).max()
    frame["donchian_lower"] = low.shift(1).rolling(lookback, min_periods=lookback).min()

    volume_mean = volume.rolling(lookback, min_periods=lookback).mean()
    volume_std = volume.rolling(lookback, min_periods=lookback).std(ddof=0).replace(0, np.nan)
    frame["volume_zscore"] = (volume - volume_mean) / volume_std
    returns = close.pct_change()
    frame["realized_volatility"] = returns.rolling(lookback, min_periods=lookback).std(ddof=0)
    prior_volatility = frame.realized_volatility.shift(1).rolling(100, min_periods=40).median()
    frame["realized_volatility_ratio"] = frame.realized_volatility / prior_volatility.replace(0, np.nan)
    frame["return_5"] = close.pct_change(5)
    frame["displacement_5_atr"] = close.diff(5) / frame.atr.replace(0, np.nan)
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).rolling(14, min_periods=14).mean().replace(0, np.nan)
    frame["rsi_14"] = 100 - 100 / (1 + gain / loss)
    ema_12 = close.ewm(span=12, adjust=False, min_periods=26).mean()
    ema_26 = close.ewm(span=26, adjust=False, min_periods=26).mean()
    frame["macd"] = ema_12 - ema_26
    frame["macd_signal"] = frame.macd.ewm(span=9, adjust=False, min_periods=9).mean()
    frame["macd_histogram"] = frame.macd - frame.macd_signal
    frame["macd_histogram_atr"] = frame.macd_histogram / frame.atr.replace(0, np.nan)
    rolling_low = low.rolling(14, min_periods=14).min()
    rolling_high = high.rolling(14, min_periods=14).max()
    frame["stochastic_14"] = 100 * (close - rolling_low) / (rolling_high - rolling_low).replace(0, np.nan)
    up_move, down_move = high.diff(), -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=frame.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=frame.index)
    plus_di = 100 * plus_dm.rolling(14, min_periods=14).mean() / frame.atr.replace(0, np.nan)
    minus_di = 100 * minus_dm.rolling(14, min_periods=14).mean() / frame.atr.replace(0, np.nan)
    frame["adx_14"] = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)).rolling(14, min_periods=14).mean()
    return frame


def band_excursion_events(candles: pd.DataFrame, reference: str = "bollinger") -> pd.DataFrame:
    frame = add_research_features(candles)
    if reference not in {"bollinger", "keltner"}:
        raise ValueError("Band reference must be bollinger or keltner")
    lower, upper = f"{reference}_lower", f"{reference}_upper"
    crossed_lower = frame.close.lt(frame[lower]) & frame.close.shift(1).ge(frame[lower].shift(1))
    crossed_upper = frame.close.gt(frame[upper]) & frame.close.shift(1).le(frame[upper].shift(1))
    selected = frame.loc[crossed_lower | crossed_upper].copy()
    selected["side"] = np.where(crossed_lower.loc[selected.index], "lower", "upper")
    selected["reference"] = reference
    selected["excursion_atr"] = np.where(
        selected.side.eq("lower"),
        (selected[lower] - selected.close) / selected.atr,
        (selected.close - selected[upper]) / selected.atr,
    )
    return selected


def compression_breakout_events(candles: pd.DataFrame, compression_percentile: float = 0.20) -> pd.DataFrame:
    if not 0 < compression_percentile < 1:
        raise ValueError("Compression percentile must be between 0 and 1")
    frame = add_research_features(candles)
    compressed_recently = frame.bandwidth_percentile.shift(1).rolling(5, min_periods=1).min().le(compression_percentile)
    upward = compressed_recently & frame.close.gt(frame.donchian_upper)
    downward = compressed_recently & frame.close.lt(frame.donchian_lower)
    selected = frame.loc[upward | downward].copy()
    selected["direction"] = np.where(upward.loc[selected.index], "up", "down")
    selected["break_distance_atr"] = np.where(
        selected.direction.eq("up"),
        (selected.close - selected.donchian_upper) / selected.atr,
        (selected.donchian_lower - selected.close) / selected.atr,
    )
    return selected


def reference_reaction_events(candles: pd.DataFrame, reference: str = "ema",
                              behavior: str = "cross", side: str = "both") -> pd.DataFrame:
    frame = add_research_features(candles)
    names = {"ema": "ema", "sma": "sma", "vwap": "rolling_vwap"}
    if reference not in names:
        raise ValueError("Reference must be ema, sma or vwap")
    if behavior not in {"cross", "reclaim"} or side not in {"above", "below", "both"}:
        raise ValueError("Unsupported reference behavior or side")
    column = names[reference]
    above = frame.close.gt(frame[column]) & frame.close.shift(1).le(frame[column].shift(1))
    below = frame.close.lt(frame[column]) & frame.close.shift(1).ge(frame[column].shift(1))
    if behavior == "reclaim":
        above &= frame.close.shift(2).lt(frame[column].shift(2))
        below &= frame.close.shift(2).gt(frame[column].shift(2))
    mask = above if side == "above" else below if side == "below" else above | below
    selected = frame.loc[mask].copy()
    selected["reference"] = reference
    selected["cross_side"] = np.where(above.loc[selected.index], "above", "below")
    selected["distance_atr"] = (selected.close - selected[column]).abs() / selected.atr
    return selected


def momentum_events(candles: pd.DataFrame, lookback: int = 5, threshold: float = .02,
                    side: str = "both") -> pd.DataFrame:
    if lookback < 1 or threshold <= 0 or side not in {"up", "down", "both"}:
        raise ValueError("Invalid momentum event parameters")
    frame = add_research_features(candles)
    returns = frame.close.pct_change(lookback)
    prior = returns.shift(1)
    upward = returns.ge(threshold) & prior.lt(threshold)
    downward = returns.le(-threshold) & prior.gt(-threshold)
    mask = upward if side == "up" else downward if side == "down" else upward | downward
    selected = frame.loc[mask].copy()
    selected["event_return"] = returns.loc[selected.index]
    selected["momentum_side"] = np.where(upward.loc[selected.index], "up", "down")
    return selected


def volume_participation_events(candles: pd.DataFrame, volume_zscore: float = 2.0,
                                minimum_displacement_atr: float = .5) -> pd.DataFrame:
    if volume_zscore <= 0 or minimum_displacement_atr < 0:
        raise ValueError("Invalid participation event parameters")
    frame = add_research_features(candles)
    displacement = (frame.close - frame.open) / frame.atr.replace(0, np.nan)
    mask = (frame.volume_zscore.ge(volume_zscore)
            & frame.volume_zscore.shift(1).fillna(-np.inf).lt(volume_zscore)
            & displacement.abs().ge(minimum_displacement_atr))
    selected = frame.loc[mask].copy()
    selected["candle_displacement_atr"] = displacement.loc[selected.index]
    selected["participation_side"] = np.where(displacement.loc[selected.index] >= 0, "up", "down")
    return selected


def relative_strength_events(candles: pd.DataFrame, benchmark: pd.DataFrame, lookback: int = 5,
                             threshold: float = .01, side: str = "both") -> pd.DataFrame:
    if lookback < 1 or threshold <= 0 or side not in {"strong", "weak", "both"}:
        raise ValueError("Invalid relative-strength event parameters")
    frame = add_research_features(candles)
    benchmark_frame = benchmark[["time", "close"]].copy()
    benchmark_frame["time"] = pd.to_datetime(benchmark_frame.time, utc=True)
    benchmark_frame["benchmark_return"] = pd.to_numeric(benchmark_frame.close, errors="coerce").pct_change(lookback)
    frame["time"] = pd.to_datetime(frame.time, utc=True)
    frame = frame.merge(benchmark_frame[["time", "benchmark_return"]], on="time", how="left")
    frame["asset_return"] = frame.close.pct_change(lookback)
    frame["relative_return"] = frame.asset_return - frame.benchmark_return
    prior = frame.relative_return.shift(1)
    strong = frame.relative_return.ge(threshold) & prior.lt(threshold)
    weak = frame.relative_return.le(-threshold) & prior.gt(-threshold)
    mask = strong if side == "strong" else weak if side == "weak" else strong | weak
    selected = frame.loc[mask].copy()
    selected["relative_side"] = np.where(strong.loc[selected.index], "strong", "weak")
    return selected


def condition_mask(frame: pd.DataFrame, condition: dict[str, Any]) -> pd.Series:
    field = str(condition.get("field") or "")
    operator = str(condition.get("operator") or "").lower()
    value = condition.get("value")
    if field not in frame:
        raise ValueError(f"Condition field {field} is unavailable.")
    series = pd.to_numeric(frame[field], errors="coerce")
    if operator == ">":
        mask = series > float(value)
    elif operator == ">=":
        mask = series >= float(value)
    elif operator == "<":
        mask = series < float(value)
    elif operator == "<=":
        mask = series <= float(value)
    elif operator in {"=", "==", "eq"}:
        mask = frame[field].astype(str) == str(value)
    elif operator == "between" and isinstance(value, (list, tuple)) and len(value) == 2:
        mask = series.between(float(value[0]), float(value[1]), inclusive="both")
    else:
        raise ValueError("Unsupported sequence comparison.")
    mask = mask.fillna(False)
    if bool(condition.get("transition", True)):
        mask &= ~mask.shift(1, fill_value=False)
    return mask


def condition_sequence_events(candles: pd.DataFrame, first: dict[str, Any], second: dict[str, Any],
                              within_bars: int = 8) -> pd.DataFrame:
    if within_bars < 1:
        raise ValueError("Sequence window must be positive.")
    frame = add_research_features(candles)
    first_mask = condition_mask(frame, first)
    second_mask = condition_mask(frame, second)
    prior_first = first_mask.shift(1).rolling(within_bars, min_periods=1).max().fillna(0).astype(bool)
    matched = second_mask & prior_first
    selected = frame.loc[matched].copy()
    first_positions = np.flatnonzero(first_mask.to_numpy())
    delays = []
    for position in np.flatnonzero(matched.to_numpy()):
        prior = first_positions[(first_positions < position) & (first_positions >= position - within_bars)]
        delays.append(int(position - prior[-1]) if len(prior) else None)
    selected["sequence_delay_bars"] = delays
    selected["sequence_first_field"] = str(first.get("field"))
    selected["sequence_second_field"] = str(second.get("field"))
    return selected
