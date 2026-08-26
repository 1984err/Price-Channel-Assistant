from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from typing import Any

from dotenv import dotenv_values, set_key
import pandas as pd
import requests

import journal


ENV_PATH = Path(__file__).resolve().parent / ".env"
STATUS_PATH = Path(__file__).resolve().parent / ".telegram-alert-status.json"


def credentials() -> tuple[str, str]:
    values = {**dotenv_values(ENV_PATH), **os.environ}
    return str(values.get("TELEGRAM_BOT_TOKEN") or ""), str(values.get("TELEGRAM_CHAT_ID") or "")


def save_credentials(token: str, chat_id: str) -> None:
    ENV_PATH.touch(exist_ok=True)
    set_key(str(ENV_PATH), "TELEGRAM_BOT_TOKEN", token.strip(), quote_mode="always")
    set_key(str(ENV_PATH), "TELEGRAM_CHAT_ID", chat_id.strip(), quote_mode="always")
    os.environ["TELEGRAM_BOT_TOKEN"] = token.strip()
    os.environ["TELEGRAM_CHAT_ID"] = chat_id.strip()


def send_message(text: str, token: str | None = None, chat_id: str | None = None) -> None:
    stored_token, stored_chat = credentials()
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{token or stored_token}/sendMessage",
                json={"chat_id": chat_id or stored_chat, "text": text}, timeout=15,
            )
            response.raise_for_status()
            return
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (2 ** attempt))
    raise RuntimeError(f"Telegram delivery failed after three attempts: {last_error}")


def write_delivery_status(*, error: str | None = None, sent: int = 0) -> None:
    temporary = STATUS_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps({
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "sent": int(sent), "error": error,
    }), encoding="utf-8")
    temporary.replace(STATUS_PATH)


def discover_chat_id(token: str) -> str:
    """Verify a BotFather token and return the most recent chat that contacted it."""
    base = f"https://api.telegram.org/bot{token.strip()}"
    identity = requests.get(f"{base}/getMe", timeout=15)
    if identity.status_code == 404:
        raise ValueError("Telegram rejected this bot token. In BotFather, open the bot and generate a fresh token with /token.")
    identity.raise_for_status()
    updates = requests.get(f"{base}/getUpdates", timeout=15)
    updates.raise_for_status()
    payload = updates.json()
    for update in reversed(payload.get("result", [])):
        message = update.get("message") or update.get("channel_post") or update.get("my_chat_member")
        chat = message.get("chat") if isinstance(message, dict) else None
        if chat and chat.get("id") is not None:
            return str(chat["id"])
    raise ValueError("No chat was found. Open the bot in Telegram, press Start, send it a message, then try again.")


def add_rule(name: str, rule: dict[str, Any]) -> int:
    journal.init_db()
    with journal._connect() as conn:
        cursor = conn.execute(
            "INSERT INTO telegram_alert_rules(name,created_at,rule_json) VALUES (?,?,?)",
            (name.strip(), datetime.now(timezone.utc).isoformat(), json.dumps(rule)),
        )
        return int(cursor.lastrowid)


def alert_rules() -> pd.DataFrame:
    journal.init_db()
    with journal._connect() as conn:
        return pd.read_sql_query("SELECT * FROM telegram_alert_rules ORDER BY id DESC", conn)


def update_rule(rule_id: int, *, name: str | None = None, enabled: bool | None = None) -> None:
    with journal._connect() as conn:
        if name is not None:
            conn.execute("UPDATE telegram_alert_rules SET name=? WHERE id=?", (name.strip(), int(rule_id)))
        if enabled is not None:
            conn.execute("UPDATE telegram_alert_rules SET enabled=? WHERE id=?", (int(enabled), int(rule_id)))


def delete_rule(rule_id: int) -> None:
    with journal._connect() as conn:
        conn.execute("DELETE FROM telegram_alert_rules WHERE id=?", (int(rule_id),))


