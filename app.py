from __future__ import annotations

import json
from datetime import datetime, timezone

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from analysis_engine import analyze_lane
from fred_data import macro_snapshot
from hermes_adapter import configured as hermes_configured, review_setup
from journal import comparable_stats, evaluate_pending, journal_frame, record_market_snapshot, save_setup
from lane_detection import add_channel, propose_neutral_lanes
from market_data import list_hyperliquid_markets, load_market


st.set_page_config(page_title="Price Channel Assistant", page_icon="PCA", layout="wide")
st.markdown(
    """
    <style>
    .stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"] { background: #000000; }
    [data-testid="stSidebar"] { background: #000000; border-right: 1px solid #213564; }
    [data-testid="stImage"] button { display: none !important; }
    [data-testid="stMetric"] { background: linear-gradient(145deg, #0b1020, #080912); border: 1px solid #24345e; border-radius: 12px; padding: 12px; }
    .stButton > button[kind="primary"] { background: linear-gradient(90deg, #e52cdd, #7f3dff); border: 1px solid #ff5bf3; color: white; }
    .stButton > button:not([kind="primary"]) { border: 1px solid #2e82c9; }
    [data-baseweb="tab-list"] { border-bottom: 1px solid #24345e; }
    h1, h2, h3 { letter-spacing: 0.02em; }
    </style>
    """,
    unsafe_allow_html=True,
)
logo_left, logo_center, logo_right = st.columns([1, 5, 1])
with logo_center:
    st.image("assets/price-channel-assistant-logo.png", width="stretch")
st.caption("Neutral Hyperliquid channel analysis · channels first, trade direction second")


@st.cache_data(ttl=300, show_spinner=False)
def market_catalog() -> list[dict]:
    return list_hyperliquid_markets()


def chart(frame: pd.DataFrame, symbol: str, height: int = 500) -> go.Figure:
    df = frame.tail(180)
    fig = go.Figure(go.Candlestick(
        x=df.time, open=df.open, high=df.high, low=df.low, close=df.close, name=symbol,
        increasing_line_color="#65ff30", decreasing_line_color="#a43bff",
        increasing_fillcolor="#65ff30", decreasing_fillcolor="#a43bff",
    ))
    if "ema20" in df:
        fig.add_trace(go.Scatter(x=df.time, y=df.ema20, name="EMA 20", line={"width": 1, "color": "#ec2de2"}))
        fig.add_trace(go.Scatter(x=df.time, y=df.ema50, name="EMA 50", line={"width": 1, "color": "#eaf1ff"}))
    if "boundary" in df:
        fig.add_trace(go.Scatter(x=df.time, y=df.boundary, name="Active boundary", line={"width": 3, "color": "#8cff43"}))
    if "opposite_boundary" in df:
        fig.add_trace(go.Scatter(x=df.time, y=df.opposite_boundary, name="Opposite boundary", line={"width": 2, "color": "#39baff"}))
        fig.add_trace(go.Scatter(x=df.time, y=df.lane_midpoint, name="Channel midpoint", line={"width": 1, "dash": "dot", "color": "#7885a6"}))
    fig.update_layout(height=height, template="plotly_dark", paper_bgcolor="#030307", plot_bgcolor="#030307", xaxis_rangeslider_visible=False,
                      margin=dict(l=10, r=10, t=20, b=10))
    return fig


try:
    catalog = market_catalog()
except Exception as exc:
    catalog = [{"symbol": item} for item in ["BTC", "xyz:GOLD", "xyz:XYZ100", "xyz:MU", "xyz:NVDA", "xyz:SNDK"]]
    st.warning(f"Live market discovery failed; using the priority list: {exc}")
symbols = [item["symbol"] for item in catalog]

