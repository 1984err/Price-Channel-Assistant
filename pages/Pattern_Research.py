from __future__ import annotations

import pandas as pd
import streamlit as st

from journal import passive_event_dataset
from pattern_research import developing_patterns, outcome_table, summarize_events


st.set_page_config(page_title="Pattern Research", page_icon="PCA", layout="wide")
st.markdown("""
<style>
.stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"], [data-testid="stSidebar"] {background:#000}
[data-testid="stMetric"] {background:#0b1020;border:1px solid #24345e;border-radius:12px;padding:12px}
[data-testid="stSidebarNav"] {display:none}
.pattern-card {background:#090d18;border:1px solid #24345e;border-radius:14px;padding:18px;margin:10px 0}
.pattern-card h3 {margin:0 0 8px;color:#fff}.muted{color:#9aa8c7}
</style>
""", unsafe_allow_html=True)

st.title("Setup Research")
st.caption("Repeated behavior after price reaches a detected channel boundary. These are research leads, not trade signals.")
with st.sidebar:
    st.page_link("app.py", label="Strategy Report", icon="🏠")
    st.page_link("pages/Boundary_Opportunities.py", label="Trade Watchlist", icon="🎯")
    st.page_link("pages/Trade_Simulator.py", label="Strategy Lab", icon="🧪")
    st.divider()

events = passive_event_dataset(limit=1_000_000)
if events.empty:
    st.warning("No channel-touch events have been collected yet. Keep the collector running or run the historical backfill.")
    st.stop()

events["timeframe"] = events.timeframes.fillna("Unknown").astype(str).str.split(",").str[0].str.strip()
with st.sidebar:
    st.header("Choose the experiments")
    selections = {}
    for column, label in (("timeframe", "Timeframe"), ("zone_side", "Boundary"),
                          ("asset_class", "Asset group"), ("liquidity_group", "Liquidity"),
                          ("ticker", "Market"), ("source", "Data source")):
        values = sorted(value for value in events[column].dropna().astype(str).unique()) if column in events else []
        selections[column] = st.multiselect(label, values)

filtered = events.copy()
for column, values in selections.items():
    if values:
        filtered = filtered[filtered[column].astype(str).isin(values)]

summary = summarize_events(filtered)
completed = summary["sample"]
live_count = int(filtered.source.eq("live").sum()) if "source" in filtered else 0
cols = st.columns(4)
cols[0].metric("Completed experiments", f"{completed:,}")
cols[1].metric("Markets", f"{filtered.ticker.nunique():,}" if "ticker" in filtered else "0")
cols[2].metric("Live metric events", f"{live_count:,}")
cols[3].metric("Most common result", summary["dominant"] or "None", f"{summary['dominant_share']:.0%} of completed")

st.subheader("What happened after contact?")
table = outcome_table(filtered)
if table.empty:
    st.info("No completed experiments match these filters.")
else:
    st.bar_chart(table.set_index("Result")[["Rate"]], horizontal=True, color="#e52cdd")
    display = table.copy()
    display["Rate"] = display["Rate"].map(lambda value: f"{value:.0%}")
    st.dataframe(display, hide_index=True, width="stretch")

st.subheader("Research leads repeated in later data")
st.caption("A visible lead needs at least 30 events across five markets, a meaningful training difference, and the same behavior in the later 30% of its data source.")
show_unconfirmed = st.checkbox("Show unconfirmed leads", value=False)
patterns = developing_patterns(filtered, confirmed_only=not show_unconfirmed)
if not patterns:
    st.info("No lead currently passes the stricter breadth and later-sample checks. This is a valid research result, not an error.")
for pattern in patterns:
    conditions = " + ".join(f"{key.replace('_', ' ').title()}: {value}" for key, value in pattern["conditions"].items())
    counts = pattern["counts"]
    results = " · ".join(f"{label}: {count} ({count / pattern['sample']:.0%})" for label, count in counts.items())
    move = ("Not enough excursion data" if pattern["typical_inward_atr"] is None
            else f"Typical inward move after rejection: {pattern['typical_inward_atr']:.2f} ATR")
    timing = ("Not enough timing data" if pattern["typical_resolution_hours"] is None
              else f"Typical resolution: {pattern['typical_resolution_hours']:.1f} hours")
    st.markdown(
        f"<div class='pattern-card'><h3>{conditions}</h3>"
        f"<b>Most common result:</b> {pattern['dominant']} ({pattern['dominant_share']:.0%})<br>"
        f"<span class='muted'>Tested {pattern['sample']} times across {pattern['markets']} markets · "
        f"{pattern['evidence']} · training difference {pattern['lift']:+.0%}</span><br>"
        f"<span class='muted'>Later sample: {pattern['validation_share']:.0%} across "
        f"{pattern['validation_sample']} events ({pattern['validation_lift']:+.0%} versus its baseline)</span>"
        f"<br><br>{results}<br>{move} · {timing}</div>", unsafe_allow_html=True,
    )

with st.expander("How to read this page"):
    st.markdown("""
- One experiment begins when price contacts a detected channel boundary.
- **Moved back into channel** means rejection or bounce; **broke through boundary** means acceptance outside.
- Live and price-backfill evidence are evaluated separately.
- A lead must span at least five markets and 30 events.
- The first 70% identifies a lead; the later 30% must repeat it before it appears by default.
- Passing this screen is not full out-of-sample validation and does not guarantee a profitable trade.
""")