def _matches(row: pd.Series, rule: dict) -> bool:
    exact = (("Timeframe", "timeframe"), ("Boundary", "boundary"))
    if any(rule.get(key) and str(row[column]) != str(rule[key]) for column, key in exact):
        return False
    # Boundary Simulator rules test fades back into the channel. Never turn a
    # breakthrough-biased current opportunity into a rejection/bounce alert.
    expected_bias = "Rejection" if str(row["Boundary"]) == "Upper" else "Bounce"
    if str(row.get("Bias")) != expected_bias:
        return False
    lists = (("Asset", "assets"), ("_Asset Class", "asset_classes"),
             ("_Channel Direction", "channel_directions"), ("_Liquidity Group", "liquidity"))
    if any(rule.get(key) and str(row[column]) not in rule[key] for column, key in lists):
        return False
    projection = row.get("Projection")
    if rule.get("minimum_projection") is not None and (pd.isna(projection) or float(projection) < float(rule["minimum_projection"])):
        return False
    for column, key in (("_CVD", "cvd"), ("_OI Change", "oi")):
        choice, value = rule.get(key, "Any"), pd.to_numeric(pd.Series([row.get(column)]), errors="coerce").iloc[0]
        if choice == "Positive" and (pd.isna(value) or value <= 0):
            return False
        if choice == "Negative" and (pd.isna(value) or value >= 0):
            return False
    return True


def trade_levels(row: pd.Series, rule: dict) -> tuple[float, float, float] | None:
    # Historical simulations measure excursions from the boundary center. Keep
    # live reference levels on that identical fixed-ATR basis.
    entry = float(row.get("_Zone Center", (float(row["_Zone Low"]) + float(row["_Zone High"])) / 2))
    atr = max(float(row["_ATR"]), 1e-12)
    stop_atr, rr = float(rule.get("stop_atr", .5)), float(rule.get("rr_ratio", 1.0))
    structural_target = rule.get("target_mode") == "Opposite channel boundary"
    offset = pd.to_numeric(pd.Series([row.get("_Opposite Offset")]), errors="coerce").iloc[0]
    if str(row["Boundary"]) == "Upper":
        stop = entry + stop_atr * atr
        target = entry + float(offset) if structural_target and pd.notna(offset) else entry - stop_atr * atr * rr
    else:
        stop = entry - stop_atr * atr
        target = entry + float(offset) if structural_target and pd.notna(offset) else entry + stop_atr * atr * rr
    if structural_target and (pd.isna(offset) or (str(row["Boundary"]) == "Upper" and target >= entry)
                              or (str(row["Boundary"]) == "Lower" and target <= entry)):
        return None
    return entry, stop, target


def _price(value: float) -> str:
    absolute = abs(float(value))
    if absolute >= 1000:
        return f"{value:,.2f}"
    if absolute >= 1:
        return f"{value:,.4f}"
    if absolute >= .01:
        return f"{value:.6f}"
    return f"{value:.8f}"


def process_alerts(opportunities: pd.DataFrame) -> int:
    token, chat_id = credentials()
    rules = alert_rules()
    if not token or not chat_id or rules.empty or opportunities.empty:
        return 0
    sent = 0
    for rule_row in rules[rules.enabled.eq(1)].itertuples():
        rule = json.loads(rule_row.rule_json)
        for _, opportunity in opportunities.iterrows():
            if not _matches(opportunity, rule):
                continue
            event_id = int(opportunity["_Event ID"])
            with journal._connect() as conn:
                exists = conn.execute(
                    "SELECT 1 FROM telegram_alert_deliveries WHERE rule_id=? AND event_id=?",
                    (int(rule_row.id), event_id),
                ).fetchone()
            if exists:
                continue
            levels = trade_levels(opportunity, rule)
            if levels is None:
                continue
            entry, stop, target = levels
            atr = float(opportunity["_ATR"])
            stop_atr = float(rule.get("stop_atr", .5))
            rr = float(rule.get("rr_ratio", 1.0))
            live_price = float(opportunity["_Entry Price"])
            projection = "unavailable" if pd.isna(opportunity.Projection) else f"{opportunity.Projection:.0%}"
            distance = float(opportunity["Distance (ATR)"])
            distance_text = "inside the boundary zone" if distance == 0 else f"{distance:.3f} ATR from the zone"
            effective_rr = abs(target - entry) / max(abs(stop - entry), 1e-12)
            structural_target = rule.get("target_mode") == "Opposite channel boundary"
            target_description = (f"opposite channel boundary · {effective_rr:.2f}R"
                                  if structural_target else f"{stop_atr * rr:g} ATR inward")
            send_message(
                f"{rule_row.name}\n{opportunity.Asset} · {opportunity.Timeframe} · "
                f"{opportunity.Boundary} boundary\n{opportunity.Bias} · projection {projection}\n"
                f"Current scanned price {_price(live_price)} · {distance_text}\n"
                f"Boundary reference entry {_price(entry)}\nATR {_price(atr)}\n"
                f"Stop loss {_price(stop)} ({stop_atr:g} ATR outward)\n"
                f"Take profit {_price(target)} ({target_description})\n"
                f"R:R {effective_rr:.2f}:1\n"
                f"{opportunity['Comparable events']} comparable events · scanned {opportunity['Last checked']}",
                token, chat_id,
            )
            with journal._connect() as conn:
                conn.execute("INSERT OR IGNORE INTO telegram_alert_deliveries (rule_id,event_id,sent_at) VALUES (?,?,?)",
                             (int(rule_row.id), event_id, datetime.now(timezone.utc).isoformat()))
            sent += 1
    return sent