with st.sidebar:
    st.header("Channel scan")
    ticker = st.selectbox("Hyperliquid market", symbols)
    timeframe_options = {"15 minutes": "15m", "1 hour": "1h", "4 hours": "4h", "8 hours": "8h", "1 day": "1d", "1 week": "1wk"}
    timeframe_label = st.selectbox("Timeframe", list(timeframe_options), index=2)
    interval = timeframe_options[timeframe_label]
    propose_clicked = st.button("1 · Find channels", width="stretch")

    if propose_clicked:
        try:
            with st.spinner("Loading Hyperliquid and fitting the lane..."):
                snap = load_market(ticker, "Hyperliquid", interval)
                snap.extras = record_market_snapshot(ticker, snap.extras)
                proposals = propose_neutral_lanes(snap.candles)
                st.session_state["candidate"] = {
                    "ticker": ticker, "interval": interval, "snapshot": snap, "proposals": proposals,
                }
                st.session_state.pop("analysis", None)
                st.rerun()
        except Exception as exc:
            st.error(f"Could not propose a lane: {exc}")

    candidate = st.session_state.get("candidate")
    candidate_matches = bool(candidate and candidate["ticker"] == ticker and candidate["interval"] == interval)
    if candidate and not candidate_matches:
        st.info("Market or timeframe changed. Run a new channel scan.")
    if candidate_matches:
        st.divider()
        st.caption("Review the ranked channels")
        proposal_options = list(range(len(candidate["proposals"])))
        proposal_index = st.selectbox(
            "Channel", proposal_options,
            format_func=lambda index: (
                f"{index + 1}. {candidate['proposals'][index]['channel_direction']} · "
                f"{candidate['proposals'][index]['detected_position']} · "
                f"{'reaction found' if candidate['proposals'][index]['reaction_found'] else 'no recent reaction'}"
            ),
        )
        selected_proposal = candidate["proposals"][proposal_index]
        analyze_clicked = st.button("2 · Analyze selected channel", type="primary", width="stretch")
    else:
        analyze_clicked = False
    st.caption("No wallet or trading permission is used. Analysis reads public Hyperliquid data only.")

if analyze_clicked and candidate_matches:
    try:
        with st.spinner("Freezing and evaluating the selected channel..."):
            snap = candidate["snapshot"]
            lane_position = selected_proposal["lane_position"]
            result = analyze_lane(
                snap.candles, lane_position, selected_proposal["anchor1_time"], selected_proposal["anchor1_price"],
                selected_proposal["anchor2_time"], selected_proposal["anchor2_price"], snap.extras,
                selected_proposal["opposite_offset"],
            )
            evaluated = evaluate_pending(ticker, interval, snap.candles)
            setup_id, created = save_setup(result, {
                "ticker": ticker, "market": "Hyperliquid", "interval": interval,
                "line_role": lane_position, "line_price": result["line_price"], "extras": snap.extras,
            }, None)
            st.session_state["analysis"] = {
                "result": result, "source": snap.source, "warnings": snap.warnings,
                "extras": snap.extras, "macro": macro_snapshot(), "ticker": ticker,
                "interval": interval, "line_role": lane_position, "setup_id": setup_id,
                "created": created, "evaluated": evaluated,
                "proposal_index": proposal_index, "channel_direction": selected_proposal["channel_direction"],
                "stats": comparable_stats(interval, lane_position, result["regime"]),
            }
    except Exception as exc:
        st.error(f"Could not analyze the selected channel: {exc}")

analysis_tab, journal_tab, method_tab = st.tabs(["Lane analysis", "Research journal", "Method"])

