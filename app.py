from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from analysis_engine import analyze_lane
from guidance import estimate_guidance
from journal import (evaluate_pending, favorite_markets, passive_event_dataset, passive_events_frame,
                     record_market_snapshot, save_setup, set_market_favorite)
from lane_detection import add_channel, propose_neutral_lanes
from market_data import list_hyperliquid_markets, load_market
from research_service import (autostart_enabled, backfill_status, ensure_running, request_scan,
                              service_status, set_autostart, start_backfill, start_service, stop_service)


st.set_page_config(page_title="Price Channel Assistant", page_icon="PCA", layout="wide")
st.markdown(
    """
    <style>
    .stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"] { background: #000; }
    [data-testid="stSidebar"] { background: #000; border-right: 1px solid #213564; }
    [data-testid="stImage"] button { display: none !important; }
    [data-testid="stMetric"] { background:#0b1020; border:1px solid #24345e; border-radius:12px; padding:12px; }
    .stButton > button[kind="primary"] { background:linear-gradient(90deg,#e52cdd,#7f3dff); border:1px solid #ff5bf3; color:white; }
    .stButton > button:not([kind="primary"]) { border:1px solid #2e82c9; }
    h1,h2,h3 { letter-spacing:.02em; }
    </style>
    """,
    unsafe_allow_html=True,
)
_, logo, _ = st.columns([1, 5, 1])
with logo:
    st.image("assets/price-channel-assistant-logo.png", width="stretch")
st.caption("Channel reaction guidance that improves as comparable events accumulate")


if "research_service_checked" not in st.session_state:
    ensure_running()
    st.session_state["research_service_checked"] = True


def research_counts() -> tuple[int, int]:
    data = passive_events_frame(limit=1_000_000)
    if data.empty:
        return 0, 0
    return len(data), int(data.status.eq("complete").sum())


@st.cache_data(ttl=300, show_spinner=False)
def market_catalog() -> list[dict]:
    return list_hyperliquid_markets()


def chart(frame: pd.DataFrame, symbol: str) -> go.Figure:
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
        fig.add_trace(go.Scatter(x=df.time, y=df.opposite_boundary, name="Opposite boundary", line={"width": 2, "color": "#39baff"}))
        fig.add_trace(go.Scatter(x=df.time, y=df.lane_midpoint, name="Channel midpoint", line={"width": 1, "dash": "dot", "color": "#7885a6"}))
    fig.update_layout(height=520, template="plotly_dark", paper_bgcolor="#000", plot_bgcolor="#000",
                      xaxis_rangeslider_visible=False, margin=dict(l=10, r=10, t=20, b=10))
    return fig


try:
    catalog = market_catalog()
except Exception as exc:
    catalog = [{"symbol": item, "day_notional_volume": 0, "asset_class": "unknown",
                "liquidity_group": "unknown", "volume_percentile": 0}
               for item in ["BTC", "xyz:GOLD", "xyz:XYZ100"]]
    st.warning(f"Live market discovery failed: {exc}")

favorites = favorite_markets()
catalog.sort(key=lambda item: (0 if item["symbol"] in favorites else 1,
                               -float(item.get("day_notional_volume") or 0)))
details = {item["symbol"]: item for item in catalog}
symbols = list(details)

