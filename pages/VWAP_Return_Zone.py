from __future__ import annotations

import pandas as pd
import streamlit as st

from vwap_zone_audit import latest_report
from vwap_zone_study import study_summary


st.set_page_config(page_title="VWAP Return Zone · Strategy Designer", page_icon="SD", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #23263a}[data-testid="stSidebarNav"]{display:none}
[data-testid="stMetric"]{background:#090b12;border:1px solid #252a3d;border-radius:14px;padding:14px}
.panel{background:#080a10;border:1px solid #252a3d;border-radius:16px;padding:20px;margin:12px 0}
.lead{border-left:5px solid #61ef72}.warn{border-left:5px solid #ff4fd8}
.headline{font-size:1.35rem;font-weight:750;margin-bottom:6px}
</style>""", unsafe_allow_html=True)

with st.sidebar:
    st.image("assets/strategy-designer-logo.png", width="stretch")
    st.page_link("app.py", label="Research board", icon="🏆")
    st.page_link("pages/New_Study.py", label="Create a study", icon="🧪")
    st.page_link("pages/VWAP_Return_Zone.py", label="VWAP return zone", icon="🧲")
    st.page_link("pages/Secondary_Research.py", label="Channel study", icon="📐")
    st.page_link("pages/Research_Inbox.py", label="AI research inbox", icon="🧠")
    st.page_link("pages/Settings.py", label="Settings", icon="⚙️")

st.title("VWAP Return Zone")
st.caption("Researching whether deep moves below VWAP provide a repeatable staggered-entry area.")

st.subheader("Alerts")
st.info("No VWAP trade-alert preset is available yet. The historical zone is promising, but the live study has not established a sufficiently narrow entry trigger or practical failure rule. This section will remain empty until a frozen trade definition passes prospective review.")

report = latest_report()
prospective = study_summary()
candidate = report.get("best_exploratory_candidate") if report else None
if not report or not candidate:
    st.info("No VWAP zone study has completed yet.")
    st.stop()

levels = candidate["entry_depths_atr"]
failure = candidate["failure_depth_atr"]
validation = candidate["validation"]
discovery = candidate["discovery"]

if report.get("candidate_found"):
    st.markdown(f"""<div class='panel lead'><div class='headline'>Initial pattern found</div>
After price closes below the lower VWAP band, the strongest tested ladder began {levels[0]:g} ATR below that band,
added at {levels[1]:g} ATR and {levels[2]:g} ATR, and treated {failure:g} ATR below the band as failure.
The pattern remained positive in the untouched final 10-day sample.</div>""", unsafe_allow_html=True)
else:
    st.markdown("""<div class='panel warn'><div class='headline'>No validated lead</div>
The tested zones did not remain positive in the untouched period. Nothing here should be treated as a setup.</div>""",
                unsafe_allow_html=True)

one, two, three, four = st.columns(4)
one.metric("Holdout win rate", f"{validation['win_rate']:.1%}")
two.metric("Average return", f"{validation['average_return_pct']:+.3f}%",
           help="Average percentage result per filled event after the 0.13% cost allowance.")
three.metric("Reached frozen VWAP", f"{validation['full_vwap_rate']:.1%}")
four.metric("Hard failures", f"{validation['hard_failure_rate']:.1%}")
st.caption(f"Untouched validation: {validation['trades']:,} filled events · {validation['markets']} markets · {validation['days']} market days")

st.subheader("Prospective collection")
pone, ptwo, pthree, pfour = st.columns(4)
pone.metric("New events", prospective["events"])
ptwo.metric("Active now", prospective["active"])
pthree.metric("Returned to VWAP", prospective["returns"])
pfour.metric("Hard failures", prospective["failures"])
if prospective["events"]:
    st.caption(f"{prospective['observations']:,} live price and order-flow observations · {prospective['markets']} markets")
else:
    st.info("Collection is active and waiting for the first completed 15-minute lower-band break.")

st.subheader("How the researched setup works")
st.write("1. The 15-minute candle closes below the lower band of a 20-bar VWAP envelope.")
st.write("2. VWAP, its lower band and ATR are frozen at that moment so the target cannot move downward with price.")
st.write(f"3. Equal staggered entries are tested at {levels[0]:g}, {levels[1]:g} and {levels[2]:g} ATR below the frozen lower band.")
st.write(f"4. Failure is currently measured at {failure:g} ATR below the frozen lower band.")
st.write("5. The test exits 50% at the lower band, 25% halfway to VWAP and 25% at VWAP. Remaining exposure closes after 12 hours.")

st.subheader("Did it continue after discovery?")
comparison = pd.DataFrame([
    {"Period": "First 20 days used to find the zone", "Filled events": discovery["trades"],
     "Win rate": discovery["win_rate"], "Average return": discovery["average_return_pct"],
     "Reached VWAP": discovery["full_vwap_rate"], "Hard failures": discovery["hard_failure_rate"]},
    {"Period": "Untouched final 10 days", "Filled events": validation["trades"],
     "Win rate": validation["win_rate"], "Average return": validation["average_return_pct"],
     "Reached VWAP": validation["full_vwap_rate"], "Hard failures": validation["hard_failure_rate"]},
])
for column in ("Win rate", "Reached VWAP", "Hard failures"):
    comparison[column] = comparison[column].map(lambda value: f"{value:.1%}")
comparison["Average return"] = comparison["Average return"].map(lambda value: f"{value:+.3f}%")
st.dataframe(comparison, hide_index=True, width="stretch")

st.subheader("Current interpretation")
st.success("Waiting for a deeper excursion performed substantially better than buying immediately at the lower VWAP band.")
st.warning("This is not a live signal yet. The failure level is wide, market events overlap, and the configuration still needs prospective data plus market-day uncertainty testing.")

with st.expander("Study definition and coverage"):
    st.write(f"Period: {report['period']['start']} through {report['period']['end']}")
    st.write(f"Coverage: {report['markets_completed']} markets and {report['independent_events']:,} independent band-crossing events.")
    st.write(report["definition"]["cost"])
    if report.get("fetch_errors"):
        st.caption("Unavailable market data: " + " · ".join(report["fetch_errors"]))
