from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

import pandas as pd

import journal
from quant_workflow import (latest_state, live_validation_frame, load_specification)
from study_modules import get_study_module
from telegram_alerts import credentials, send_message


def init_notification_db() -> None:
    journal.init_db()
    with journal._connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS study_notification_settings (
                specification_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS study_notification_deliveries (
                specification_id INTEGER NOT NULL,
                signal_key TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY(specification_id,signal_key)
            );
            """
        )


def trade_definition_status(specification_id: int) -> tuple[bool, str]:
    spec = load_specification(specification_id)
    module = get_study_module(spec.engine)
    if module is None or module.execution_mode != "historical":
        return False, "This study does not produce completed-candle paper entries."
    required = ("horizon_bars", "target_atr", "stop_atr")
    try:
        if any(float(spec.outcome.get(field) or 0) <= 0 for field in required):
            return False, "The frozen study does not define a positive horizon, target and stop."
        if any(float(spec.costs.get(field, -1)) < 0 for field in ("fee_bps", "slippage_bps")):
            return False, "The frozen study does not define fees and slippage."
    except (TypeError, ValueError):
        return False, "The frozen trade definition contains an invalid number."
    if latest_state(specification_id) != "Live validation":
        return False, "The study has not qualified for live paper validation."
    return True, "A complete frozen paper-trade definition is active."


def notification_enabled(specification_id: int) -> bool:
    init_notification_db()
    with journal._connect() as conn:
        row = conn.execute(
            "SELECT enabled FROM study_notification_settings WHERE specification_id=?",
            (int(specification_id),),
        ).fetchone()
    return bool(row and row[0])


def set_notification_enabled(specification_id: int, enabled: bool) -> None:
    allowed, reason = trade_definition_status(specification_id)
    if enabled and not allowed:
        raise ValueError(reason)
    if enabled and not all(credentials()):
        raise ValueError("Connect Telegram in Settings before enabling paper-signal alerts.")
    init_notification_db()
    with journal._connect() as conn:
        conn.execute(
            """INSERT INTO study_notification_settings(specification_id,enabled,updated_at)
               VALUES (?,?,?) ON CONFLICT(specification_id) DO UPDATE SET
               enabled=excluded.enabled,updated_at=excluded.updated_at""",
            (int(specification_id), int(enabled), datetime.now(timezone.utc).isoformat()),
        )


def _price(value: Any) -> str:
    number = float(value)
    if abs(number) >= 1000:
        return f"{number:,.2f}"
    if abs(number) >= 1:
        return f"{number:,.4f}"
    return f"{number:.8f}"


def deliver_pending_study_alerts(specification_id: int | None = None) -> int:
    token, chat_id = credentials()
    if not token or not chat_id:
        return 0
    init_notification_db()
    with journal._connect() as conn:
        if specification_id is None:
            settings = conn.execute(
                "SELECT specification_id FROM study_notification_settings WHERE enabled=1"
            ).fetchall()
        else:
            settings = conn.execute(
                "SELECT specification_id FROM study_notification_settings WHERE enabled=1 AND specification_id=?",
                (int(specification_id),),
            ).fetchall()
    sent = 0
    for setting in settings:
        spec_id = int(setting[0])
        allowed, _ = trade_definition_status(spec_id)
        if not allowed:
            continue
        spec = load_specification(spec_id)
        records = live_validation_frame(spec_id)
        if records.empty:
            continue
        automatic = records[(records.event_type == "Signal recorded") & (records.source == "automatic")]
        for row in automatic.sort_values("id").itertuples():
            with journal._connect() as conn:
                exists = conn.execute(
                    "SELECT 1 FROM study_notification_deliveries WHERE specification_id=? AND signal_key=?",
                    (spec_id, row.signal_key),
                ).fetchone()
            if exists:
                continue
            payload = json.loads(row.payload_json)
            send_message(
                "Market Research Hub — live paper signal\n"
                f"{spec.name} · frozen version #{spec_id}\n"
                f"{payload['market']} · {payload['timeframe']} · {str(payload['direction']).upper()}\n"
                f"Paper entry {_price(payload['entry'])}\n"
                f"Stop {_price(payload['stop'])} · Target {_price(payload['target'])}\n"
                f"Expires {payload['expires_at']}\n"
                f"Modeled round-trip cost {float(payload.get('modeled_cost_bps') or 0):.1f} bps\n"
                "Paper research only. No order was placed.", token, chat_id,
            )
            with journal._connect() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO study_notification_deliveries(specification_id,signal_key,sent_at) VALUES (?,?,?)",
                    (spec_id, row.signal_key, datetime.now(timezone.utc).isoformat()),
                )
            sent += 1
    return sent
