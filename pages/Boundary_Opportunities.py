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
[data-testid="stSidebarNav"] {display:none}
.analyze-link {display:inline-block;padding:.45rem .75rem;border:1px solid #e52cdd;border-radius:.55rem;
background:#171025;color:#fff !important;text-decoration:none;font-weight:600}
.analyze-link:hover {background:#e52cdd}
</style>
""", unsafe_allow_html=True)

with st.sidebar:
    st.page_link("app.py", label="Strategy Report", icon="🏠")
    st.page_link("pages/Boundary_Opportunities.py", label="Trade Watchlist", icon="🎯")
    st.page_link("pages/Trade_Simulator.py", label="Strategy Lab", icon="🧪")
    st.divider()

st.title("Trade Watchlist")
st.caption("Markets currently touching a channel boundary, ranked by the evidence behind the trade.")

status = service_status()
top_left, top_middle, top_right = st.columns([2, 2, 1])
top_left.metric("Collector", "Running" if status["running"] else "Stopped")
top_middle.metric("Last full scan", pd.to_datetime(status.get("last_scan"), utc=True, errors="coerce").strftime("%H:%M UTC") if status.get("last_scan") else "Waiting")
if top_right.button("Scan now", type="primary", width="stretch"):
    ok, message = request_scan()
    (st.success if ok else st.error)(message)

@st.cache_data(ttl=60, show_spinner="Updating the watchlist...")
def load_opportunities() -> pd.DataFrame:
    return build_opportunities(current_boundary_events(), passive_event_dataset())

opportunities = load_opportunities()

with st.sidebar:
    st.header("Choose what to show")
    with st.form("opportunity_filters"):
        timeframe = st.selectbox("Timeframe", ["All", "15m", "4h", "1d"])
        boundary = st.selectbox("Boundary", ["Either", "Upper", "Lower"])
        maximum_distance = st.slider("How close to the boundary", 0.0, 0.75, 0.75, 0.05)
        minimum_sample = st.number_input("Minimum previous examples", min_value=0, value=0, step=5)
        evidence = st.selectbox("Evidence quality", ["All", "Higher evidence", "Exploratory", "Unfiltered", "Conflict"])
        sort_by = st.selectbox("Sort by", ["Best research match", "Highest projection", "Closest boundary", "Most evidence", "Asset"])
        st.form_submit_button("Apply filters", type="primary", width="stretch")

filtered = opportunities.copy()
if not filtered.empty:
    if timeframe != "All":
        filtered = filtered[filtered.Timeframe.eq(timeframe)]
    if boundary != "Either":
        filtered = filtered[filtered.Boundary.eq(boundary)]
    if evidence != "All":
        filtered = filtered[filtered["Research tier"].eq(evidence)]
    filtered = filtered[
        filtered["Distance (ATR)"].le(maximum_distance)
        & filtered["Comparable events"].ge(int(minimum_sample))
    ]
    if sort_by == "Best research match":
        filtered = filtered.sort_values(["_Tier Rank", "Projection", "Distance (ATR)"], ascending=[False, False, True], na_position="last")
    elif sort_by == "Highest projection":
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
    try:
        port = int((__import__("pathlib").Path(__file__).resolve().parents[1] / ".channel-edge.port").read_text().strip())
    except (OSError, ValueError):
        port = 8510
    display["Open"] = display["_Event ID"].map(
        lambda event_id: f"http://127.0.0.1:{port}/Event_Inspector?opportunity_event={int(event_id)}"
    )
    display["Projection"] = display["Projection"].map(lambda value: "Insufficient evidence" if pd.isna(value) else f"{value:.0%}")
    display["Distance (ATR)"] = display["Distance (ATR)"].map(lambda value: f"{value:.2f}")
    display["Last checked"] = display["Last checked"].dt.strftime("%Y-%m-%d %H:%M UTC")
    headers = st.columns([.8, 1.0, .6, .8, 1.0, .9, .7, .8, 1.1, 1.7])
    for column, label in zip(headers, (
        "Open", "Asset", "Timeframe", "Boundary", "Status", "Bias",
        "Projection", "Distance", "Research", "Timeframe context",
    )):
        column.markdown(f"**{label}**")
    for _, row in display.iterrows():
        columns = st.columns([.8, 1.0, .6, .8, 1.0, .9, .7, .8, 1.1, 1.7])
        columns[0].markdown(
        f'<a class="analyze-link" href="{row["Open"]}" target="_self">Inspect</a>',
            unsafe_allow_html=True,
        )
        columns[1].markdown(f"**{row['Asset']}**")
        columns[2].write(row["Timeframe"])
        columns[3].write(row["Boundary"])
        columns[4].write(row["Status"])
        columns[5].write(row["Bias"])
        columns[6].write(row["Projection"])
        columns[7].write(row["Distance (ATR)"])
        columns[8].write(f"{row['Research tier']} · n={row['Comparable events']}")
        columns[9].write(f"{row['Timeframe relationship']}: {row['Timeframe context']}")

st.caption("All current boundary interactions remain visible. Research evidence changes ranking, not eligibility. Conflicting same-timeframe structures have their projection withheld.")
