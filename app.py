from __future__ import annotations

import html
import pandas as pd
import streamlit as st

from research_service import ensure_running, service_status
from study_status import research_board_records
from system_audit import ensure_cutover


st.set_page_config(page_title="Strategy Designer", page_icon="SD", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #23263a}[data-testid="stSidebarNav"]{display:none}
[data-testid="stMetric"]{background:#090b12;border:1px solid #252a3d;border-radius:14px;padding:14px}
.panel{background:#080a10;border:1px solid #252a3d;border-radius:16px;padding:20px;margin:12px 0}
.primary{border-left:5px solid #61ef72}.prospective{border-left:5px solid #37adff}
.preliminary{border-left:5px solid #ff4fd8}.headline{font-size:1.35rem;font-weight:750;margin-bottom:6px}
.muted{color:#a3abc0}
</style>""", unsafe_allow_html=True)

if "strategy_designer_cutover_checked" not in st.session_state:
    ensure_cutover()
    st.session_state["strategy_designer_cutover_checked"] = True

if "research_service_checked" not in st.session_state:
    ensure_running()
    st.session_state["research_service_checked"] = True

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
    if status.get("healthy"):
        st.success("Research collection running")
    elif status["running"]:
        st.warning("Research collection needs attention")
    else:
        st.error("Research collection stopped")
    if status.get("orderflow_connected") is True:
        st.caption("Live order flow connected")
    if status.get("last_scan"):
        checked = pd.to_datetime(status["last_scan"], utc=True, errors="coerce")
        st.caption(f"Last scan: {checked.strftime('%H:%M UTC') if pd.notna(checked) else status['last_scan']}")

st.title("Strategy Designer")
st.caption("A plain-language research board for deciding which ideas deserve more testing—and which should stop.")

@st.cache_data(ttl=30, show_spinner=False)
def board_records():
    return research_board_records()


records = board_records()
if not records:
    st.info("No studies exist yet. Start with a thesis and let Hermes challenge it before anything is tested.")
    st.page_link("pages/New_Study.py", label="Create the first study", icon="🧪")
    st.stop()

active = [item for item in records if item["state"] not in {"Stopped", "Retired", "Data blocked"}]
stopped = [item for item in records if item["state"] in {"Stopped", "Retired", "Data blocked"}]

st.markdown("""<div class='panel primary'><div class='headline'>How to read this board</div>
<div>Each study answers three questions: Did it outperform normal market behavior after costs? Did that result repeat through time? Is it holding up in automatic paper testing? A promising backtest alone is never presented as a tradable strategy.</div></div>""",
            unsafe_allow_html=True)

st.subheader("Current research")
for item in active:
    css = "primary" if item["state"] in {"Live validation", "Primary lead"} else "prospective"
    safe = {key: html.escape(str(value)) for key, value in item.items()}
    st.markdown(
        f"""<div class='panel {css}'><div class='headline'>{safe['name']}</div>
        <div class='muted'>{safe['kind']} · {safe['state']}</div><br>
        <div><b>Current answer:</b> {safe['answer']}</div>
        <div><b>What the system recommends:</b> {safe['decision']}</div>
        <div><b>Why:</b> {safe['reason']}</div></div>""", unsafe_allow_html=True,
    )
    with st.expander("See the evidence and paper-test status"):
        st.write(f"**Idea being tested:** {item['thesis']}")
        st.write(f"**Evidence collected:** {item['evidence']}")
        one, two = st.columns(2)
        one.write(f"**Result after costs:** {item['performance']}")
        one.write(f"**Compared with normal behavior:** {item['comparison']}")
        two.write(f"**Did it repeat through time?** {item['stability']}")
        two.write(f"**Automatic paper test:** {item['paper']}")
        st.write(f"**Telegram paper-signal alerts:** {item['alert']}")
    if item.get("page_path"):
        st.page_link(item["page_path"], label=f"Open {item['name']}", icon="🔎")

if stopped:
    with st.expander(f"Stopped, retired, or blocked studies ({len(stopped)})"):
        for item in stopped:
            st.markdown(f"**{item['name']} — {item['answer']}**  \n{item['decision']}: {item['reason']}")

left, right = st.columns(2)
with left:
    st.page_link("pages/New_Study.py", label="Create or inspect a study", icon="🧪")
with right:
    st.page_link("pages/Research_Inbox.py", label="Ask Hermes to review new evidence", icon="🧠")
