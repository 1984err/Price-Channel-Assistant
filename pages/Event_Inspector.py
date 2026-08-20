from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from interactive_chart import render_price_chart
from journal import current_boundary_events, passive_event_details
from lane_detection import add_channel
from market_data import load_market

st.set_page_config(page_title="Event Inspector", page_icon="PCA", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #213564}
[data-testid="stSidebarNav"]{display:none}
[data-testid="stMetric"]{background:#0b1020;border:1px solid #24345e;border-radius:12px;padding:12px}
</style>""", unsafe_allow_html=True)

with st.sidebar:
    st.page_link("app.py", label="Strategy Report", icon="🏠")
    st.page_link("pages/Boundary_Opportunities.py", label="Trade Watchlist", icon="🎯")
    st.page_link("pages/Trade_Simulator.py", label="Strategy Lab", icon="🧪")

st.title("Event Inspector")
st.caption("Optional visual verification of a frozen event. Research results come from stored data, not this rendered chart.")
st.warning("This chart uses completed Hyperliquid API candles. Hyperliquid’s trading screen includes the forming candle, so its latest price and apparent line contact can differ.")

requested = st.query_params.get("opportunity_event")
events = current_boundary_events()
event_ids = events.event_id.astype(int).tolist() if not events.empty else []
try:
    requested_id = int(requested) if requested else None
except (TypeError, ValueError):
    requested_id = None
if requested_id and requested_id not in event_ids:
    event_ids.insert(0, requested_id)
if not event_ids:
    st.info("No current or linked event is available to inspect.")
    st.stop()

event_id = st.selectbox("Saved event", event_ids, index=event_ids.index(requested_id) if requested_id in event_ids else 0)
details = passive_event_details(int(event_id))
if not details:
    st.error("This saved event is no longer available.")
    st.stop()

summary = st.columns(5)
summary[0].metric("Market", details["ticker"])
summary[1].metric("Timeframe", details["interval"])
summary[2].metric("Boundary", details["side"])
summary[3].metric("Channel", details["direction"])
summary[4].metric("Distance", f"{float(details['distance_atr']):.2f} ATR")

if not details.get("proposal"):
    st.info("This older event did not preserve channel geometry, so no chart can be reconstructed.")
    st.stop()

if st.button("Load optional verification chart", type="primary"):
    with st.spinner("Loading completed candles from Hyperliquid..."):
        try:
            snapshot = load_market(details["ticker"], "Hyperliquid", details["interval"])
            frame = add_channel(snapshot.candles, details["proposal"]).tail(220)
            fig = go.Figure(go.Candlestick(
                x=frame.time, open=frame.open, high=frame.high, low=frame.low, close=frame.close,
                increasing_line_color="#65ff30", decreasing_line_color="#a43bff",
                increasing_fillcolor="#65ff30", decreasing_fillcolor="#a43bff", name=details["ticker"],
            ))
            fig.add_trace(go.Scatter(x=frame.time, y=frame.boundary, name="Touched boundary",
                                     line={"width": 3, "color": "#8cff43"}))
            fig.add_trace(go.Scatter(x=frame.time, y=frame.opposite_boundary, name="Opposite boundary",
                                     line={"width": 2, "color": "#39baff"}))
            fig.update_layout(height=520, template="plotly_dark", paper_bgcolor="#000", plot_bgcolor="#000",
                              xaxis_rangeslider_visible=False, margin=dict(l=10, r=10, t=20, b=10))
            render_price_chart(fig, f"event-{event_id}")
            latest = pd.to_datetime(frame.iloc[-1].time, utc=True)
            st.caption(f"Latest completed candle: {latest.strftime('%Y-%m-%d %H:%M UTC')} · Frozen event channel #{event_id}")
        except Exception as exc:
            st.error(f"Could not load the optional chart: {exc}")
