from __future__ import annotations

import pandas as pd
import streamlit as st

from journal import passive_event_dataset
from trade_simulator import chronological_validation, discover_patterns, historical_events, performance, simulate_history
from telegram_alerts import (add_rule, alert_rules, credentials, delete_rule, discover_chat_id,
                             save_credentials, update_rule)
from saved_studies import save_study

st.set_page_config(page_title="Strategy Lab", page_icon="PCA", layout="wide")

@st.dialog("Create Telegram alert")
def telegram_alert_dialog(rule: dict) -> None:
    saved_token, saved_chat = credentials()
    st.caption("Open your bot in Telegram, press Start, and send it one message. Then paste the HTTP API token from BotFather.")
    name = st.text_input("Alert name", value=f"{rule['timeframe']} {rule['boundary']} boundary setup")
    token = st.text_input("Bot token", type="password", placeholder="Already saved — leave blank to reuse" if saved_token else "Paste BotFather token")
    if "telegram_chat_input" not in st.session_state:
        st.session_state["telegram_chat_input"] = saved_chat
    if st.button("Connect bot and find chat"):
        final_token = token.strip() or saved_token
        if not final_token:
            st.error("Paste the BotFather HTTP API token first.")
        else:
            try:
                st.session_state["telegram_chat_input"] = discover_chat_id(final_token)
                st.success("Bot connected and chat found.")
            except Exception as exc:
                st.error(str(exc))
    chat_id = st.text_input("Detected chat ID", key="telegram_chat_input", disabled=True)
    minimum_projection = st.slider("Minimum current projection", 0, 95, 0, 5) / 100
    if st.button("Save alert", type="primary"):
        final_token = token.strip() or saved_token
        if not final_token or not chat_id.strip() or not name.strip():
            st.error("Alert name, bot token and chat ID are required.")
            return
        save_credentials(final_token, chat_id)
        add_rule(name, {**rule, "minimum_projection": minimum_projection or None})
        st.success("Telegram alert created.")
        st.rerun()