with st.sidebar:
    st.page_link("app.py", label="Channel Assistant", icon="🏠")
    st.page_link("pages/Boundary_Opportunities.py", label="Boundary Opportunities", icon="🎯")
    st.page_link("pages/Pattern_Research.py", label="Pattern Research", icon="📊")
    st.divider()
    st.header("Research collection")
    research = service_status()
    total_events, completed_events = research_counts()
    if research["running"]:
        st.success("Running automatically")
    else:
        st.error("Stopped — no new research is being collected")
    if research.get("last_scan"):
        last_scan = pd.to_datetime(research["last_scan"], utc=True, errors="coerce")
        st.caption(f"Last full scan: {last_scan.strftime('%Y-%m-%d %H:%M UTC') if pd.notna(last_scan) else research['last_scan']}")
    else:
        st.caption("Waiting for the first full market scan")
    st.caption(f"{total_events:,} channel contacts · {completed_events:,} completed outcomes")
    control_left, control_right = st.columns(2)
    if research["running"]:
        if control_left.button("Stop", width="stretch", key="stop_research"):
            ok, message = stop_service()
            (st.success if ok else st.error)(message)
            st.rerun()
    else:
        if control_left.button("Start", type="primary", width="stretch", key="start_research"):
            ok, message = start_service()
            (st.success if ok else st.error)(message)
            st.rerun()
    if control_right.button("Refresh status", width="stretch", key="refresh_research"):
        st.rerun()
    if st.button("Scan markets now", width="stretch", key="scan_now"):
        ok, message = request_scan()
        (st.success if ok else st.error)(message)
    st.caption("Scan now requests a new full scan. Refresh status only reloads the numbers shown here.")
    backfill = backfill_status()
    if backfill.get("running"):
        st.info("Historical backfill is running in the background")
    elif backfill.get("state") == "complete":
        st.caption("Historical backfill completed")
    elif backfill.get("state") == "failed":
        st.error(f"Backfill failed: {backfill.get('error', 'unknown error')}")
    if st.button("Run historical backfill", width="stretch", disabled=bool(backfill.get("running"))):
        ok, message = start_backfill()
        (st.success if ok else st.error)(message)
        if ok:
            st.rerun()
    automatic = autostart_enabled()
    desired_automatic = st.checkbox("Start automatically when I sign in", value=automatic)
    if desired_automatic != automatic:
        ok, message = set_autostart(desired_automatic)
        (st.success if ok else st.error)(message)
        if ok:
            st.rerun()
    st.divider()
    st.header("Analyze a channel reaction")
    requested_ticker = st.session_state.get("opportunity_ticker")
    ticker_index = symbols.index(requested_ticker) if requested_ticker in symbols else 0
    ticker = st.selectbox(
        "Market", symbols, index=ticker_index,
        format_func=lambda symbol: f"{'★ ' if symbol in favorites else ''}{symbol} · ${float(details[symbol].get('day_notional_volume') or 0):,.0f} volume",
    )
    is_favorite = ticker in favorites
    chosen_favorite = st.checkbox("Keep at top", value=is_favorite, key=f"favorite_{ticker}")
    if chosen_favorite != is_favorite:
        set_market_favorite(ticker, chosen_favorite)
        st.rerun()
    timeframe_options = {"15 minutes": "15m", "1 hour": "1h", "4 hours": "4h", "8 hours": "8h", "1 day": "1d"}
    requested_timeframe = st.session_state.get("opportunity_timeframe", "4h")
    timeframe_index = list(timeframe_options.values()).index(requested_timeframe) if requested_timeframe in timeframe_options.values() else 2
    timeframe_label = st.selectbox("Channel timeframe", list(timeframe_options), index=timeframe_index)
    interval = timeframe_options[timeframe_label]
    find_clicked = st.button("1 · Find channels", width="stretch")

    if find_clicked:
        try:
            with st.spinner("Finding channel structures..."):
                channel_snapshot = load_market(ticker, "Hyperliquid", interval)
                proposals = propose_neutral_lanes(channel_snapshot.candles)
                st.session_state["candidate"] = {
                    "ticker": ticker, "interval": interval, "snapshot": channel_snapshot, "proposals": proposals,
                }
                st.session_state.pop("analysis", None)
                st.rerun()
        except Exception as exc:
            st.error(f"Could not find channels: {exc}")

    candidate = st.session_state.get("candidate")
    candidate_matches = bool(candidate and candidate["ticker"] == ticker and candidate["interval"] == interval)
    if candidate and not candidate_matches:
        st.info("Market or timeframe changed. Find channels again.")
    if candidate_matches:
        options = list(range(len(candidate["proposals"])))
        proposal_index = st.selectbox(
            "Detected channel", options,
            format_func=lambda index: (
                f"{index + 1}. {candidate['proposals'][index]['channel_direction']} · "
                f"{candidate['proposals'][index]['detected_position']}"
            ),
        )
        selected = candidate["proposals"][proposal_index]
        analyze_clicked = st.button("2 · Analyze reaction", type="primary", width="stretch")
    else:
        analyze_clicked = False
    st.caption("Public market data only. No wallet or trading permission is used.")

if analyze_clicked and candidate_matches:
    try:
        with st.spinner("Comparing this reaction with collected events..."):
            reaction_interval = "15m" if interval == "15m" else "1h"
            reaction_snapshot = candidate["snapshot"] if reaction_interval == interval else load_market(ticker, "Hyperliquid", reaction_interval)
            reaction_snapshot.extras = record_market_snapshot(ticker, reaction_snapshot.extras)
            result = analyze_lane(
                reaction_snapshot.candles, selected["lane_position"], selected["anchor1_time"], selected["anchor1_price"],
                selected["anchor2_time"], selected["anchor2_price"], reaction_snapshot.extras,
                selected["opposite_offset"],
            )
            research_interval = f"{interval} channel / {reaction_interval} reaction"
            evaluate_pending(ticker, research_interval, reaction_snapshot.candles)
            if result["event_time"]:
                save_setup(result, {
                    "ticker": ticker, "market": "Hyperliquid", "interval": research_interval,
                    "line_role": selected["lane_position"], "line_price": result["line_price"],
                    "extras": reaction_snapshot.extras,
                })
            st.session_state["analysis"] = {
                "ticker": ticker, "interval": interval, "proposal_index": proposal_index,
                "direction": selected["channel_direction"], "result": result,
                "extras": reaction_snapshot.extras,
            }
    except Exception as exc:
        st.error(f"Could not analyze this reaction: {exc}")

