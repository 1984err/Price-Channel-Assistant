from __future__ import annotations

import pandas as pd
import streamlit as st

from journal import current_boundary_events
from research_service import (autostart_enabled, backfill_status, ensure_running, request_scan,
                              service_status, set_autostart, start_backfill, start_service, stop_service)
from validation_engine import cases_frame, setup_summary
from saved_studies import delete_study, studies_frame

st.set_page_config(page_title="Price Channel Assistant", page_icon="PCA", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #213564}[data-testid="stSidebarNav"]{display:none}
.report{background:#090d18;border:1px solid #24345e;border-radius:14px;padding:20px;margin:12px 0}
.good{border-left:5px solid #52df73}.bad{border-left:5px solid #ff5263}.neutral{border-left:5px solid #5fa8ff}
.muted{color:#9aa8c7}.big{font-size:1.35rem;font-weight:700}
</style>""", unsafe_allow_html=True)


def navigation() -> None:
    st.page_link("app.py", label="Strategy Report", icon="🏠")
    st.page_link("pages/Boundary_Opportunities.py", label="Trade Watchlist", icon="🎯")
    st.page_link("pages/Trade_Simulator.py", label="Strategy Lab", icon="🧪")


if "research_service_checked" not in st.session_state:
    ensure_running(); st.session_state["research_service_checked"] = True

with st.sidebar:
    navigation(); st.divider(); st.header("Data collection")
    status = service_status()
    (st.success if status["running"] else st.error)("Running" if status["running"] else "Stopped")
    if status.get("last_scan"):
        checked = pd.to_datetime(status["last_scan"], utc=True, errors="coerce")
        st.caption(f"Markets last checked: {checked.strftime('%Y-%m-%d %H:%M UTC') if pd.notna(checked) else status['last_scan']}")
    left, right = st.columns(2)
    if status["running"]:
        if left.button("Stop", width="stretch"):
            ok, message = stop_service(); (st.success if ok else st.error)(message); st.rerun()
    elif left.button("Start", type="primary", width="stretch"):
        ok, message = start_service(); (st.success if ok else st.error)(message); st.rerun()
    if right.button("Refresh", width="stretch"): st.rerun()
    if st.button("Check markets now", width="stretch"):
        ok, message = request_scan(); (st.success if ok else st.error)(message)
    backfill = backfill_status()
    if st.button("Add historical data", width="stretch", disabled=bool(backfill.get("running"))):
        ok, message = start_backfill(); (st.success if ok else st.error)(message); st.rerun()
    automatic = autostart_enabled()
    desired = st.checkbox("Start collection when I sign in", value=automatic)
    if desired != automatic:
        ok, message = set_autostart(desired); (st.success if ok else st.error)(message); st.rerun()

st.title("Price Channel Assistant")
st.caption("A trading research report for one question: does price offer a repeatable trade after touching a moving channel boundary?")


@st.cache_data(ttl=60, show_spinner=False)
def report_data() -> tuple[pd.DataFrame, pd.DataFrame, int]:
    return cases_frame(), setup_summary(), len(current_boundary_events())


cases, setups, live_count = report_data()
decided = cases[(cases.overlap_excluded.eq(0)) & cases.result.isin(["Win", "Loss"])] if not cases.empty else cases
channel = decided[decided.case_type.eq("real_channel")] if not decided.empty else decided
controls = decided[decided.case_type.eq("away_control")] if not decided.empty else decided

st.subheader("Executive answer")
if len(channel) < 50:
    st.markdown(f"""<div class='report neutral'><div class='big'>Too early to call this a trading edge</div>
    <p>The clean test currently has <b>{len(channel)} completed channel trades</b>. We need at least 50 for an early read and substantially more before risking money based on the result.</p>
    <span class='muted'>The earlier 2,900 reactions remain useful exploration, but they do not have exact trade sequencing and are not being presented as proof.</span></div>""", unsafe_allow_html=True)
else:
    channel_win, channel_net = channel.result.eq("Win").mean(), channel.net_r.mean()
    control_win = controls.result.eq("Win").mean() if len(controls) else None
    advantage = channel_win - control_win if control_win is not None else None
    viable = channel_net > 0 and advantage is not None and advantage > .03
    style, answer = ("good", "Channel trades are showing an early advantage") if viable else ("bad", "No reliable channel advantage is visible yet")
    comparison = "Control comparison is still collecting." if advantage is None else f"That is {advantage:+.1%} versus ordinary non-boundary moments."
    st.markdown(f"""<div class='report {style}'><div class='big'>{answer}</div>
    <p>Channel trades: <b>{channel_win:.1%} wins</b> across {len(channel)} completed trades after estimated costs. {comparison}</p></div>""", unsafe_allow_html=True)

st.subheader("Setups being tested")
st.caption("Each row is a trade idea. Recent results matter more than the first batch of trades.")
labels = {"immediate": "enter at the boundary", "rejection_close": "wait for a rejection candle"}
if setups.empty:
    st.info("The clean strategy test has started. Results will appear as trades finish.")
else:
    real = setups[setups.Case.eq("real_channel")].copy()
    real["Trade setup"] = real.apply(lambda row: f"{row.Timeframe} · {row.Boundary.lower()} boundary · {labels.get(row.Entry, row.Entry)}", axis=1)
    real["Result so far"] = real.apply(lambda row: "Promising" if row.State in ("Promising", "Forward testing") else ("Losing so far" if row["Net expectancy"] < 0 and row.Decided >= 10 else "Too early"), axis=1)
    real["Win rate"] = real["Win rate"].map(lambda value: f"{value:.0%}")
    real["Average result per trade"] = real["Net expectancy"].map(lambda value: f"{value:+.2f} × risk")
    real["Recent result"] = real["Later expectancy"].map(lambda value: "Not enough trades" if pd.isna(value) else f"{value:+.2f} × risk")
    st.dataframe(real[["Trade setup", "Result so far", "Decided", "Win rate", "Average result per trade", "Recent result"]],
                 column_config={"Decided": "Finished trades"}, hide_index=True, width="stretch")

promising = setups[(setups.Case.eq("real_channel")) & setups.State.isin(["Forward testing", "Promising"])] if not setups.empty else setups
failing = setups[(setups.Case.eq("real_channel")) & setups.Decided.ge(10) & setups["Net expectancy"].lt(0)] if not setups.empty else setups
left, right = st.columns(2)
with left:
    st.subheader("What looks promising")
    if promising.empty: st.info("Nothing has earned a promising label yet. That is the honest result.")
    else:
        for _, row in promising.iterrows(): st.success(f"{row.Timeframe} {row.Boundary.lower()} boundary, {labels.get(row.Entry, row.Entry)} — {row['Win rate']:.0%} wins")
with right:
    st.subheader("What is failing")
    if failing.empty: st.info("No setup has enough clean trades to label it a failure yet.")
    else:
        for _, row in failing.iterrows(): st.error(f"{row.Timeframe} {row.Boundary.lower()} boundary, {labels.get(row.Entry, row.Entry)} — {row['Net expectancy']:+.2f} × risk per trade")

st.subheader("Trade now")
if live_count:
    st.markdown(f"""<div class='report neutral'><div class='big'>{live_count} markets are currently near a channel boundary</div>
    <p>Open the watchlist to see direction, current probability and supporting research.</p></div>""", unsafe_allow_html=True)
    st.page_link("pages/Boundary_Opportunities.py", label="Open trade watchlist", icon="🎯")
else:
    st.info("No markets are currently close enough to a channel boundary. The collector will keep watching.")

st.subheader("Strategies you are tracking")
st.caption("These are frozen trade definitions. New events are added automatically without changing the setup rules.")
saved = studies_frame()
if saved.empty:
    st.info("No personal strategy is being tracked yet. Build one in Strategy Lab and save it here.")
    st.page_link("pages/Trade_Simulator.py", label="Build a strategy", icon="🧪")
else:
    for row in saved.itertuples():
        rule, result = row.rule, row.result
        win = result.get("win_rate"); later = result.get("later_expectancy_r")
        verdict = ("Promising" if (result.get("trades", 0) >= 30 and later is not None and later > 0)
                   else "Losing so far" if result.get("trades", 0) >= 20 and (result.get("expectancy_r") or 0) < 0 else "Still collecting")
        with st.container(border=True):
            st.markdown(f"**{row.name} — {verdict}**")
            st.write(f"{rule['timeframe']} · {rule['boundary'].lower()} boundary · {rule['target_mode']}")
            cols = st.columns(4)
            cols[0].metric("Finished trades", result.get("trades", 0))
            cols[1].metric("Win rate", "—" if win is None else f"{win:.0%}")
            cols[2].metric("Average per trade", "—" if result.get("expectancy_r") is None else f"{result['expectancy_r']:+.2f} × risk")
            cols[3].metric("Recent performance", "Not enough" if later is None else f"{later:+.2f} × risk")
            if st.button("Stop tracking", key=f"delete_study_{row.id}"):
                delete_study(int(row.id)); st.rerun()

with st.expander("Detailed validation data"):
    st.write("This is the audit layer behind the report. It is intentionally hidden from the main trading view.")
    if not setups.empty:
        detail = setups.copy()
        for column in detail.select_dtypes(include="object"):
            detail[column] = detail[column].map(lambda value: str(value).replace("_", " ").title() if pd.notna(value) else value)
        detail.columns = [str(column).replace("_", " ").title() for column in detail.columns]
        st.dataframe(detail, hide_index=True, width="stretch")
