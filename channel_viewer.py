from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

from lane_detection import propose_neutral_lanes


INTERVAL_DELTA = {
    "15m": pd.Timedelta(minutes=15), "1h": pd.Timedelta(hours=1),
    "4h": pd.Timedelta(hours=4), "8h": pd.Timedelta(hours=8), "1d": pd.Timedelta(days=1),
}


def select_channel(candles: pd.DataFrame, lookback: int, slope: str = "Automatic") -> dict:
    proposals = propose_neutral_lanes(candles, limit=12, lookback=lookback)
    if slope != "Automatic":
        filtered = [proposal for proposal in proposals if proposal["channel_direction"] == slope]
        if not filtered:
            raise ValueError(f"No stable {slope.lower()} channel was found in this chart window.")
        proposals = filtered
    return max(proposals, key=lambda proposal: float(proposal["rank_score"]))


def _project(proposal: dict, times: pd.Series | pd.DatetimeIndex) -> pd.Series:
    first_time, second_time = pd.Timestamp(proposal["anchor1_time"]), pd.Timestamp(proposal["anchor2_time"])
    elapsed = (second_time - first_time).total_seconds()
    if not elapsed:
        raise ValueError("The selected channel anchors have no time separation.")
    slope = (float(proposal["anchor2_price"]) - float(proposal["anchor1_price"])) / elapsed
    values = [float(proposal["anchor1_price"]) + slope * (pd.Timestamp(item) - first_time).total_seconds()
              for item in times]
    return pd.Series(values, index=range(len(values)), dtype=float)


def channel_figure(candles: pd.DataFrame, proposal: dict, timeframe: str, lookback: int) -> go.Figure:
    frame = candles.sort_values("time").tail(lookback).copy().reset_index(drop=True)
    extension = pd.date_range(
        pd.Timestamp(frame.time.iloc[-1]) + INTERVAL_DELTA[timeframe],
        periods=20, freq=INTERVAL_DELTA[timeframe],
    )
    line_times = pd.DatetimeIndex(frame.time).append(extension)
    line_times = line_times[line_times >= pd.Timestamp(proposal["anchor1_time"])]
    primary = _project(proposal, line_times)
    opposite = primary + float(proposal["opposite_offset"])
    midpoint = (primary + opposite) / 2
    lower = pd.concat([primary, opposite], axis=1).min(axis=1)
    upper = pd.concat([primary, opposite], axis=1).max(axis=1)

    figure = go.Figure()
    figure.add_trace(go.Candlestick(
        x=frame.time, open=frame.open, high=frame.high, low=frame.low, close=frame.close,
        name="Price", increasing_line_color="#65f34f", decreasing_line_color="#ec3cff",
        increasing_fillcolor="#65f34f", decreasing_fillcolor="#7b2cff",
    ))
    figure.add_trace(go.Scatter(
        x=line_times, y=upper, mode="lines", name="Upper channel",
        line={"color": "#86f85a", "width": 2.5},
    ))
    figure.add_trace(go.Scatter(
        x=line_times, y=lower, mode="lines", name="Lower channel",
        line={"color": "#37adff", "width": 2.5}, fill="tonexty",
        fillcolor="rgba(55,173,255,.06)",
    ))
    figure.add_trace(go.Scatter(
        x=line_times, y=midpoint, mode="lines", name="Channel midpoint",
        line={"color": "rgba(190,200,225,.45)", "width": 1, "dash": "dot"},
    ))
    figure.add_trace(go.Scatter(
        x=[proposal["anchor1_time"], proposal["anchor2_time"]],
        y=[proposal["anchor1_price"], proposal["anchor2_price"]],
        mode="markers", name="Channel anchors",
        marker={"size": 8, "color": "#ff4fd8", "line": {"color": "#fff", "width": 1}},
    ))
    figure.update_layout(
        height=640, margin={"l": 20, "r": 70, "t": 20, "b": 35},
        paper_bgcolor="#000", plot_bgcolor="#000", font={"color": "#dfe6f7"},
        hovermode="x unified", dragmode="pan", showlegend=True,
        legend={"orientation": "h", "y": 1.02, "x": 0},
        xaxis={"rangeslider": {"visible": False}, "showgrid": False, "spikemode": "across"},
        yaxis={"side": "right", "showgrid": True, "gridcolor": "rgba(100,120,160,.12)",
               "fixedrange": False, "showspikes": True, "spikecolor": "#9fb2db", "spikedash": "dot"},
    )
    return figure
