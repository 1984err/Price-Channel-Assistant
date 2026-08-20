from __future__ import annotations

import re

import plotly.graph_objects as go
import plotly.io as pio
import streamlit.components.v1 as components


def _safe_id(value: str) -> str:
    return "price-chart-" + re.sub(r"[^a-zA-Z0-9_-]", "-", value)


def price_chart_html(fig: go.Figure, chart_id: str) -> str:
    """Build an offline Plotly chart with a true free-moving price cursor."""
    div_id = _safe_id(chart_id)
    base = pio.to_html(
        fig, full_html=True, include_plotlyjs=True, div_id=div_id,
        config={"displaylogo": False, "scrollZoom": True, "responsive": True},
    )
    cursor_script = f"""
<style>
  html, body {{ margin: 0; background: #000; overflow: hidden; }}
  #{div_id}-h, #{div_id}-v {{
    position: absolute; display: none; pointer-events: none; z-index: 1000;
    border-color: #aebbd7; border-style: dotted; opacity: .85;
  }}
  #{div_id}-h {{ height: 0; border-width: 1px 0 0 0; }}
  #{div_id}-v {{ width: 0; border-width: 0 0 0 1px; }}
  #{div_id}-price, #{div_id}-time {{
    position: absolute; display: none; pointer-events: none; z-index: 1001;
    color: #fff; background: #17223d; border: 1px solid #39baff;
    border-radius: 4px; padding: 2px 6px; font: 12px Arial, sans-serif;
    white-space: nowrap;
  }}
</style>
<div id="{div_id}-h"></div><div id="{div_id}-v"></div>
<div id="{div_id}-price"></div><div id="{div_id}-time"></div>
<script>
(function installPriceCursor(attempt) {{
  const plot = document.getElementById("{div_id}");
  if (!plot || !plot._fullLayout) {{
    if (attempt < 40) setTimeout(() => installPriceCursor(attempt + 1), 50);
    return;
  }}
  const horizontal = document.getElementById("{div_id}-h");
  const vertical = document.getElementById("{div_id}-v");
  const price = document.getElementById("{div_id}-price");
  const time = document.getElementById("{div_id}-time");
  const items = [horizontal, vertical, price, time];
  function hide() {{ items.forEach(item => item.style.display = "none"); }}
  plot.addEventListener("mouseleave", hide);
  plot.addEventListener("mousemove", event => {{
    const layout = plot._fullLayout;
    const size = layout._size;
    const rect = plot.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    if (x < size.l || x > size.l + size.w || y < size.t || y > size.t + size.h) {{ hide(); return; }}
    const yValue = layout.yaxis.p2d(y);
    const xValue = layout.xaxis.p2d(x);
    const decimals = Math.max(2, Math.min(8, Math.ceil(-Math.log10(Math.max(Math.abs(yValue), 1e-12))) + 4));
    horizontal.style.display = "block"; horizontal.style.left = `${{size.l}}px`; horizontal.style.top = `${{y}}px`; horizontal.style.width = `${{size.w}}px`;
    vertical.style.display = "block"; vertical.style.left = `${{x}}px`; vertical.style.top = `${{size.t}}px`; vertical.style.height = `${{size.h}}px`;
    price.textContent = Number(yValue).toLocaleString(undefined, {{maximumFractionDigits: decimals}});
    price.style.display = "block"; price.style.right = "2px"; price.style.top = `${{Math.max(size.t, Math.min(y - 12, size.t + size.h - 24))}}px`;
    const date = new Date(xValue);
    time.textContent = Number.isNaN(date.getTime()) ? String(xValue) : date.toISOString().replace("T", " ").slice(0, 16) + " UTC";
    time.style.display = "block"; time.style.left = `${{Math.max(size.l, Math.min(x - 68, size.l + size.w - 136))}}px`; time.style.top = `${{size.t + size.h + 2}}px`;
  }});
}})(0);
</script>
"""
    return base.replace("</body>", cursor_script + "</body>")


def render_price_chart(fig: go.Figure, chart_id: str, height: int = 540) -> None:
    components.html(price_chart_html(fig, chart_id), height=height, scrolling=False)
