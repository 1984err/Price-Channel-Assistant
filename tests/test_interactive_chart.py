import plotly.graph_objects as go

from interactive_chart import price_chart_html


def test_price_chart_contains_free_cursor_conversion():
    html = price_chart_html(go.Figure(go.Scatter(x=[1, 2], y=[3, 4])), "BTC-15m")
    assert "mousemove" in html
    assert "layout.yaxis.p2d(y)" in html
    assert "price-chart-BTC-15m-price" in html
