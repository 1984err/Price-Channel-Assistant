from __future__ import annotations

import pandas as pd
import streamlit as st

from journal import current_boundary_events, passive_event_dataset
from opportunity_scanner import build_opportunities
from research_service import request_scan, service_status


st.set_page_config(page_title="Boundary Opportunities", page_icon="PCA", layout="wide")
st.markdown("""
<style>
.stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"], [data-testid="stSidebar"] {background:#000}
[data-testid="stMetric"] {background:#0b1020;border:1px solid #24345e;border-radius:12px;padding:12px}
</style>
""", unsafe_allow_html=True)

with st.sidebar:
    st.page_link("app.py", label="Channel Assistant", icon="🏠")
    st.page_link("pages/Boundary_Opportunities.py", label="Boundary Opportunities", icon="🎯")
    st.page_link("pages/Pattern_Research.py", label="Pattern Research", icon="📊")
    st.divider()

st.title("Boundary Opportunities")
st.caption("Assets currently interacting with a detected channel boundary. Projections use the same collected evidence as the chart analyzer.")

status = service_status()
top_left, top_middle, top_right = st.columns([2, 2, 1])
top_left.metric("Collector", "Running" if status["running"] else "Stopped")
top_middle.metric("Last full scan", pd.to_datetime(status.get("last_scan"), utc=True, errors="coerce").strftime("%H:%M UTC") if status.get("last_scan") else "Waiting")
if top_right.button("Scan now", type="primary", width="stretch"):
    ok, message = request_scan()
    (st.success if ok else st.error)(message)

current = current_boundary_events()
research = passive_event_dataset()
opportunities = build_opportunities(current, research)

with st.sidebar:
    st.header("Filter opportunities")
    timeframe = st.selectbox("Timeframe", ["All", "15m", "4h", "1d"])
    boundary = st.selectbox("Boundary", ["Either", "Upper", "Lower"])
    maximum_distance = st.slider("Maximum distance (ATR)", 0.0, 0.75, 0.75, 0.05)
    minimum_sample = st.number_input("Minimum comparable events", min_value=0, value=0, step=5)
    sort_by = st.selectbox("Sort by", ["Highest projection", "Closest boundary", "Most evidence", "Asset"])

filtered = opportunities.copy()
if not filtered.empty:
    if timeframe != "All":
        filtered = filtered[filtered.Timeframe.eq(timeframe)]
    if boundary != "Either":
        filtered = filtered[filtered.Boundary.eq(boundary)]
    filtered = filtered[
        filtered["Distance (ATR)"].le(maximum_distance)
        & filtered["Comparable events"].ge(int(minimum_sample))
    ]
    if sort_by == "Highest projection":
        filtered = filtered.sort_values("Projection", ascending=False, na_position="last")
    elif sort_by == "Closest boundary":
        filtered = filtered.sort_values("Distance (ATR)")
    elif sort_by == "Most evidence":
        filtered = filtered.sort_values("Comparable events", ascending=False)
    else:
        filtered = filtered.sort_values("Asset")

st.metric("Current opportunities", len(filtered))
if filtered.empty:
    st.info("No recently scanned assets match these boundary filters. Try Scan now, widen the distance, or choose another timeframe.")
else:
    display = filtered.copy()
    display["Projection"] = display["Projection"].map(lambda value: "Insufficient evidence" if pd.isna(value) else f"{value:.0%}")
    display["Distance (ATR)"] = display["Distance (ATR)"].map(lambda value: f"{value:.2f}")
    display["Last checked"] = display["Last checked"].dt.strftime("%Y-%m-%d %H:%M UTC")
    selection = st.dataframe(
        display, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
        column_order=["Asset", "Timeframe", "Boundary", "Status", "Bias", "Projection",
                      "Distance (ATR)", "Comparable events", "Evidence", "Last checked"],
    )
    selected_rows = selection.selection.rows
    if selected_rows:
        selected = filtered.iloc[selected_rows[0]]
        if st.button(f"Open {selected['Asset']} {selected['Timeframe']} in Channel Assistant", type="primary"):
            st.session_state["opportunity_ticker"] = selected["Asset"]
            st.session_state["opportunity_timeframe"] = selected["Timeframe"]
            st.switch_page("app.py")

st.caption("Projection is a descriptive historical estimate, not a guaranteed trade probability. Assets without enough comparable events remain visible but are labeled insufficient evidence.")