if candidate_matches:
    st.plotly_chart(chart(add_channel(candidate["snapshot"].candles, selected), ticker), width="stretch")
    st.caption(
        f"{selected['channel_direction']} channel · {selected['detected_position']} · "
        f"{selected['touches']} fitted contacts. Select another detected channel if this one does not match the structure you are studying."
    )
else:
    st.info("Choose a market and timeframe, then select **Find channels**.")

package = st.session_state.get("analysis")
if package and candidate_matches and package["ticker"] == ticker and package["proposal_index"] == proposal_index:
    result, extras = package["result"], package["extras"]
    observed_labels = {
        "UPPER REJECTION CONFIRMED": "Price has returned from the upper boundary",
        "LOWER BOUNCE CONFIRMED": "Price has returned from the lower boundary",
        "UPPER REJECTION DEVELOPING": "Upper-boundary return is developing",
        "LOWER BOUNCE DEVELOPING": "Lower-boundary return is developing",
        "CONTACT UNRESOLVED": "Boundary contact is unresolved",
        "NO BOUNDARY EVENT": "No recent boundary contact",
        "BREAKOUT ACCEPTED": "Price is holding above the upper boundary",
        "BREAKDOWN ACCEPTED": "Price is holding below the lower boundary",
    }
    st.header(observed_labels.get(result["verdict"], result["verdict"]))
    ratio = extras.get("recent_taker_buy_sell_ratio")
    current_features = {
        "cvd_share": None if ratio is None else (float(ratio) - 1) / max(float(ratio) + 1, 1e-12),
        "open_interest_change_pct": extras.get("open_interest_change_pct"),
        "book_imbalance": extras.get("book_imbalance"), "spread_bps": extras.get("spread_bps"),
    }
    meta = details[ticker]
    estimate = estimate_guidance(
        passive_event_dataset(), ticker=ticker, timeframe=interval,
        side="Upper" if result["lane_position"] == "Top of lane" else "Lower",
        direction=package["direction"], distance_atr=abs(float(result["distance_atr"])),
        asset_class=meta.get("asset_class"), liquidity_group=meta.get("liquidity_group"),
        current_features=current_features,
    )
    if estimate["available"]:
        estimates = {row["Outcome"]: row for row in estimate["rows"]}
        cols = st.columns(3)
        for column, outcome in zip(cols, ("Rejection", "Breakthrough", "Unresolved / chop")):
            row = estimates[outcome]
            column.metric(outcome, f"{row['Estimate']:.0%}", f"range {row['Low']:.0%}–{row['High']:.0%}")
        leader = max(estimate["rows"], key=lambda row: row["Estimate"])
        st.info(
            f"Current research leans toward **{leader['Outcome'].lower()}**, but evidence is {estimate['status'].lower()}. "
            f"Based on {estimate['events']} completed comparable events ({estimate['comparison_scope']}; {estimate['tier']})."
        )
    else:
        st.warning(f"Guidance unavailable: {estimate['reason']} Run the historical backfill and keep the collector active.")

    st.subheader("What the line is doing now")
    summary = [
        f"Price is {abs(result['distance_atr']):.2f} ATR from the projected boundary.",
        "A sweep beyond the boundary was observed." if result["sweep"] else "No qualifying sweep was observed.",
        "The latest completed reaction candle is inside the channel." if result["closed_inside"] else "The latest completed reaction candle is outside the channel.",
        "Outward pressure failed to hold price outside." if result["pressure_failure"] else "No pressure-failure anomaly is currently confirmed.",
    ]
    st.markdown("\n".join(f"- {item}" for item in summary))
    st.caption("Guidance is descriptive and provisional. The background collector improves the comparison set over time; no profitable edge is guaranteed.")

with st.expander("How this works"):
    st.markdown(
        "The visible app stays simple. In the background, the collector watches qualified Hyperliquid markets on "
        "15-minute, 4-hour and daily channels. It stores normalized approach, contact and after-contact measurements, "
        "then labels strong rejection, strong breakthrough, break-then-reject and chop outcomes. Guidance searches the "
        "most specific reliable sample available: exact asset, then asset class and liquidity group, then the wider market."
    )
