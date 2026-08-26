from __future__ import annotations

import pandas as pd
import streamlit as st

from research_service import service_status
from secondary_research import cohort_report, graduation_requirements


st.set_page_config(page_title="Secondary Channel Research", page_icon="PCA", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #23263a}[data-testid="stSidebarNav"]{display:none}
[data-testid="stMetric"]{background:#090b12;border:1px solid #252a3d;border-radius:14px;padding:14px}
.panel{background:#080a10;border:1px solid #252a3d;border-radius:16px;padding:20px;margin:12px 0}
.priority{border-left:5px solid #ff4fd8}.neutral{border-left:5px solid #37adff}
.headline{font-size:1.25rem;font-weight:750;margin-bottom:6px}
</style>""", unsafe_allow_html=True)

with st.sidebar:
    st.image("assets/price-channel-assistant-logo.png", width="stretch")
    st.page_link("app.py", label="Primary study", icon="📍")
    st.page_link("pages/Secondary_Research.py", label="Secondary research", icon="🧬")
    st.page_link("pages/Research_Inbox.py", label="AI Research Inbox", icon="🧠")
    st.page_link("pages/Auto_Channel.py", label="Auto Channel", icon="📈")
    st.divider()
    status = service_status()
    (st.success if status["running"] else st.error)("Collector running" if status["running"] else "Collector stopped")
    st.caption("Secondary cohorts are updated at lower frequency and cannot generate primary alerts.")

st.title("Secondary Channel Research")
st.caption("Independent market and timeframe cohorts retained until sufficient evidence supports graduation.")


@st.cache_data(ttl=300, show_spinner=False)
def load_report() -> pd.DataFrame:
    return cohort_report()


report = load_report()
secondary = report[~report.status.eq("Primary study")].copy()
priority = secondary[secondary.status.eq("Priority secondary")]
early = secondary[secondary.status.eq("Early secondary")]

one, two, three = st.columns(3)
one.metric("Priority secondary studies", len(priority))
two.metric("Early secondary studies", len(early))
three.metric("Total completed observations", int(secondary.observed_events.fillna(0).sum()))

st.markdown("""<div class='panel priority'><div class='headline'>Priority does not mean validated</div>
<div>Priority cohorts contain a measurable result worth deliberate collection. They remain excluded from primary alerts until the relationship repeats in untouched data and survives control comparison.</div></div>""", unsafe_allow_html=True)

st.subheader("Priority secondary studies")
if priority.empty:
    st.info("No secondary cohort currently meets the priority research standard.")
else:
    shown = priority.copy()
    shown["Observed inward reaction"] = shown.inward_reaction_rate.map(lambda value: "—" if pd.isna(value) else f"{value:.1%}")
    shown["Independent cases"] = shown.independent_cases.fillna(0).astype(int)
    shown["Completed observations"] = shown.observed_events.fillna(0).astype(int)
    st.dataframe(shown[["study", "assessment", "Completed observations", "Independent cases", "Observed inward reaction"]].rename(
        columns={"study": "Study", "assessment": "Current assessment"}), hide_index=True, width="stretch")

st.subheader("Early and contradictory studies")
if not early.empty:
    shown = early.copy()
    shown["Observed inward reaction"] = shown.inward_reaction_rate.map(lambda value: "—" if pd.isna(value) else f"{value:.1%}")
    shown["Completed observations"] = shown.observed_events.fillna(0).astype(int)
    st.dataframe(shown[["study", "assessment", "Completed observations", "Observed inward reaction"]].rename(
        columns={"study": "Study", "assessment": "Current assessment"}), hide_index=True, width="stretch")

st.subheader("Graduation standard")
for requirement in graduation_requirements():
    st.write(f"• {requirement}")

st.caption("Cohorts are never pooled across asset class, timeframe, or boundary. Graduation changes dashboard placement only after the rule is frozen and later data confirms it.")
