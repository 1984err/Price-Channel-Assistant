from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from research_director import RESEARCH_MISSION, review_readiness, reviews_frame, run_manual_review
from study_registry import studies_frame
from quant_workflow import specifications_frame


st.set_page_config(page_title="AI Research Inbox · Strategy Designer", page_icon="SD", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #23263a}[data-testid="stSidebarNav"]{display:none}
[data-testid="stMetric"]{background:#090b12;border:1px solid #252a3d;border-radius:14px;padding:14px}
.panel{background:#080a10;border:1px solid #252a3d;border-radius:16px;padding:20px;margin:12px 0}
.ready{border-left:5px solid #65f34f}.quiet{border-left:5px solid #37adff}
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
    st.caption("Hermes runs only after the manual review button is pressed. It has no authority to modify the application.")

st.title("AI Research Inbox")
st.caption("Run a separate, evidence-scoped Hermes review for one study at a time.")

registered = studies_frame()
scope_options = {}
for row in registered.itertuples():
    scope_options[str(row.name)] = str(row.study_key)
for row in specifications_frame().itertuples():
    definition = json.loads(row.specification_json)
    scope_options[f"{definition.get('name')} · version {row.version}"] = str(row.study_key)
scope_options["Portfolio oversight"] = "portfolio"
scope_label = st.selectbox("Study to review", list(scope_options), index=0)
study_key = scope_options[scope_label]
st.caption(
    "A study review receives only that study's evidence and memo history. Portfolio oversight compares studies, "
    "but is not required for routine reviews."
)

with st.expander("Research mission", expanded=True):
    st.write(RESEARCH_MISSION)
    st.caption("Every AI review receives this mission plus the previous eight memos for the selected study.")

readiness = review_readiness(study_key)
one, two, three, four = st.columns(4)
if study_key == "vwap-return-zone":
    one.metric("New VWAP events", readiness["new_vwap_events"])
    two.metric("Completed outcomes", readiness["new_vwap_results"])
    three.metric("New market days", readiness["new_vwap_days"])
    four.metric("Study", "VWAP")
elif study_key == "channel-incremental-value":
    one.metric("New channel contacts", readiness["new_candidates"])
    two.metric("Completed outcomes", readiness["new_results"])
    three.metric("Matched comparisons", readiness["new_pairs"])
    four.metric("New market days", readiness["new_matched_days"])
else:
    if study_key != "portfolio":
        one.metric("New completed tests", readiness["new_workflow_results"])
        two.metric("Study", scope_label.split(" · ")[0])
        three.metric("New pattern searches", readiness["new_workflow_searches"])
        four.metric("AI changes", "None")
    else:
        one.metric("New VWAP outcomes", readiness["new_vwap_results"])
        two.metric("VWAP market days", readiness["new_vwap_days"])
        three.metric("Channel comparisons", readiness["new_pairs"])
        four.metric("Channel market days", readiness["new_matched_days"])
st.caption(
    f"{readiness['secondary_events']} passive observations were added. They are collection activity, not an AI-review trigger."
)

with st.expander("Review standard", expanded=True):
    st.write("Hermes acts as an independent quantitative research committee, not an advocate for the app or thesis.")
    st.write("Every review must decide: Reject, Rebuild, Continue collecting, or Ready for frozen test.")
    st.write("It must examine controls, missing data, statistical power, multiple testing, regime dependence, latency, fees, and whether any proposed trigger adds information beyond ordinary market behavior.")
    st.write("It must state what work should stop and propose the smallest rigorous experiment that could disprove or rescue the lead.")
    st.write("It recommends a measurement only if it has a plausible mechanism, decision-time availability, independent test cases, low redundancy, economic relevance, a matched control and a retirement threshold. Returning no recommendation is preferred to adding generic context.")

if readiness["recommended"]:
    reasons = " ".join(item["reason"] for item in readiness["triggers"])
    st.markdown(f"""<div class='panel ready'><div class='headline'>AI review recommended</div>
    <div>{reasons}</div></div>""", unsafe_allow_html=True)
elif not readiness["review_available"]:
    st.markdown(f"""<div class='panel quiet'><div class='headline'>Study closed — no AI review scheduled</div>
    <div>This study is {readiness['study_state'].lower()}. Its evidence and earlier decisions remain available for audit, but it is not collecting toward another routine review.</div></div>""",
                unsafe_allow_html=True)
else:
    st.markdown("""<div class='panel quiet'><div class='headline'>No scheduled review threshold has been reached</div>
    <div>Collection and deterministic monitoring remain active. A manual review may still be run at any time.</div></div>""",
                unsafe_allow_html=True)

if not readiness["review_available"]:
    st.info("Create a new frozen version if a materially different thesis justifies reopening this research.")
elif not readiness["hermes_available"]:
    st.error("Hermes is not currently available. Research collection is unaffected.")
else:
    if st.button("Run AI Review", type="primary", width="stretch"):
        try:
            with st.spinner("Hermes is reviewing the accumulated evidence. No application settings can be changed."):
                review_id = run_manual_review(study_key=study_key)
            st.success(f"Research memo #{review_id} was added to the inbox.")
            st.cache_data.clear()
            st.rerun()
        except Exception as exc:
            st.error(f"The AI review could not be completed: {exc}")

st.caption("The button creates a research memo only. Alerts, thresholds, studies, code, and collector settings remain unchanged.")

st.subheader("Research memos")
reviews = reviews_frame(study_key=study_key)
if reviews.empty:
    st.info("No AI research memo has been created. Run the initial baseline review when convenient.")
else:
    for row in reviews.itertuples():
        created = pd.to_datetime(row.created_at, utc=True, errors="coerce")
        label = f"#{int(row.id)} · {created.strftime('%Y-%m-%d %H:%M UTC') if pd.notna(created) else row.created_at} · {row.status}"
        with st.expander(label, expanded=str(row.status) in {"New", "Discuss"}):
            triggers = json.loads(row.trigger_json or "[]")
            if triggers:
                st.caption("Review trigger: " + " ".join(item.get("reason", "") for item in triggers))
            st.markdown(str(row.review_text))
            st.info(f"Tell Codex: Review AI Research Inbox memo #{int(row.id)}. Codex records the research decision after review.")

with st.expander("AI authority and validation rules"):
    st.write("Hermes receives compressed aggregate evidence rather than continuous market data.")
    st.write("It may identify contradictions, propose explanations, recommend a frozen experiment, or flag collection and design problems.")
    st.write("It cannot modify code, alerts, thresholds, cohort status, experiments, or database outcomes.")
    st.write("Any accepted hypothesis must be frozen before testing and evaluated on later untouched observations.")
    st.write("Memo decisions are recorded by Codex after evidence review; no dashboard decision step is required.")
