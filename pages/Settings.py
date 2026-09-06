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
from collection_health import coverage_frame, source_freshness, growth_summary
from context_data import status_frame as context_status, import_etf_csv, series_status_frame, cryptodata_key


st.set_page_config(page_title="Settings · Market Research Hub", page_icon="🔎", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #23263a}
</style>""", unsafe_allow_html=True)

st.title("Data & Settings")
st.caption("Collector, alert and local data-connection controls.")

status = service_status()
one, two, three, four = st.columns(4)
collector_label = "Running" if status.get("healthy") else "Needs attention" if status["running"] else "Stopped"
one.metric("Collector", collector_label)
two.metric("Markets", status.get("markets") or 0)
two.caption("Current volume-ranked research universe")
three.metric("Order flow", "Connected" if status.get("orderflow_connected") else "Not current")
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
st.caption("Raw snapshots: 45-day default retention and a separate 4 GiB budget. Compact context: 256 MiB budget with retained revisions. Expired raw partitions are summarized before removal; pinned research evidence is retained.")
growth = growth_summary()
if growth["daily_growth_bytes"] is None:
    st.info(f"Measuring storage growth: {growth['measured_hours']:.0f} hours recorded. A daily estimate needs at least 24 hours.")
else:
    st.caption(f"Measured net storage growth: {growth['daily_growth_bytes']/1024**2:+.1f} MiB/day, including SQLite and contextual data.")
freshness = source_freshness()
if not freshness.empty:
    st.dataframe(freshness, hide_index=True, width="stretch")
with st.expander("Expected versus received observations — last 24 hours"):
    coverage = coverage_frame()
    if coverage.empty:
        st.info("Coverage denominators begin when the updated collector starts. Earlier uptime is not reconstructed.")
    else:
        st.dataframe(coverage, hide_index=True, width="stretch")
        st.caption("Coverage counts expected time slots, including outages. This differs from alignment among observations that arrived.")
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
spot_state = "Connected" if status.get("binance_spot_connected") else "Not current"
futures_state = "Connected" if status.get("binance_futures_connected") else "Not current"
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

st.subheader("Daily research context")
st.caption('CryptoDataAPI key: '+('configured' if cryptodata_key() else 'not configured')+'. ETF report snapshots are checked every six hours; volatility is captured daily.')
with st.expander('CryptoDataAPI connection'):
    with st.form('cryptodata_connection'):
        new_key=st.text_input('Free API key',type='password',help='Stored in the local ignored .env file. Leave blank to keep the existing key.')
        save_key=st.form_submit_button('Save provider key')
    if save_key and new_key.strip():
        save_secret('CRYPTODATA_API_KEY',new_key)
        st.success('Key saved. Context collection reads it on its next scheduled check.')
st.dataframe(context_status(), hide_index=True, width="stretch")
st.info('CryptoDataAPI ETF records use our capture dates. Their trading dates are unverified, so the app keeps them as latest-report snapshots and does not sum repeated reports. Volatility values are provider-computed measurements, not forecasts of price direction.')
st.caption("Historical dates describe the data. These feeds do not provide verified historical publication times, so tests can use values only after this app first captured them. Corrections are retained as new versions.")
st.info("ETF holdings-based estimates have partial issuer coverage and are separate from reported ETF net flows. Neither measures all institutional activity. Farside's automated downloads are blocked; reported BTC/ETH flows can be imported below.")
with st.expander("ETF coverage and latest date for each fund", expanded=True):
    etf_series = series_status_frame("etf_holdings")
    if not etf_series.empty:
        st.dataframe(etf_series, hide_index=True, width="stretch")
        stale_series = int((etf_series["Age in calendar days"] > 7).sum())
        if stale_series:
            st.warning(f"{stale_series} ETF series have no observation within seven calendar days. A successful API request does not make these series current.")
with st.expander("Import reported BTC / ETH ETF flows"):
    st.write("CSV columns: date, asset, fund, net_flow_usd. Use BTC or ETH; fund is a ticker or TOTAL. Values must be in USD, not millions. Optional published_at must include a timezone.")
    st.download_button("Download CSV template", "date,asset,fund,net_flow_usd,published_at\n", "etf-flow-template.csv", "text/csv")
    upload = st.file_uploader("ETF flow CSV", type=["csv"])
    provenance = st.text_input("Source page URL", placeholder="https://...")
    if st.button("Import ETF flow CSV", disabled=upload is None):
        try:
            added = import_etf_csv(upload.getvalue().decode("utf-8-sig"), provenance)
            st.success(f"Saved {added} new values or revisions. Existing identical rows were skipped.")
        except (ValueError, UnicodeError) as exc:
            st.error(str(exc))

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
        st.success("Market Research Hub is fully migrated and the research database passed its integrity check.")
    else:
        st.error("The final migration or an integrity check needs attention.")
    st.write(f"Active research records catalogued: {integrity['active_evidence_rows']:,}")
    st.write(f"Older evidence retained for audit: {integrity['archived_evidence_rows']:,}")
    st.caption("Older failed and superseded studies remain local so later results cannot erase the research history. Retired generic alerts are disabled.")
