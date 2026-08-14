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
.pattern-card {background:#090d18;border:1px solid #24345e;border-radius:14px;padding:18px;margin:10px 0}
.pattern-card h3 {margin:0 0 8px;color:#fff}.muted{color:#9aa8c7}
</style>
""", unsafe_allow_html=True)

st.title("Pattern Research")
st.caption("What repeatedly happens after price reaches a detected channel boundary. These are observations, not trade signals.")
with st.sidebar:
    st.page_link("app.py", label="Channel Assistant", icon="🏠")
    st.page_link("pages/Boundary_Opportunities.py", label="Boundary Opportunities", icon="🎯")
    st.page_link("pages/Pattern_Research.py", label="Pattern Research", icon="📊")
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
live_count = int(filtered.source.ne("price_backfill").sum()) if "source" in filtered else 0
cols = st.columns(4)
cols[0].metric("Completed experiments", f"{completed:,}")
cols[1].metric("Markets", f"{filtered.ticker.nunique():,}" if "ticker" in filtered else "0")
cols[2].metric("Live metric events", f"{live_count:,}")
cols[3].metric("Evidence", summary["evidence"])

st.subheader("What happened after contact?")
table = outcome_table(filtered)
if table.empty:
    st.info("No completed experiments match these filters.")
else:
    chart_data = table.set_index("Result")[["Rate"]]
    st.bar_chart(chart_data, horizontal=True, color="#e52cdd")
    display = table.copy()
    display["Rate"] = display["Rate"].map(lambda value: f"{value:.0%}")
    st.dataframe(display, hide_index=True, width="stretch")

st.subheader("Patterns currently developing")
st.caption("Ranked by how differently a result occurs in this group versus the full filtered sample. Small samples remain clearly marked.")
patterns = developing_patterns(filtered, minimum_sample=10)
if not patterns:
    st.info("Not enough repeated events for a pattern yet. Ten matching completed events are required.")
for pattern in patterns:
    conditions = " + ".join(f"{key.replace('_', ' ').title()}: {value}" for key, value in pattern["conditions"].items())
    counts = pattern["counts"]
    results = " · ".join(f"{label}: {count} ({count / pattern['sample']:.0%})" for label, count in counts.items())
    move = "Not enough excursion data" if pattern["typical_inward_atr"] is None else f"Typical inward move after rejection: {pattern['typical_inward_atr']:.2f} ATR"
    timing = "Not enough timing data" if pattern["typical_resolution_hours"] is None else f"Typical resolution: {pattern['typical_resolution_hours']:.1f} hours"
    st.markdown(
        f"<div class='pattern-card'><h3>{conditions}</h3>"
        f"<b>Most common result:</b> {pattern['dominant']} ({pattern['dominant_share']:.0%})<br>"
        f"<span class='muted'>Tested {pattern['sample']} times · {pattern['evidence']} evidence · "
        f"{pattern['lift']:+.0%} versus baseline</span><br><br>{results}<br>{move} · {timing}</div>",
        unsafe_allow_html=True,
    )

with st.expander("How to read this page"):
    st.markdown("""
- One experiment begins when price contacts a detected channel boundary.
- **Moved back into channel** means rejection or bounce; **broke through boundary** means acceptance outside.
- ATR makes move size comparable across differently priced markets.
- Backfilled events provide price outcomes. Live events can also contain OI, CVD, order-book and spread context.
- A developing pattern is a repeated association. It does not establish causation or guarantee a profitable trade.
""")
