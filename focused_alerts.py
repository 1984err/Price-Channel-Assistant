from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import journal

from focused_channels import (boundary_alert_candidates, confirmation_candidates,
                              mark_focused_delivery)
from telegram_alerts import credentials, send_message


DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "boundary_alerts": True,
    "confirmation_alerts": True,
    "require_orderflow": False,
    "minimum_orderflow_seconds": 120,
    "assets": [],
}


def alert_settings() -> dict[str, Any]:
    journal.init_db()
    with journal._connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS focused_alert_settings (
            id INTEGER PRIMARY KEY CHECK(id=1), updated_at TEXT NOT NULL, settings_json TEXT NOT NULL)""")
        row = conn.execute("SELECT settings_json FROM focused_alert_settings WHERE id=1").fetchone()
    if not row:
        return dict(DEFAULT_SETTINGS)
    try:
        return {**DEFAULT_SETTINGS, **json.loads(row["settings_json"])}
    except (json.JSONDecodeError, TypeError):
        return dict(DEFAULT_SETTINGS)


def save_alert_settings(settings: dict[str, Any]) -> None:
    clean = {**DEFAULT_SETTINGS, **settings}
    clean["assets"] = sorted({str(item).strip().upper() for item in clean.get("assets", []) if str(item).strip()})
    journal.init_db()
    with journal._connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS focused_alert_settings (
            id INTEGER PRIMARY KEY CHECK(id=1), updated_at TEXT NOT NULL, settings_json TEXT NOT NULL)""")
        conn.execute(
            """INSERT INTO focused_alert_settings(id,updated_at,settings_json) VALUES (1,?,?)
               ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at,settings_json=excluded.settings_json""",
            (datetime.now(timezone.utc).isoformat(), json.dumps(clean)),
        )


def _allowed_asset(ticker: str, settings: dict[str, Any]) -> bool:
    assets = settings.get("assets") or []
    return not assets or ticker.upper() in assets


def _orderflow_ready(context: dict[str, Any], settings: dict[str, Any]) -> bool:
    return bool(context.get("orderflow_stream_connected")) and float(
        context.get("orderflow_stream_history_seconds") or 0
    ) >= float(settings.get("minimum_orderflow_seconds") or 120)


def _orderflow_summary(context: dict[str, Any]) -> str:
    if not context.get("orderflow_stream_connected"):
        return "Order flow: unavailable"
    sell_share = context.get("of_30s_sell_share")
    change = context.get("of_30s_trade_price_change_bps")
    bid_change = context.get("of_30s_bid_depth_25bps_change_pct")
    if sell_share is None or change is None or bid_change is None:
        return "Order flow: connected and warming up"
    sell_pct = float(sell_share) * 100
    if sell_pct >= 60 and float(change) > -2 and float(bid_change) >= 0:
        state = "possible selling absorption"
    elif sell_pct >= 60 and float(change) <= -2 and float(bid_change) < 0:
        state = "selling moving price through bids"
    else:
        state = "mixed response"
    return (f"Order flow: {state}\n30s selling {sell_pct:.0f}% · price {float(change):+.2f} bps · "
            f"bid depth {float(bid_change):+.1f}%")


def _price(value: float) -> str:
    if abs(value) >= 1000:
        return f"{value:,.2f}"
    if abs(value) >= 1:
        return f"{value:,.4f}"
    return f"{value:.8f}"


def send_confirmed_lower_channels() -> int:
    """Send boundary observations without treating geometry as trade approval."""
    from study_registry import builtin_collection_enabled
    if not builtin_collection_enabled("channel-incremental-value"):
        return 0
    token, chat_id = credentials()
    settings = alert_settings()
    if not token or not chat_id or not settings.get("enabled"):
        return 0
    sent = 0
    boundary_rows = boundary_alert_candidates() if settings.get("boundary_alerts") else []
    for row in boundary_rows.itertuples() if hasattr(boundary_rows, "itertuples") else []:
        if not _allowed_asset(str(row.ticker), settings):
            continue
        proximity = ("at or through the boundary zone" if float(row.distance_atr) <= .20
                     else f"{float(row.distance_atr):.2f} ATR from the boundary")
        try:
            context = json.loads(row.metadata_json or "{}")
        except (json.JSONDecodeError, TypeError):
            context = {}
        if settings.get("require_orderflow") and not _orderflow_ready(context, settings):
            continue
        flow_summary = _orderflow_summary(context)
        send_message(
            "Market Research Hub — channel-study proximity\n"
            f"{row.ticker} · 15-minute channel\n"
            f"{flow_summary}\n"
            f"Status: {proximity}\n"
            f"Line clarity {row.quality:.0f}/100 · {int(row.touches)} prior contacts\n"
            f"Boundary {_price(float(row.boundary_price))} · ATR {_price(float(row.reference_atr))}\n"
            "Research observation only. These order-flow labels are being tested, not used as proven trade signals.",
            token, chat_id,
        )
        mark_focused_delivery(int(row.id), "boundary")
        sent += 1
    confirmation_rows = confirmation_candidates() if settings.get("confirmation_alerts") else []
    for row in confirmation_rows.itertuples() if hasattr(confirmation_rows, "itertuples") else []:
        if not _allowed_asset(str(row.ticker), settings):
            continue
        send_message(
            "Market Research Hub — channel-study recovery\n"
            f"{row.ticker} · 15-minute channel\n"
            f"Price returned inside after touching the projected lower boundary.\n"
            f"Line clarity {row.quality:.0f}/100 · {int(row.touches)} prior contacts\n"
            f"Boundary {_price(float(row.boundary_price))} · ATR {_price(float(row.reference_atr))}\n"
            "Observed reaction only. The system is studying which market conditions explain it.",
            token, chat_id,
        )
        mark_focused_delivery(int(row.id), "confirmation")
        sent += 1
    return sent