with analysis_tab:
    if candidate_matches:
        proposal = selected_proposal
        proposed_frame = add_channel(candidate["snapshot"].candles, proposal)
        st.plotly_chart(chart(proposed_frame, ticker), width="stretch")
        st.caption(
            f"{proposal['channel_direction']} channel · {proposal['detected_position']} · "
            f"{proposal['touches']} fitted contacts · structure score {proposal['fit_score']:.0f}/100. "
            "Choose another ranked channel if this structure is not useful."
        )
    else:
        st.info("Choose a Hyperliquid market, then select **Find channels**.")

    package = st.session_state.get("analysis")
    if package and candidate_matches and package["ticker"] == ticker and package.get("proposal_index") == proposal_index:
        result = package["result"]
        if package["created"]:
            st.success(f"Setup #{package['setup_id']} was saved with the selected channel.")
        else:
            st.info(f"Exact duplicate of setup #{package['setup_id']}; no second record was created.")
        if package["evaluated"]:
            st.caption(f"Added {package['evaluated']} matured outcome labels from earlier setups.")

        colors = {"REJECTION READY": "#16c784", "BOUNCE READY": "#16c784", "WAIT FOR REACTION": "#f5b942",
                  "STAND ASIDE": "#f5b942", "BREAKOUT PRESSURE": "#ea3943", "BREAKDOWN PRESSURE": "#ea3943"}
        decision_labels = {
            "REJECTION READY": "SHORT SETUP SUPPORTED",
            "BOUNCE READY": "LONG SETUP SUPPORTED",
            "WAIT FOR REACTION": "WAIT — REACTION NOT CONFIRMED",
            "STAND ASIDE": "NO TRADE — SIGNALS ARE MIXED",
            "BREAKOUT PRESSURE": "DO NOT SHORT — BREAKOUT RISK",
            "BREAKDOWN PRESSURE": "DO NOT GO LONG — BREAKDOWN RISK",
        }
        st.markdown(f"<h2 style='color:{colors[result['verdict']]};margin-bottom:0'>{decision_labels[result['verdict']]}</h2>", unsafe_allow_html=True)
        if not result["eligible"]:
            st.warning("No qualifying event: a recent completed candle must contact the moving boundary and close back inside the lane.")
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Return-inside score", f"{result['score']} / 100", help="Evidence that price will move back inside the lane. This is not a win probability.")
        c2.metric("Data coverage", f"{result['confidence']}%")
        c3.metric("Projected boundary", f"{result['line_price']:,.4f}")
        c4.metric("Distance", f"{result['distance_atr']:+.2f} ATR")
        c5.metric("Regime", result["regime"])

        left, right = st.columns([3, 2])
        with left:
            st.subheader("Evidence ledger")
            st.dataframe([{"Group": e["group"], "Signal": e["name"], "Reading": e["value"],
                           "Return-inside points": e["points"], "Meaning": e["interpretation"]}
                          for e in result["evidence"]], hide_index=True, width="stretch")
        with right:
            st.subheader("Decision map")
            if result["verdict"] in {"REJECTION READY", "BOUNCE READY"}:
                action = "Short confirmation" if result["lane_position"] == "Top of lane" else "Long confirmation"
                st.write(f"**{action}:** {result['trigger']:,.4f}")
                st.write(f"**Invalidation:** {result['invalidation']:,.4f}")
                st.write(f"**1R / 2R:** {result['targets'][0]:,.4f} / {result['targets'][1]:,.4f}")
                if result["lane_targets"]:
                    st.write(f"**Midpoint / far boundary:** {result['lane_targets'][0]:,.4f} / {result['lane_targets'][1]:,.4f}")
            else:
                if result["lane_position"] == "Top of lane":
                    st.warning("Do not short this top reaction yet. The rejection is not strong enough, and price may continue above the lane. This is not a recommendation to go long.")
                else:
                    st.warning("Do not go long on this bottom reaction yet. The bounce is not strong enough, and price may continue below the lane. This is not a recommendation to short.")
            stats = package["stats"]
            if stats["n"] >= 30:
                st.metric("10-candle expected R", f"{stats['expected_r']:+.2f}R")
                st.caption(f"{stats['n']} comparable forward outcomes; {stats['win_rate']:.0%} ended positive.")
            else:
                st.info(f"Research mode: {stats['n']} / 30 comparable outcomes. Probability remains hidden.")

        with st.expander("Hyperliquid and macro context"):
            st.json({"hyperliquid": package["extras"], "fred": package["macro"]})
        if hermes_configured() and st.button("Ask local Hermes to review this setup"):
            try:
                payload = {k: v for k, v in result.items() if k != "data"}
                payload["hyperliquid"] = package["extras"]
                payload["macro"] = package["macro"]
                st.session_state["hermes_review"] = review_setup(payload)
            except Exception as exc:
                st.error(f"Hermes review failed: {exc}")
        if st.session_state.get("hermes_review"):
            st.markdown(st.session_state["hermes_review"])
        for warning in package["warnings"]:
            st.warning(warning)
        export = {k: v for k, v in result.items() if k != "data"}
        export.update({"setup_id": package["setup_id"], "ticker": ticker, "source": package["source"]})
        st.download_button("Download setup JSON", json.dumps(export, indent=2, default=str),
                           f"setup-{package['setup_id']}-{ticker.replace(':', '-')}.json", "application/json")

with journal_tab:
    journal = journal_frame()
    if journal.empty:
        st.info("The journal will populate after the first approved lane analysis.")
    else:
        completed = journal.dropna(subset=["r_10"])
        j1, j2, j3 = st.columns(3)
        j1.metric("Frozen setups", len(journal))
        j2.metric("10-candle outcomes", len(completed))
        j3.metric("Average realized R", f"{completed.r_10.mean():+.2f}R" if len(completed) else "Collecting")
        st.dataframe(journal, hide_index=True, width="stretch")
        st.download_button("Download journal CSV", journal.to_csv(index=False), "channel-edge-journal.csv", "text/csv")

with method_tab:
    st.subheader("What is measured")
    st.markdown(
        "- Hyperliquid is the execution-market source of truth, including HIP-3 markets.\n"
        "- A lane is two parallel moving boundaries; the active boundary is fitted from confirmed pivots.\n"
        "- The proposal remains editable and is frozen only after approval.\n"
        "- A reaction requires contact and a completed close back inside the lane.\n"
        "- At the top, weak rejection evidence means do not short. At the bottom, weak bounce evidence means do not go long.\n"
        "- A warning against one trade direction is not a recommendation to trade the opposite direction.\n"
        "- FRED context is recorded but receives no assumed directional weight.\n"
        "- Expected R is hidden until 30 comparable forward outcomes exist."
    )
    st.caption(f"UTC time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}")