def process_current_alerts(ticker: str) -> int:
    token, chat_id = credentials()
    rules = alert_rules()
    if not token or not chat_id or rules.empty or not rules.enabled.eq(1).any():
        return 0
    from opportunity_scanner import build_opportunities
    current = journal.current_boundary_events()
    current = current[current.ticker.astype(str).str.upper().eq(ticker.upper())]
    return process_alerts(build_opportunities(current, journal.passive_event_dataset()))


def process_all_current_alerts() -> int:
    """Retry every unsent current event independently of the market scan order."""
    token, chat_id = credentials()
    rules = alert_rules()
    if not token or not chat_id or rules.empty or not rules.enabled.eq(1).any():
        write_delivery_status()
        return 0
    try:
        from opportunity_scanner import build_opportunities
        opportunities = build_opportunities(journal.current_boundary_events(), journal.passive_event_dataset())
        sent = process_alerts(opportunities)
        write_delivery_status(sent=sent)
        return sent
    except Exception as exc:
        write_delivery_status(error=str(exc))
        raise


def process_health_transitions(token: str | None = None, chat_id: str | None = None) -> int:
    """Notify once when a studied setup changes health; initial states are recorded silently."""
    from strategy_health import all_health

    report = all_health()
    if report.empty:
        return 0
    sent = 0
    for row in report.itertuples():
        with journal._connect() as conn:
            previous = conn.execute(
                "SELECT last_state FROM strategy_health_notifications WHERE strategy_id=? AND cohort_key=?",
                (int(row.strategy_id), row.cohort_key),
            ).fetchone()
            if previous is None:
                conn.execute(
                    "INSERT INTO strategy_health_notifications(strategy_id,cohort_key,last_state,updated_at) VALUES (?,?,?,?)",
                    (int(row.strategy_id), row.cohort_key, row.state, datetime.now(timezone.utc).isoformat()),
                )
                continue
        if str(previous["last_state"]) == row.state:
            continue
        recent = row.recent
        rate = "unavailable" if recent.get("win_rate") is None else f"{recent['win_rate']:.1%}"
        send_message(
            f"Strategy health changed: {row.state}\n"
            f"{row.timeframe} {row.asset_class} · {row.direction.lower()} at the {row.boundary.lower()} boundary\n"
            f"Last {recent.get('trades', 0)} independent trades: {rate} wins · "
            f"{recent.get('average_r', 0):+.2f} times risk per trade\n"
            f"{row.reasons[0]}", token, chat_id,
        )
        with journal._connect() as conn:
            conn.execute(
                "UPDATE strategy_health_notifications SET last_state=?,updated_at=? WHERE strategy_id=? AND cohort_key=?",
                (row.state, datetime.now(timezone.utc).isoformat(), int(row.strategy_id), row.cohort_key),
            )
        sent += 1
    return sent