st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebarNav"]{display:none}
[data-testid="stMetric"]{background:#0b1020;border:1px solid #24345e;border-radius:12px;padding:12px}
.pattern-card{background:#090d18;border:1px solid #24345e;border-radius:14px;padding:16px;margin:10px 0}
</style>""", unsafe_allow_html=True)
with st.sidebar:
    st.page_link("app.py", label="Strategy Report", icon="🏠")
    st.page_link("pages/Boundary_Opportunities.py", label="Trade Watchlist", icon="🎯")
    st.page_link("pages/Trade_Simulator.py", label="Strategy Lab", icon="🧪")
    st.divider()

st.title("Strategy Lab")
st.caption("Describe one trade setup, run it against history, and see whether it made or lost money.")

@st.cache_data(ttl=300, show_spinner="Loading the strategy history once...")
def load_strategy_history() -> pd.DataFrame:
    return historical_events(passive_event_dataset())

events = load_strategy_history()
if events.empty:
    st.warning("No completed events contain enough path evidence for historical simulation yet.")
    st.stop()

timeframe_options = sorted(events.timeframe.unique())
defaults = {
    "sim_timeframe": timeframe_options[0], "sim_boundary": "Upper",
    "sim_target_mode": "Fixed ATR target", "sim_rr": 1.5,
    "sim_stop_atr": .5, "sim_asset_classes": [], "sim_assets": [],
    "sim_directions": [], "sim_liquidity": [], "sim_cvd": "Any", "sim_oi": "Any",
}
for key, value in defaults.items():
    st.session_state.setdefault(key, value)
pending = st.session_state.pop("apply_historical_pattern", None)
if pending:
    for key, value in pending.items():
        st.session_state[key] = value
    st.success("Pattern filters applied. The simulator below now shows that setup.")

with st.sidebar:
    st.header("Build a trade setup")
    st.caption("Change everything you want, then run the study once.")
    with st.form("strategy_filters"):
        timeframe = st.selectbox("Timeframe", timeframe_options, key="sim_timeframe")
        boundary = st.selectbox("Trade from", ["Upper", "Lower"], key="sim_boundary")
        target_mode = st.selectbox("Take profit at", ["Fixed ATR target", "Opposite channel boundary"], key="sim_target_mode")
        rr_ratio = st.selectbox("Reward compared with risk", [1.0, 1.5, 2.0, 2.5, 3.0], key="sim_rr")
        stop_atr = st.number_input("Stop distance", .1, 2.0, step=.1, key="sim_stop_atr")
        trade_value = st.number_input("Trade value ($)", 1.0, value=1000.0, step=100.0)
        st.markdown("**Optional filters**")
        asset_classes = st.multiselect("Asset group", sorted(events.asset_class.dropna().astype(str).unique()), key="sim_asset_classes")
        assets = st.multiselect("Market", sorted(events.ticker.dropna().astype(str).unique()), key="sim_assets")
        directions = st.multiselect("Channel direction", sorted(events.directions.dropna().astype(str).unique()), key="sim_directions")
        liquidity = st.multiselect("Liquidity", sorted(events.liquidity_group.dropna().astype(str).unique()), key="sim_liquidity")
        cvd = st.selectbox("Buying or selling pressure", ["Any", "Positive", "Negative"], key="sim_cvd")
        oi = st.selectbox("Open-interest change", ["Any", "Positive", "Negative"], key="sim_oi")
        st.form_submit_button("Run this study", type="primary", width="stretch")

base = events[events.timeframe.eq(timeframe) & events.zone_side.eq(boundary)]

filtered = base.copy()
for column, values in (("asset_class", asset_classes), ("ticker", assets),
                       ("directions", directions), ("liquidity_group", liquidity)):
    if values:
        filtered = filtered[filtered[column].astype(str).isin(values)]
for column, choice in (("contact_cvd_share_median", cvd), ("contact_open_interest_change_pct_median", oi)):
    if choice != "Any" and column in filtered:
        values = pd.to_numeric(filtered[column], errors="coerce")
        filtered = filtered[values.gt(0) if choice == "Positive" else values.lt(0)]

simulated = simulate_history(filtered, stop_atr=stop_atr, rr_ratio=rr_ratio,
                             trade_value=trade_value, target_mode=target_mode)
if target_mode == "Opposite channel boundary":
    st.warning("Opposite-boundary results currently use partial event paths. Older collection often stopped after the initial reaction, before price had time to cross the full channel. Treat these results as incomplete—not as a win-rate estimate. New alerts can target the opposite line, but historical pattern ranking remains disabled until extended paths are collected.")
stats = performance(simulated)
training, later = chronological_validation(simulated)
st.subheader("Your historical setup")
metrics = st.columns(6)
metrics[0].metric("Decided trades", stats["trades"])
metrics[1].metric("Win rate", "—" if stats["win_rate"] is None else f"{stats['win_rate']:.1%}")
metrics[2].metric("Expectancy", "—" if stats["expectancy_r"] is None else f"{stats['expectancy_r']:+.2f}R")
metrics[3].metric("Simulated P&L", f"${stats['pnl']:,.2f}")
metrics[4].metric("Max drawdown", f"${stats['max_drawdown']:,.2f}")
metrics[5].metric("Ambiguous", stats["ambiguous"])

st.subheader("Automatic trade finder")
st.caption("Uses the filters you selected, searches the first 70% of matching trades, then checks the best ideas against the later 30%.")
search_key = repr((timeframe, boundary, target_mode, rr_ratio, stop_atr, asset_classes,
                   assets, directions, liquidity, cvd, oi))
if st.button("Find the best setup from these filters", type="primary", width="stretch",
             disabled=target_mode == "Opposite channel boundary"):
    with st.spinner("Testing possible setups without looking at the later results..."):
        st.session_state["historical_patterns"] = discover_patterns(
            filtered, stop_atr=stop_atr, rr_ratio=rr_ratio, trade_value=trade_value,
            target_mode=target_mode)
        st.session_state["historical_pattern_key"] = search_key
if target_mode == "Opposite channel boundary":
    st.info("Automatic search currently requires a fixed profit target because older opposite-boundary paths are incomplete.")
if target_mode == "Opposite channel boundary":
    typical_target = pd.to_numeric(simulated.get("target_atr"), errors="coerce").median()
    target_text = ("Target: opposite moving boundary" if pd.isna(typical_target)
                   else f"Target: opposite moving boundary · typical distance {typical_target:.2f} ATR")
else:
    target_text = f"Target: {stop_atr * rr_ratio:.2f} ATR into the channel"
st.caption(f"{target_text} · Stop: {stop_atr:.2f} ATR outside · {stats['unresolved']} unresolved events excluded.")
alert_rule = {
    "timeframe": timeframe, "boundary": boundary, "asset_classes": asset_classes,
    "assets": assets, "channel_directions": directions, "liquidity": liquidity,
    "cvd": cvd, "oi": oi, "rr_ratio": rr_ratio, "stop_atr": stop_atr,
    "target_mode": target_mode,
    "historical_trades": stats["trades"], "historical_expectancy_r": stats["expectancy_r"],
    "trade_value": trade_value,
}
action_left, action_right = st.columns(2)
study_name = action_left.text_input("Setup name", value=f"{timeframe} {boundary.lower()} boundary")
if action_left.button("Save setup to Strategy Report", type="primary", width="stretch"):
    saved_result = {"trades": stats["trades"], "win_rate": stats["win_rate"], "expectancy_r": stats["expectancy_r"],
                    "pnl": stats["pnl"], "max_drawdown": stats["max_drawdown"],
                    "later_trades": later["trades"], "later_win_rate": later["win_rate"],
                    "later_expectancy_r": later["expectancy_r"]}
    save_study(study_name, alert_rule, saved_result)
    st.success("Setup frozen. Its filters will stay unchanged while new trades update its report.")
if action_right.button("Create Telegram alert", width="stretch"):
    telegram_alert_dialog(alert_rule)

st.subheader("Did it persist in later data?")
split = pd.DataFrame([
    {"Period": "First 70%", "Trades": training["trades"], "Win rate": training["win_rate"], "Expectancy (R)": training["expectancy_r"]},
    {"Period": "Later 30%", "Trades": later["trades"], "Win rate": later["win_rate"], "Expectancy (R)": later["expectancy_r"]},
])
st.dataframe(split, hide_index=True, width="stretch")
if stats["trades"]:
    st.subheader("Results by asset")
    decided = simulated[simulated.sim_result.isin(["Win", "Loss"])]
    by_asset = decided.groupby("ticker").agg(
        Trades=("sim_result", "size"), Wins=("sim_result", lambda values: int((values == "Win").sum())),
        Expectancy_R=("r_multiple", "mean"), PnL=("pnl", "sum")).reset_index()
    by_asset["Win_rate"] = by_asset.Wins / by_asset.Trades
    st.dataframe(by_asset.sort_values(["Expectancy_R", "Trades"], ascending=False), hide_index=True, width="stretch")

st.divider()
st.subheader("Best setups found")
patterns = st.session_state.get("historical_patterns", []) if st.session_state.get("historical_pattern_key") == search_key else []
if patterns:
    for pattern in patterns:
        train, valid = pattern["training"], pattern["validation"]
        later_text = ("Not enough later trades" if valid["expectancy_r"] is None else
                      f"{valid['trades']} trades · {valid['win_rate']:.0%} wins · {valid['expectancy_r']:+.2f}R")
        st.markdown(f"<div class='pattern-card'><b>{timeframe} {boundary} · {target_mode}</b><br>"
                    f"Filters: {pattern['pattern']} · Stop: {stop_atr:.2f} ATR"
                    f"{' · R:R ' + format(rr_ratio, 'g') + ':1' if target_mode == 'Fixed ATR target' else ''}<br>"
                    f"First 70%: {train['trades']} trades · {train['win_rate']:.0%} wins · {train['expectancy_r']:+.2f}R<br>"
                    f"Later 30%: {later_text}<br>"
                    f"{'Repeated profitably later' if pattern['confirmed'] else 'Not confirmed in later data'} · {pattern['markets']} training markets</div>",
                    unsafe_allow_html=True)
        if st.button("Use this setup", key=f"apply_pattern_{search_key}_{pattern['pattern']}"):
            applied = {
                "sim_timeframe": timeframe, "sim_boundary": boundary,
                "sim_target_mode": target_mode, "sim_rr": rr_ratio,
                "sim_stop_atr": stop_atr, "sim_asset_classes": [], "sim_assets": [],
                "sim_directions": [], "sim_liquidity": [], "sim_cvd": "Any", "sim_oi": "Any",
            }
            for rule in pattern.get("filters", []):
                column, value = rule.get("column"), rule.get("value")
                if column == "asset_class": applied["sim_asset_classes"] = [str(value)]
                elif column == "directions": applied["sim_directions"] = [str(value)]
                elif column == "liquidity_group": applied["sim_liquidity"] = [str(value)]
                elif column == "contact_cvd_share_median": applied["sim_cvd"] = "Positive" if rule.get("side") == "high" else "Negative"
                elif column == "contact_open_interest_change_pct_median": applied["sim_oi"] = "Positive" if rule.get("side") == "high" else "Negative"
            st.session_state["apply_historical_pattern"] = applied
            st.rerun()
else:
    st.caption("No automatic search has been run for the current filters yet." if target_mode == "Fixed ATR target"
               else "Automatic search is paused for opposite-boundary targets because the older event paths are incomplete.")

st.caption("Ambiguous means both levels were reached but compacted data cannot prove which came first. Those events are excluded rather than guessed. Price-backfill contacts without excursion histories are also excluded.")

st.divider()
st.subheader("Saved Telegram alerts")
rules = alert_rules()
if rules.empty:
    st.caption("No Telegram alerts have been created.")
else:
    for saved in rules.itertuples():
        with st.expander(saved.name):
            renamed = st.text_input("Name", value=saved.name, key=f"alert_name_{saved.id}")
            enabled = st.checkbox("Enabled", value=bool(saved.enabled), key=f"alert_enabled_{saved.id}")
            left, right = st.columns(2)
            if left.button("Save changes", key=f"save_alert_{saved.id}"):
                update_rule(saved.id, name=renamed, enabled=enabled); st.rerun()
            if right.button("Delete alert", key=f"delete_alert_{saved.id}"):
                delete_rule(saved.id); st.rerun()
