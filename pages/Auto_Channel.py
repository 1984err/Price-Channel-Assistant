from __future__ import annotations

import pandas as pd
import streamlit as st

from channel_viewer import channel_figure, select_channel
from interactive_chart import render_price_chart
from market_data import fetch_hyperliquid_candles, list_hyperliquid_markets


st.set_page_config(page_title="Auto Channel", page_icon="PCA", layout="wide")
st.markdown("""<style>
.stApp,[data-testid="stAppViewContainer"],[data-testid="stHeader"],[data-testid="stSidebar"]{background:#000}
[data-testid="stSidebar"]{border-right:1px solid #23263a}[data-testid="stSidebarNav"]{display:none}
.panel{background:#080a10;border:1px solid #252a3d;border-radius:16px;padding:18px;margin:12px 0}
.headline{font-size:1.2rem;font-weight:750;margin-bottom:5px}
</style>""", unsafe_allow_html=True)

with st.sidebar:
    st.image("assets/price-channel-assistant-logo.png", width="stretch")
    st.page_link("app.py", label="Primary study", icon="📍")
    st.page_link("pages/Secondary_Research.py", label="Secondary research", icon="🧬")
    st.page_link("pages/Research_Inbox.py", label="AI Research Inbox", icon="🧠")
    st.page_link("pages/Auto_Channel.py", label="Auto Channel", icon="📈")
    st.divider()
    st.caption("Charting utility only. No probability, recommendation, or alert is produced.")

st.title("Auto Channel")
st.caption("Automatic channel drawing for manual chart review.")


@st.cache_data(ttl=300, show_spinner=False)
def market_catalog() -> list[dict]:
    return list_hyperliquid_markets()


catalog = market_catalog()
symbols = [item["symbol"] for item in catalog]
labels = {item["symbol"]: f"{item['symbol']} · {str(item.get('asset_class') or 'market').title()}" for item in catalog}
default = symbols.index("BTC") if "BTC" in symbols else 0

with st.form("auto_channel_form"):
    first, second, third, fourth = st.columns([2, 1, 1, 1])
    symbol = first.selectbox("Market", symbols, index=default, format_func=lambda value: labels.get(value, value))
    timeframe = second.selectbox("Timeframe", ["15m", "1h", "4h", "8h", "1d"], index=0)
    history_label = third.selectbox("Chart history", ["160 candles", "240 candles", "400 candles"], index=1)
    slope = fourth.selectbox("Channel slope", ["Automatic", "Rising", "Falling", "Flat"])
    draw = st.form_submit_button("Draw channel", type="primary", width="stretch")

if draw:
    lookback = int(history_label.split()[0])
    try:
        with st.spinner("Drawing channel..."):
            candles = fetch_hyperliquid_candles(symbol, timeframe, limit=max(lookback + 20, 500))
            proposal = select_channel(candles, lookback, slope)
            st.session_state["auto_channel_result"] = {
                "symbol": symbol, "timeframe": timeframe, "lookback": lookback,
                "proposal": proposal, "candles": candles,
            }
    except Exception as exc:
        st.error(f"A stable channel could not be drawn: {exc}")

result = st.session_state.get("auto_channel_result")
if result:
    st.markdown(
        f"<div class='panel'><div class='headline'>{result['symbol']} · {result['timeframe']}</div>"
        f"<div>{result['proposal']['channel_direction']} channel · {result['lookback']} candle window</div></div>",
        unsafe_allow_html=True,
    )
    figure = channel_figure(result["candles"], result["proposal"], result["timeframe"], result["lookback"])
    render_price_chart(figure, f"auto-{result['symbol']}-{result['timeframe']}", height=670)
    st.caption("Drag to pan, scroll to zoom, and hover for time and price. The projected lines extend 20 candles beyond the latest completed candle.")
else:
    st.info("Select a market and timeframe, then press Draw channel.")
