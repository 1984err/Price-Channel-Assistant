from __future__ import annotations

import json
from uuid import uuid4

import pandas as pd
import streamlit as st

from hermes_adapter import configured
from study_registry import (DATA_CATALOG, UNAVAILABLE_CATALOG, available_market_catalog,
                            proposal_specification, proposals_frame, submit_thesis)
from study_modules import get_study_module, proposal_modules
from quant_workflow import (append_live_outcome, experiments_frame, live_validation_frame, record_live_signal,
                            feature_searches_frame, save_frozen_specification, specifications_frame,
                            start_historical_job, validate_specification, workflow_jobs_frame)
from prospective_orderflow import collection_frame, collection_summary
from discovery_search import available_search_features, run_controlled_search
from study_notifications import (notification_enabled, set_notification_enabled,
                                 trade_definition_status)


st.set_page_config(page_title="Create a Study · Strategy Designer", page_icon="SD", layout="wide")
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

st.title("Create a Study")
st.caption("State the market behavior you want challenged. A critique is not approval and never changes a live study.")

@st.cache_data(ttl=600, show_spinner=False)
def market_catalog() -> list[dict]:
    return available_market_catalog()


catalog_options = market_catalog()
symbols = [str(item["symbol"]) for item in catalog_options]
labels = {
    str(item["symbol"]): f"{item['symbol']} · {str(item.get('asset_class') or 'market').title()}"
    for item in catalog_options
}

market_scope = st.radio(
    "Market scope",
    ["Select markets", "All eligible Hyperliquid markets"],
    horizontal=True,
    help="All eligible markets means the study definition is not limited to named symbols. The actual test universe is volume-ranked when the study runs.",
)
use_all_markets = market_scope == "All eligible Hyperliquid markets"

with st.form("new_strategy_thesis", clear_on_submit=False):
    thesis = st.text_area(
        "Research thesis",
        placeholder="Example: After price moves deeply below the lower VWAP band, declining sell-price impact and replenishing bids identify a safer mean-reversion zone.",
        height=150,
    )
    timeframe = st.selectbox("Timeframe", ["15m", "4h", "1d", "Multiple timeframes"])
    default_markets = ["BTC"] if "BTC" in symbols else symbols[:1]
    selected_markets = st.multiselect(
        "Markets", symbols, default=default_markets,
        format_func=lambda value: labels.get(value, value),
        disabled=use_all_markets,
        placeholder="Select one or more API markets",
    )
    if use_all_markets:
        st.caption("The individual market selection is disabled because this proposal will cover the eligible volume-ranked universe.")
    submitted = st.form_submit_button("Ask Hermes to critique", type="primary", width="stretch")

if submitted:
    markets = ("All eligible Hyperliquid markets, volume-ranked when the test runs"
               if use_all_markets else ", ".join(selected_markets))
    if len(thesis.strip()) < 20:
        st.error("Describe the proposed behavior and why it might produce an advantage.")
    elif not use_all_markets and not selected_markets:
        st.error("Select at least one market.")
    elif not configured():
        st.error("Hermes is not available. The proposal was not submitted and no research changed.")
    else:
        try:
            with st.spinner("Hermes is testing the logic and checking available research capabilities."):
                proposal_id = submit_thesis(thesis, markets, timeframe)
            st.success(f"Proposal #{proposal_id} was reviewed and saved. No backfill or live study was started.")
            st.rerun()
        except Exception as exc:
            st.error(f"The thesis critique could not be completed: {exc}")

st.subheader("Available research data")
catalog = pd.DataFrame([{"Measurement": key, "Current coverage": value} for key, value in DATA_CATALOG.items()])
st.dataframe(catalog, hide_index=True, width="stretch")
with st.expander("Reusable study engines", expanded=True):
    st.write("Hermes can map a precise thesis to these engines instead of treating every indicator as a new application feature.")
    for module in proposal_modules():
        support = "Historical candles" if module.historical_support else "New live observations only"
        st.markdown(f"**{module.name}** — {module.purpose}")
        st.caption(f"{support} · Required control: {module.controls}")
