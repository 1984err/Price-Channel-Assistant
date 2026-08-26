from __future__ import annotations

import pandas as pd
import streamlit as st

from focused_channels import STUDY_VERSION, evidence_coverage
from app_settings import save_secret
from boundary_research_dashboard import (condition_map, live_situations, recent_completed_cases,
                                         research_cases, strongest_differences, study_summary)
from coinalyze_data import configured as coinalyze_configured, test_connection
from focused_alerts import alert_settings, save_alert_settings
from matched_control_study import experiment_summary
from research_service import (autostart_enabled, ensure_running, request_scan, service_status,
                              set_autostart, start_service, stop_service, enrichment_status,
                              start_enrichment_backfill)
from telegram_alerts import credentials


st.set_page_config(page_title="Price Channel Assistant", page_icon="PCA", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #23263a}[data-testid="stSidebarNav"]{display:none}
[data-testid="stMetric"]{background:#090b12;border:1px solid #252a3d;border-radius:14px;padding:14px}
.panel{background:#080a10;border:1px solid #252a3d;border-radius:16px;padding:20px;margin:12px 0}
.focus{border-left:5px solid #61ef72}.watch{border-left:5px solid #37adff}.warn{border-left:5px solid #ff4fd8}
.muted{color:#a3abc0}.headline{font-size:1.35rem;font-weight:750;margin-bottom:6px}
</style>""", unsafe_allow_html=True)


if "focused_service_checked" not in st.session_state:
    ensure_running()
    st.session_state["focused_service_checked"] = True


@st.fragment(run_every=5)
def show_enrichment_progress() -> None:
    """Refresh background progress without rerunning the full research page."""
    enrichment = enrichment_status()
    state = enrichment.get("state")
    if state == "running":
        completed = int(enrichment.get("completed", 0))
        total = int(enrichment.get("total", 0))
        st.progress(completed / max(total, 1), text=f"Backfill running: {completed} of {total}")
    elif state == "complete":
        st.success(enrichment.get("message") or "Backfill and evidence test complete.")
    elif state == "failed":
        st.error(enrichment.get("message") or "The backfill failed.")


with st.sidebar:
    st.image("assets/price-channel-assistant-logo.png", width="stretch")
    st.page_link("app.py", label="Primary study", icon="📍")
    st.page_link("pages/Secondary_Research.py", label="Secondary research", icon="🧬")
    st.page_link("pages/Research_Inbox.py", label="AI Research Inbox", icon="🧠")
    st.page_link("pages/Auto_Channel.py", label="Auto Channel", icon="📈")
    st.divider()
    st.header("Research service")
    status = service_status()
    (st.success if status["running"] else st.error)("Collector running" if status["running"] else "Collector stopped")
    if status["running"] and status.get("study_version") != STUDY_VERSION:
        st.warning("Collector restart required to activate the open-contact study. Press Stop, then Start.")
    elif status["running"]:
        if status.get("orderflow_connected") is True:
            st.caption("Live order-flow stream connected")
        elif status.get("orderflow_error"):
            st.warning("Order-flow stream is reconnecting. Price collection remains active.")
    if status.get("last_scan"):
        checked = pd.to_datetime(status["last_scan"], utc=True, errors="coerce")
        st.caption(f"Last market check: {checked.strftime('%H:%M UTC') if pd.notna(checked) else status['last_scan']}")
    left, right = st.columns(2)
    if status["running"]:
        if left.button("Stop", width="stretch"):
            ok, message = stop_service(); (st.success if ok else st.error)(message); st.rerun()
    elif left.button("Start", type="primary", width="stretch"):
        ok, message = start_service(); (st.success if ok else st.error)(message); st.rerun()
    if right.button("Refresh", width="stretch"):
        st.cache_data.clear(); st.rerun()
    if st.button("Check markets now", type="primary", width="stretch"):
        ok, message = request_scan(); (st.success if ok else st.error)(message)
    automatic = autostart_enabled()
    desired = st.checkbox("Start automatically when I sign in", value=automatic)
    if desired != automatic:
        ok, message = set_autostart(desired); (st.success if ok else st.error)(message); st.rerun()
    token, chat_id = credentials()
    st.divider()
    st.caption("Telegram alerts")
    st.write("Connected" if token and chat_id else "Not connected")
    current_alerts = alert_settings()
    st.write("Alerts enabled" if current_alerts["enabled"] else "Alerts paused")
    with st.expander("Configure Telegram alerts"):
        st.caption("These control messages only. Research collection always continues.")
        with st.form("focused_alert_configuration"):
            alerts_enabled = st.checkbox("Enable Telegram messages", value=bool(current_alerts["enabled"]))
            boundary_messages = st.checkbox("Boundary contact messages",
                                            value=bool(current_alerts["boundary_alerts"]))
            confirmation_messages = st.checkbox("Observed recovery follow-ups",
                                                value=bool(current_alerts["confirmation_alerts"]))
            require_flow = st.checkbox(
                "Require two minutes of live order flow before alerting",
                value=bool(current_alerts["require_orderflow"]),
                help="This checks data completeness only; it does not claim the order flow is favorable.",
            )
            asset_text = st.text_input(
                "Markets (optional)", value=", ".join(current_alerts.get("assets") or []),
                placeholder="Leave blank for every researched market",
            )
            save_alerts = st.form_submit_button("Save alert settings", type="primary", width="stretch")
        if save_alerts:
            save_alert_settings({
                "enabled": alerts_enabled, "boundary_alerts": boundary_messages,
                "confirmation_alerts": confirmation_messages, "require_orderflow": require_flow,
                "minimum_orderflow_seconds": 120,
                "assets": [item.strip() for item in asset_text.split(",") if item.strip()],
            })
            st.success("Telegram alert settings saved. No collector restart is required.")
            st.rerun()
    st.caption("Alerts report boundary contact and measured conditions. Line geometry is not treated as trade approval.")
    st.divider()
    with st.expander("Data connections", expanded=not coinalyze_configured()):
        st.write("Coinalyze: Connected" if coinalyze_configured() else "Coinalyze: Not connected")
        with st.form("coinalyze_connection", clear_on_submit=True):
            entered_key = st.text_input("Coinalyze API key", type="password",
                                        help="Stored only in the local .env file, which Git ignores.")
            save_key = st.form_submit_button("Save and test", type="primary", width="stretch")
        if save_key:
            if not entered_key.strip():
                st.error("Enter a Coinalyze API key.")
            else:
                ok, message = test_connection(entered_key)
                if ok:
                    save_secret("COINALYZE_API_KEY", entered_key)
                    st.success(message)
                    st.rerun()
                else:
                    st.error(message)
        if coinalyze_configured():
            coverage = evidence_coverage()
            st.caption(f"Cross-exchange evidence: {coverage['enriched']} of {coverage['contacts']} recorded contacts")
            if st.button("Backfill and retest evidence", width="stretch"):
                ok, message = start_enrichment_backfill()
                if ok:
                    st.rerun()
                else:
                    st.error(message)
            show_enrichment_progress()


st.title("Boundary Reaction Research")
st.caption("Mapping what repeatedly appears when price respects or breaks a channel boundary.")


@st.cache_data(ttl=30, show_spinner=False)
def dashboard_data(cache_schema: str = "dashboard-v2-matched-controls"):
    cases = research_cases()
    return (study_summary(cases), condition_map(cases), strongest_differences(cases),
            live_situations(), recent_completed_cases(cases=cases), experiment_summary())


summary, mapped, differences, live_now, completed, comparison = dashboard_data()

st.markdown("""<div class='panel focus'><div class='headline'>Current thesis being tested</div>
<div>A lower boundary may hold when aggressive selling stops moving price and bid liquidity replenishes. It may fail when selling continues
moving price lower while bids are removed. The study must also prove that the boundary improves this information compared with ordinary market behavior.</div>
</div>""", unsafe_allow_html=True)

st.subheader("Does the trendline add useful information?")
st.write("Each boundary contact is compared with an ordinary price event from the same market that had similar momentum, volatility, liquidity, and time-of-day conditions. Outcomes are paired without using their later result to choose the match.")
compare_one, compare_two, compare_three, compare_four = st.columns(4)
compare_one.metric("Completed comparisons", f"{comparison['completed_pairs']} / {comparison['target_pairs']}")
compare_two.metric("Market days covered", f"{comparison['market_days']} / {comparison['target_days']}")
compare_three.metric(
    "At-line recovery rate",
    "Waiting" if comparison["boundary_rate"] is None else f"{comparison['boundary_rate']:.0%}",
)
compare_four.metric(
    "Ordinary-price recovery rate",
    "Waiting" if comparison["control_rate"] is None else f"{comparison['control_rate']:.0%}",
)
if comparison["difference"] is None:
    st.info(f"{comparison['verdict']}. {comparison['ordinary_events']} ordinary-price events have been frozen and {comparison['matched_pairs']} contacts have been paired so far.")
else:
    difference = comparison["difference"]
    direction = "higher" if difference >= 0 else "lower"
    st.info(
        f"Early difference: recovery at the line is {abs(difference):.1%} {direction} than in matched ordinary-price conditions. "
        f"Status: {comparison['verdict']}. This is not a trading conclusion before the sample and market-day targets are met."
    )
boundary_net_r = comparison.get("boundary_net_r")
control_net_r = comparison.get("control_net_r")
if boundary_net_r is not None and control_net_r is not None:
    st.caption(
        f"Average result after the frozen {comparison.get('cost_bps', 13):.0f} bps fee-and-slippage allowance: "
        f"line {boundary_net_r:+.2f}R · ordinary price {control_net_r:+.2f}R."
    )
if comparison.get("cluster_low") is not None:
    st.caption(
        f"Market-day adjusted 95% range for the line advantage: "
        f"{comparison['cluster_low']:+.1%} to {comparison.get('cluster_high'):+.1%}."
    )
st.caption(
    f"Frozen test rules: same market and direction, same trend regime and UTC time block, "
    f"maximum match score {comparison.get('max_match_score', 1.0):.1f}, identical five-minute sampling, and a 12-hour outcome window. "
    f"First decision at {comparison['target_pairs']} pairs across {comparison['target_days']} days; "
    f"maximum inconclusive run {comparison.get('maximum_pairs', 200)} pairs across {comparison.get('maximum_days', 40)} days."
)

one, two, three, four = st.columns(4)
one.metric("Boundary contacts", summary["contacts"], help="Actual touches recorded under the current open-contact study.")
two.metric("Completed outcomes", summary["completed"], help="Contacts that reached a recovery, failure, or timed-out result.")
three.metric("Complete order-flow cases", summary["completed_orderflow"], help="Completed outcomes with at least two minutes of streaming order flow.")
four.metric("Research coverage", f"{summary['markets']} markets · {summary['days']} days")

if summary["completed"]:
    st.caption(f"Results so far: {summary['recoveries']} recoveries · {summary['failures']} failures · {summary['unresolved']} unresolved")
else:
    st.info("The redesigned study has not completed a boundary outcome yet. Collection is active; no order-flow pattern is established.")

st.subheader("Conditions being mapped")
shown_map = mapped.copy()
shown_map["Recovery rate"] = shown_map["Recovery rate"].map(
    lambda value: "Not available" if pd.isna(value) else f"{value:.0%}"
)
st.dataframe(shown_map, hide_index=True, width="stretch")
st.caption("Collecting means the condition is defined and measured but does not yet have enough completed cases to judge.")

st.subheader("What currently separates recoveries from failures")
if differences.empty:
    st.info("Nothing is established yet. At least five complete order-flow recoveries and five failures are required before showing exploratory differences.")
else:
    display = differences.drop(columns=["Separation"]).copy()
    display["Recovery median"] = display["Recovery median"].map(lambda value: f"{value:.4g}")
    display["Failure median"] = display["Failure median"].map(lambda value: f"{value:.4g}")
    st.dataframe(display, hide_index=True, width="stretch")
    st.warning("These are exploratory differences, not validated alert rules. Later untouched outcomes must confirm them.")

st.subheader("Markets currently near a lower boundary")
if live_now.empty:
    st.info("No researched market is currently approaching or touching a lower boundary.")
else:
    live_display = live_now.copy()
    live_display["30s selling"] = live_display["30s selling"].map(
        lambda value: "Warming up" if pd.isna(value) else f"{value:.0%}"
    )
    live_display["30s price response"] = live_display["30s price response"].map(
        lambda value: "—" if pd.isna(value) else f"{value:+.2f} bps"
    )
    live_display["Bid-liquidity change"] = live_display["Bid-liquidity change"].map(
        lambda value: "—" if pd.isna(value) else f"{value:+.1f}%"
    )
    st.dataframe(live_display, hide_index=True, width="stretch")

st.subheader("Recent completed boundary cases")
if completed.empty:
    st.info("Completed cases will appear here with their observed result and order-flow coverage.")
else:
    recent = completed.copy()
    recent["Market"] = recent.ticker
    recent["Result"] = recent.result
    recent["Maximum recovery"] = recent.max_inward_atr.map(lambda value: f"{float(value):.2f} ATR")
    recent["Maximum failure"] = recent.max_outward_atr.map(lambda value: f"{float(value):.2f} ATR")
    recent["Order flow captured"] = recent.orderflow_complete.map(lambda value: "Yes" if value else "No")
    recent["Contact"] = pd.to_datetime(recent.contact_at, utc=True, errors="coerce").dt.strftime("%Y-%m-%d %H:%M UTC")
    st.dataframe(recent[["Market", "Result", "Maximum recovery", "Maximum failure", "Order flow captured", "Contact"]],
                 hide_index=True, width="stretch")

with st.expander("Technical study details"):
    st.write("Channels are mechanically estimated from separated pivots. Geometry locates a candidate boundary but never approves a trade.")
    st.write("The collector records live order flow before, during, and after contact, then labels the subsequent recovery, failure, or unresolved outcome.")
    st.write("Patterns remain exploratory until they repeat across markets and days and survive later untouched testing plus matched non-boundary controls.")
