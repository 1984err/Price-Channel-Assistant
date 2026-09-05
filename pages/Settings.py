from __future__ import annotations

import pandas as pd
import streamlit as st

from app_settings import save_secret
from coinalyze_data import configured as coinalyze_configured, test_connection
from focused_channels import evidence_coverage
from research_service import (autostart_enabled, enrichment_status, request_scan, service_status,
                              set_autostart, start_enrichment_backfill, start_service, stop_service)
from telegram_alerts import credentials, save_credentials
from canonical_store import (cross_exchange_status, data_quality_frame, storage_status,
                             symbol_mapping_frame)
from system_audit import finalization_report


st.set_page_config(page_title="Settings · Strategy Designer", page_icon="SD", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #23263a}[data-testid="stSidebarNav"]{display:none}
</style>""", unsafe_allow_html=True)

with st.sidebar:
    st.image("assets/strategy-designer-logo.png", width="stretch")
    st.page_link("app.py", label="Research board", icon="🏆")
    st.page_link("pages/New_Study.py", label="Create a study", icon="🧪")
    st.page_link("pages/VWAP_Return_Zone.py", label="VWAP return zone", icon="🧲")
    st.page_link("pages/Secondary_Research.py", label="Channel study", icon="📐")
    st.page_link("pages/Research_Inbox.py", label="AI research inbox", icon="🧠")
    st.page_link("pages/Settings.py", label="Settings", icon="⚙️")

st.title("Settings")
st.caption("Collector, alert and local data-connection controls.")

status = service_status()
one, two, three, four = st.columns(4)
collector_label = "Running" if status.get("healthy") else "Needs attention" if status["running"] else "Stopped"
one.metric("Collector", collector_label)
two.metric("Markets", status.get("markets") or 0)
two.caption("Current volume-ranked research universe")
three.metric("Order flow", "Connected" if status.get("orderflow_connected") else "Reconnecting")
database_mb = float(status.get("database_bytes") or 0) / (1024 * 1024)
four.metric("Research storage", f"{database_mb:,.0f} MB")
four.caption("Local database; compact event records are kept permanently")
if status.get("last_scan"):
    checked = pd.to_datetime(status["last_scan"], utc=True, errors="coerce")
    st.caption(f"Last completed scan: {checked.strftime('%Y-%m-%d %H:%M UTC') if pd.notna(checked) else status['last_scan']}")
if status.get("last_error"):
    st.warning(status["last_error"])
if status["running"] and not status.get("healthy"):
    st.warning("The collector process is active, but it has not completed a recent market scan. Restart collection after checking the internet connection.")

left, middle, right = st.columns(3)
if status["running"]:
    if left.button("Stop collection", width="stretch"):
        ok, message = stop_service(); (st.success if ok else st.error)(message); st.rerun()
elif left.button("Start collection", type="primary", width="stretch"):
    ok, message = start_service(); (st.success if ok else st.error)(message); st.rerun()
if middle.button("Check markets now", width="stretch"):
    ok, message = request_scan(); (st.success if ok else st.error)(message)
if right.button("Refresh status", width="stretch"):
    st.cache_data.clear(); st.rerun()

automatic = autostart_enabled()
desired = st.checkbox("Start research automatically when I sign in", value=automatic)
if desired != automatic:
    ok, message = set_autostart(desired); (st.success if ok else st.error)(message); st.rerun()

st.subheader("Data health")
storage = storage_status()
total_gb = storage["total_bytes"] / 1024 ** 3
cap_gb = storage["cap_bytes"] / 1024 ** 3
parquet_mb = storage["parquet_bytes"] / 1024 ** 2
a, b, c = st.columns(3)
a.metric("Canonical snapshots", f"{storage['snapshots']:,}")
b.metric("Compressed market data", f"{parquet_mb:,.1f} MB")
c.metric("Storage budget", f"{total_gb:.2f} of {cap_gb:.0f} GB")
st.progress(min(1.0, storage["percent_used"] / 100), text=f"{storage['percent_used']:.1f}% of the local research limit used")
st.caption("Market measurements are stored once in compressed Parquet and referenced by studies. Missing intervals are recorded rather than silently treated as valid evidence.")
gaps = data_quality_frame(20)
if gaps.empty:
    st.success("No canonical collection gaps have been recorded.")
else:
    with st.expander(f"Recorded collection gaps ({storage['gaps']})"):
        display = gaps.copy()
        display["Gap minutes"] = pd.to_numeric(display.observed_gap_seconds, errors="coerce").div(60).round(1)
        display = display.rename(columns={"canonical_symbol": "Market", "started_at": "Started",
                                          "ended_at": "Ended", "source": "Source"})
        st.dataframe(display[["Source", "Market", "Started", "Ended", "Gap minutes", "reason"]],
                     hide_index=True, width="stretch")

st.subheader("Cross-exchange evidence")
alignment = cross_exchange_status(24)
spot_state = "Connected" if status.get("binance_spot_connected") else "Reconnecting"
futures_state = "Connected" if status.get("binance_futures_connected") else "Reconnecting"
left, middle, right, newest = st.columns(4)
left.metric("Binance spot", spot_state)
middle.metric("Binance futures", futures_state)
right.metric("Comparable markets", alignment["eligible_markets"])
newest.metric("Latest valid markets", f"{alignment['latest_aligned']} of {alignment['latest_rows']}")
if alignment["rows"]:
    aligned_value = float(alignment["aligned_percent"] or 0)
    st.metric("Verified 30-second comparisons", f"{aligned_value:.1f}%",
              help="Buckets containing fresh Hyperliquid, Binance spot and Binance futures data with synchronized exchange timestamps.")
    st.progress(min(1.0, aligned_value / 100))
    details = []
    if alignment.get("p95_exchange_skew_ms") is not None:
        details.append(f"95% timestamp skew: {alignment['p95_exchange_skew_ms']:,.0f} ms")
    if alignment.get("latest_bucket"):
        details.append(f"latest bucket: {alignment['latest_bucket']}")
    if details:
        st.caption(" · ".join(details))
    if alignment.get("missing"):
        readable = {key.replace("_ws", "").replace("_", " ").title(): value
                    for key, value in alignment["missing"].items()}
        st.caption("Invalid or missing bucket counts: " + ", ".join(f"{k} {v}" for k, v in readable.items()))
else:
    st.info("Cross-exchange validation begins after all three public streams have produced a fresh shared bucket.")
for error in (status.get("binance_spot_error"), status.get("binance_futures_error")):
    if error:
        st.caption(f"Connection note: {error}")
with st.expander("Verified market mappings"):
    mappings = symbol_mapping_frame()
    if mappings.empty:
        st.write("No exact Binance spot/futures matches are active yet.")
    else:
        st.dataframe(mappings, hide_index=True, width="stretch")

st.subheader("Telegram")
token, chat_id = credentials()
st.write("Connected" if token and chat_id else "Not connected")
st.caption("This page stores the Telegram connection only. Each study page controls its own available messages and trade-alert presets.")
with st.form("telegram_connection", clear_on_submit=True):
    entered_token = st.text_input("BotFather HTTP API token", type="password",
                                  placeholder="Leave blank to keep the stored token")
    entered_chat = st.text_input("Destination chat ID", type="password",
                                 placeholder="Leave blank to keep the stored chat ID")
    save_telegram = st.form_submit_button("Save Telegram connection", type="primary")
if save_telegram:
    new_token = entered_token.strip() or token
    new_chat = entered_chat.strip() or chat_id
    if not new_token or not new_chat:
        st.error("Both the bot token and destination chat ID are required for the initial connection.")
    else:
        save_credentials(new_token, new_chat)
        st.success("Telegram connection saved locally in the Git-ignored .env file.")
        st.rerun()

st.subheader("Research data connections")
st.write("Coinalyze connected" if coinalyze_configured() else "Coinalyze not connected")
with st.form("coinalyze_key", clear_on_submit=True):
    key = st.text_input("Coinalyze API key", type="password")
    save_key = st.form_submit_button("Save and test")
if save_key:
    if not key.strip():
        st.error("Enter a Coinalyze API key.")
    else:
        ok, message = test_connection(key)
        if ok:
            save_secret("COINALYZE_API_KEY", key); st.success(message); st.rerun()
        else:
            st.error(message)
if coinalyze_configured():
    coverage = evidence_coverage()
    st.caption(f"Cross-exchange evidence exists for {coverage['enriched']} of {coverage['contacts']} legacy channel contacts.")
    st.info("This optional backfill revisits older eligible **channel contacts** and adds Coinalyze derivatives measurements that are still available—such as open-interest change, liquidations and taker flow. It does not create missing historical order flow, change outcomes, or backfill the VWAP study.")
    if st.button("Add available Coinalyze data to past channel contacts"):
        ok, message = start_enrichment_backfill(); (st.success if ok else st.error)(message)
    enrichment = enrichment_status()
    if enrichment.get("state") == "running":
        st.info(f"Backfill running: {enrichment.get('completed', 0)} of {enrichment.get('total', 0)}")

@st.cache_data(ttl=300, show_spinner=False)
def system_integrity_report():
    return finalization_report()


with st.expander("System integrity"):
    integrity = system_integrity_report()
    if integrity["ready"]:
        st.success("Strategy Designer is fully migrated and the research database passed its integrity check.")
    else:
        st.error("The final migration or an integrity check needs attention.")
    st.write(f"Active research records catalogued: {integrity['active_evidence_rows']:,}")
    st.write(f"Older evidence retained for audit: {integrity['archived_evidence_rows']:,}")
    st.caption("Older failed and superseded studies remain local so later results cannot erase the research history. Retired generic alerts are disabled.")