with st.expander("Known limitations"):
    for key, value in UNAVAILABLE_CATALOG.items():
        st.write(f"**{key}:** {value}")

st.subheader("Reviewed proposals")
proposals = proposals_frame()
if proposals.empty:
    st.info("No thesis has been submitted through the workshop yet.")
else:
    for row in proposals.itertuples():
        critique = json.loads(row.critique_json or "{}")
        with st.expander(f"#{row.id} · {row.study_name or 'Unnamed thesis'} · {row.decision}", expanded=row.id == proposals.iloc[0].id):
            st.write(row.thesis)
            st.markdown(f"**Strongest flaw:** {critique.get('strongest_flaw', 'Not provided')}")
            st.markdown(f"**Falsifiable version:** {critique.get('falsifiable_thesis', 'Not provided')}")
            st.markdown(f"**Research engine:** {row.supported_engine.replace('_', ' ').title()}")
            st.markdown(f"**Frozen test:** {critique.get('frozen_test', 'Not provided')}")
            recommendations = critique.get("recommended_measurements") or []
            if recommendations:
                st.markdown("**Measurements Hermes recommends testing:**")
                for item in recommendations[:5]:
                    if isinstance(item, dict):
                        st.write(f"- **{item.get('measurement', 'Measurement')}:** {item.get('reason', '')}")
                        if item.get("control"):
                            st.caption(f"Control: {item['control']}")
                        if item.get("falsification_threshold"):
                            st.caption(f"Drop it if: {item['falsification_threshold']}")
                    else:
                        st.write(f"- {item}")
            else:
                st.caption("No additional measurement met the quantitative research standard for this proposal.")
            missing = critique.get("missing_data") or []
            if missing:
                st.warning("Unavailable or missing: " + ", ".join(map(str, missing)))
            if row.decision in {"READY FOR BACKFILL", "READY FOR PROSPECTIVE"}:
                try:
                    draft = proposal_specification(int(row.id))
                    errors = validate_specification(draft)
                    if errors:
                        st.error("The proposed test is not safe to freeze: " + " ".join(errors))
                    else:
                        mode = "prospective observation" if row.decision == "READY FOR PROSPECTIVE" else "historical test"
                        st.success(f"This proposal contains a complete {mode} definition.")
                        st.write(f"**Markets:** {', '.join(draft.markets)} · **Timeframe:** {draft.timeframe}")
                        st.write(f"**Evidence floor:** {draft.minimum_events} events across {draft.minimum_market_days} market days")
                        st.caption(f"Family search budget: {draft.maximum_family_tests} frozen versions")
                        with st.expander("Review the complete frozen definition"):
                            st.json(draft.canonical())
                        if st.button("Freeze this definition", key=f"freeze-{row.id}", type="primary"):
                            spec_id = save_frozen_specification(draft, source_proposal_id=int(row.id))
                            st.success(f"Frozen study version #{spec_id} was created. Its definition can no longer be edited.")
                            st.rerun()
                except Exception as exc:
                    st.error(f"The proposal cannot become a frozen study: {exc}")
            else:
                st.info("This proposal remains recorded, but it did not qualify for a frozen test.")

st.subheader("Frozen study versions")
frozen = specifications_frame()
if frozen.empty:
    st.info("No proposal has passed review and been frozen for testing yet.")
