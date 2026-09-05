from __future__ import annotations

import pandas as pd
import streamlit as st

from focused_alerts import alert_settings, save_alert_settings
from research_service import service_status
from secondary_research import cohort_report, graduation_requirements
from study_registry import available_market_catalog
from telegram_alerts import credentials


st.set_page_config(page_title="Channel Study · Strategy Designer", page_icon="SD", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #23263a}[data-testid="stSidebarNav"]{display:none}
[data-testid="stMetric"]{background:#090b12;border:1px solid #252a3d;border-radius:14px;padding:14px}
.panel{background:#080a10;border:1px solid #252a3d;border-radius:16px;padding:20px;margin:12px 0}
.priority{border-left:5px solid #ff4fd8}.neutral{border-left:5px solid #37adff}
.headline{font-size:1.25rem;font-weight:750;margin-bottom:6px}
</style>""", unsafe_allow_html=True)

with st.sidebar:
    st.image("assets/strategy-designer-logo.png", width="stretch")
    st.page_link("app.py", label="Research board", icon="🏆")
    st.page_link("pages/New_Study.py", label="Create a study", icon="🧪")
    st.page_link("pages/VWAP_Return_Zone.py", label="VWAP return zone", icon="🧲")
    st.page_link("pages/Secondary_Research.py", label="Channel study", icon="📐")
    st.page_link("pages/Research_Inbox.py", label="AI research inbox", icon="🧠")
    st.page_link("pages/Settings.py", label="Settings", icon="⚙️")
    st.divider()
    status = service_status()
    (st.success if status["running"] else st.error)("Collector running" if status["running"] else "Collector stopped")
    st.caption("Secondary cohorts are updated at lower frequency and cannot generate primary alerts.")

st.title("Channel Study")
st.caption("Independent market and timeframe cohorts retained until sufficient evidence supports graduation.")

st.subheader("Alerts")
st.info("No channel **trade-alert preset** is available. The channel study has not established a trade with positive incremental value over matched ordinary-price behavior.")
token, chat_id = credentials()
with st.expander("Optional research observation messages"):
    st.caption("These report study events for observation. They are not entries, exits, probabilities or trade recommendations.")
    if not token or not chat_id:
        st.warning("Connect Telegram in Settings before enabling study messages.")
    current_alerts = alert_settings()

    @st.cache_data(ttl=600, show_spinner=False)
    def alert_market_options() -> list[str]:
        return [str(item["symbol"]) for item in available_market_catalog()]

    options = alert_market_options()
    selected = [item for item in current_alerts.get("assets", []) if item in options]
    with st.form("channel_research_messages"):
        enabled = st.checkbox("Enable channel-study messages", value=bool(current_alerts["enabled"]))
        contact = st.checkbox("Boundary proximity observation", value=bool(current_alerts["boundary_alerts"]))
        recovery = st.checkbox("Observed return-inside follow-up", value=bool(current_alerts["confirmation_alerts"]))
        require_flow = st.checkbox("Require two minutes of live order-flow coverage",
                                   value=bool(current_alerts["require_orderflow"]))
        markets = st.multiselect("Markets (blank means every researched market)", options, default=selected)
        save_messages = st.form_submit_button("Save channel-study messages", type="primary")
    if save_messages:
        save_alert_settings({"enabled": enabled, "boundary_alerts": contact,
                             "confirmation_alerts": recovery, "require_orderflow": require_flow,
                             "minimum_orderflow_seconds": 120, "assets": markets})
        st.success("Channel-study message settings saved.")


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