else:
    for row in frozen.itertuples():
        definition = json.loads(row.specification_json)
        module = get_study_module(str(definition.get("engine") or ""))
        with st.expander(f"Version #{row.id} · {definition.get('name')} · {row.current_state}", expanded=row.id == frozen.iloc[0].id):
            st.write(definition.get("thesis"))
            st.caption(f"Engine: {definition.get('engine', '').replace('_', ' ').title()} · {definition.get('timeframe')} · {', '.join(definition.get('markets') or [])}")
            runs = experiments_frame(int(row.id))
            jobs = workflow_jobs_frame(int(row.id))
            latest_job = jobs.iloc[0] if not jobs.empty else None
            if latest_job is not None:
                st.write(f"**Research job:** {latest_job.status} — {latest_job.message or 'Working in the background'}")
            if runs.empty and str(row.current_state) == "Frozen":
                if module and module.execution_mode == "prospective":
                    st.caption("This rule needs new synchronized WebSocket observations; no historical order-book claim will be fabricated.")
                    if st.button("Begin prospective collection", key=f"collect-{row.id}", type="primary"):
                        ok, message = module.start_prospective(int(row.id))
                        (st.success if ok else st.warning)(message)
                        st.rerun()
                elif module and module.execution_mode == "historical" and st.button("Run historical research", key=f"run-{row.id}"):
                    ok, message = start_historical_job(int(row.id))
                    (st.success if ok else st.warning)(message)
                    st.rerun()
                elif module:
                    st.info("This preserved study uses its dedicated research page rather than the reusable workshop runner.")
                else:
                    st.error("The saved engine no longer has a registered study module.")
            elif not runs.empty:
                result = json.loads(runs.iloc[0].result_json)
                report = result.get("plain_language_report")
                if report:
                    st.markdown(f"### {report.get('How dependable is it?')}")
                    for label in ("What was tested", "What happened", "Performance after costs",
                                  "Difference from ordinary behavior", "Uncertainty", "Stability over time",
                                  "Did it beat ordinary behavior?", "Did costs remove it?", "Decision", "Why",
                                  "What would change the decision"):
                        st.markdown(f"**{label}:** {report.get(label, 'Not available')}")
                else:
                    blockers = result.get("data_blockers") or []
                    st.error("The study could not run: " + (" ".join(blockers) or "No valid result was produced."))
                with st.expander("Technical research record"):
                    st.json(result)
                if module and module.execution_mode == "historical" and result.get("discovery_artifact"):
                    st.markdown("#### Controlled pattern search")
                    st.caption("This searches only the early discovery period. Later validation results remain hidden and any lead must become a new frozen test.")
                    try:
                        search_features = available_search_features(int(row.id))
                        with st.form(f"discovery-{row.id}"):
                            chosen = st.multiselect(
                                "Measurements to compare", list(search_features), max_selections=2,
                                format_func=lambda value: search_features.get(value, value),
                            )
                            purpose = st.text_input(
                                "Question being tested",
                                value="Find whether these measurements separate stronger and weaker outcomes inside this event.",
                            )
                            search_submitted = st.form_submit_button("Run controlled discovery")
                        if search_submitted:
                            search_id, search_result = run_controlled_search(int(row.id), purpose, chosen)
                            st.success(f"Discovery search #{search_id} completed. {search_result['plain_language_result']}")
                            st.rerun()
                        searches = feature_searches_frame(int(row.id))
                        for search in searches.itertuples():
                            search_result = json.loads(search.result_json or "{}")
                            st.write(f"**Search #{int(search.id)} · {search.status}:** {search_result.get('plain_language_result', search.purpose)}")
                    except Exception as exc:
                        st.info(f"Controlled discovery is not available: {exc}")
                elif module and module.execution_mode == "historical":
                    st.caption("This older result predates isolated discovery artifacts. It will not be reopened because doing so could mix later data into its original test; a new frozen version is required for controlled discovery.")
            if str(row.current_state) == "Prospective collection":
                summary = collection_summary(int(row.id))
                baseline, trigger, control = summary["baseline"], summary["trigger"], summary["control"]
                st.markdown("#### Prospective order-flow evidence")
                st.caption("This is an observational comparison, not a trade recommendation. Collection continues with the dashboard closed while the collector service is running.")
                a, b, c, d = st.columns(4)
                a.metric("Initial pressure events", baseline["events"])
                b.metric("Confirmed transitions", trigger["events"])
                c.metric("Ordinary windows", control["events"])
                difference = None
                baseline_difference = None
                if trigger["median_return_bps"] is not None and control["median_return_bps"] is not None:
                    difference = trigger["median_return_bps"] - control["median_return_bps"]
                if trigger["median_return_bps"] is not None and baseline["median_return_bps"] is not None:
                    baseline_difference = trigger["median_return_bps"] - baseline["median_return_bps"]
                d.metric("Confirmed vs initial pressure", "Waiting for evidence" if baseline_difference is None else f"{baseline_difference:+.1f} bps")
                st.metric("Confirmed vs ordinary market", "Waiting for evidence" if difference is None else f"{difference:+.1f} bps")
                st.caption(f"Evidence days: {trigger['market_days']} of {definition.get('minimum_market_days', 0)} required. The app will not call this promising before the frozen evidence floor is reached.")
                evidence = collection_frame(int(row.id))
                if not evidence.empty:
                    display = evidence.rename(columns={
                        "opened_at": "Observed at", "market": "Market", "event_kind": "Window",
                        "direction": "Measured direction", "best_move_bps": "Best move (bps)",
                        "worst_move_bps": "Worst move (bps)", "final_return_bps": "Final move (bps)",
                        "completed": "Complete",
                    })
                    st.dataframe(display[["Observed at", "Market", "Window", "Measured direction",
                                          "Best move (bps)", "Worst move (bps)", "Final move (bps)", "Complete"]],
                                 hide_index=True, width="stretch")
            if str(row.current_state) == "Live validation":
                st.markdown("#### Live paper validation")
                st.caption("The collector watches this frozen rule automatically. Entries are paper records only; no order is sent.")
                alert_allowed, alert_reason = trade_definition_status(int(row.id))
                if alert_allowed:
                    with st.form(f"study-alert-{row.id}"):
                        alert_on = st.checkbox(
                            "Send Telegram messages for new automatic paper signals",
                            value=notification_enabled(int(row.id)),
                        )
                        save_alert = st.form_submit_button("Save paper-signal alert setting")
                    if save_alert:
                        try:
                            set_notification_enabled(int(row.id), alert_on)
                            st.success("Paper-signal alert setting saved.")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"The alert setting was not saved: {exc}")
                else:
                    st.info(f"Trade alerts are unavailable: {alert_reason}")
                with st.form(f"manual-live-{row.id}"):
                    a, b, c = st.columns(3)
                    market = a.text_input("Market", value=(definition.get("markets") or [""])[0])
                    direction = b.selectbox("Direction", ["long", "short"])
                    signal_at = c.text_input("Signal time (UTC ISO)")
                    d, e, f = st.columns(3)
                    entry = d.number_input("Paper entry", min_value=0.0, format="%.8f")
                    stop = e.number_input("Paper stop", min_value=0.0, format="%.8f")
                    target = f.number_input("Paper target", min_value=0.0, format="%.8f")
                    expires = st.text_input("Expires at (UTC ISO)")
                    add_entry = st.form_submit_button("Record manual paper entry")
                if add_entry:
                    try:
                        record_live_signal(int(row.id), f"manual-{uuid4().hex}", "manual", {
                            "market": market, "timeframe": definition.get("timeframe"), "direction": direction,
                            "signal_at": signal_at, "entry": entry, "stop": stop, "target": target,
                            "expires_at": expires,
                        })
                        st.success("Manual paper entry recorded separately from automatic study signals.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"The paper entry was not recorded: {exc}")
                live = live_validation_frame(int(row.id))
                if not live.empty:
                    st.dataframe(live[["created_at", "signal_key", "event_type", "source"]],
                                 hide_index=True, width="stretch")
                    signals = live[live.event_type.eq("Signal recorded")]
                    finished = set(live[live.event_type.eq("Outcome recorded")].signal_key)
                    open_signals = signals[~signals.signal_key.isin(finished)]
                    if not open_signals.empty:
                        with st.form(f"paper-outcome-{row.id}"):
                            signal_key = st.selectbox("Open paper entry", open_signals.signal_key.tolist())
                            outcome = st.selectbox("Outcome", ["Target", "Stop", "Expired", "Not filled"])
                            net_return = st.number_input("Net return (decimal, for example 0.02 = 2%)", format="%.6f")
                            close_entry = st.form_submit_button("Record permanent outcome")
                        if close_entry:
                            source = str(open_signals[open_signals.signal_key.eq(signal_key)].iloc[0].source)
                            append_live_outcome(int(row.id), signal_key, source,
                                                {"result": outcome, "net_return": net_return})
                            st.success("Paper outcome appended to the permanent study record.")
                            st.rerun()
