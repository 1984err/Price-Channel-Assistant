from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from canonical_research import build_regime
from journal import _connect, init_db


CORE_STRATEGY_KEY = "return_into_channel"
CORE_STRATEGY_VERSION = 1
CORE_CONFIG = {
    "entry": {"model": "boundary_observation", "evaluation_starts": "next_15m_candle"},
    "direction_by_boundary": {"Lower": "LONG", "Upper": "SHORT"},
    "target": {"model": "percent", "value": 0.02},
    "stop": {"model": "percent", "value": 0.01},
    "leverage_for_reporting": 10.0,
    "timeframes": ["15m", "4h", "1d"],
    "asset_classes": ["crypto", "equity", "index", "commodity"],
    "cooldown_hours": {"15m": 4, "4h": 24, "1d": 72},
    "maximum_holding_hours": {"15m": 24, "4h": 168, "1d": 720},
}


def ensure_core_strategy() -> int:
    init_db()
    with _connect() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO strategy_definitions
               (strategy_key,version,name,created_at,active,config_json) VALUES (?,?,?,?,1,?)""",
            (CORE_STRATEGY_KEY, CORE_STRATEGY_VERSION,
             "Return into channel - 2% target / 1% stop",
             datetime.now(timezone.utc).isoformat(), json.dumps(CORE_CONFIG)),
        )
        row = conn.execute(
            "SELECT id FROM strategy_definitions WHERE strategy_key=? AND version=?",
            (CORE_STRATEGY_KEY, CORE_STRATEGY_VERSION),
        ).fetchone()
        conn.execute("UPDATE strategy_definitions SET name=? WHERE id=?",
                     ("Return into channel - 2% target / 1% stop", int(row["id"])))
    return int(row["id"])


def active_strategies() -> list[dict[str, Any]]:
    ensure_core_strategy()
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM strategy_definitions WHERE active=1 ORDER BY id").fetchall()
    return [{"id": int(row["id"]), "key": row["strategy_key"], "version": int(row["version"]),
             "name": row["name"], "config": json.loads(row["config_json"])} for row in rows]


def _matches(config: dict[str, Any], timeframe: str, asset_class: str | None, boundary: str) -> bool:
    return (timeframe in config.get("timeframes", [])
            and (not config.get("asset_classes") or asset_class in config["asset_classes"])
            and boundary in config.get("direction_by_boundary", {}))


def _level(entry: float, direction: str, specification: dict[str, Any], atr: float,
           target: bool) -> float:
    sign = 1 if direction == "LONG" else -1
    if not target:
        sign *= -1
    model, value = specification.get("model"), float(specification.get("value", 0))
    if model == "percent":
        return entry * (1 + sign * value)
    if model == "atr":
        return entry + sign * value * atr
    raise ValueError(f"Unsupported strategy level model: {model}")


def migrate_canonical_trials() -> int:
    """Seed the versioned engine from the exact legacy canonical experiment."""
    strategy_id = ensure_core_strategy()
    with _connect() as conn:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO strategy_trials
               (strategy_id,passive_event_id,ticker,asset_class,timeframe,boundary,direction,
                signal_time,evaluation_start,entry_price,target_price,stop_price,status,result,
                resolved_at,gross_r,gross_roi_pct,ambiguous,independent,exclusion_reason,
                market_episode,regime_json,source)
               SELECT ?,passive_event_id,ticker,asset_class,timeframe,boundary,direction,
                signal_time,evaluation_start,entry_price,target_price,stop_price,status,result,
                resolved_at,gross_r,gross_roi_pct,ambiguous,independent,exclusion_reason,
                market_episode,regime_json,source FROM canonical_boundary_trades""",
            (strategy_id,),
        )
        return int(cursor.rowcount)


def ensure_trials(event_id: int, price: float, atr: float, frames: dict[str, pd.DataFrame],
                  extras: dict[str, Any], zone: dict[str, Any]) -> int:
    migrate_canonical_trials()
    now = datetime.now(timezone.utc)
    timeframe = str(zone["Timeframes"]).split(",")[0].strip()
    boundary = str(zone["Side"])
    regime = build_regime(frames, extras, zone)
    inserted = 0
    with _connect() as conn:
        event = conn.execute("SELECT ticker,asset_class,source FROM passive_events WHERE id=?", (event_id,)).fetchone()
        if not event:
            return 0
        for strategy in active_strategies():
            config = strategy["config"]
            if not _matches(config, timeframe, event["asset_class"], boundary):
                continue
            direction = str(config["direction_by_boundary"][boundary])
            target = _level(float(price), direction, config["target"], float(atr), True)
            stop = _level(float(price), direction, config["stop"], float(atr), False)
            cooldown_hours = float(config.get("cooldown_hours", {}).get(timeframe, 24))
            cutoff = (now - pd.Timedelta(hours=cooldown_hours)).isoformat()
            overlap = conn.execute(
                """SELECT id FROM strategy_trials WHERE strategy_id=? AND ticker=? AND timeframe=?
                   AND direction=? AND signal_time>=? ORDER BY signal_time DESC LIMIT 1""",
                (strategy["id"], event["ticker"], timeframe, direction, cutoff),
            ).fetchone()
            bucket = int(now.timestamp() // (cooldown_hours * 3600))
            cursor = conn.execute(
                """INSERT OR IGNORE INTO strategy_trials
                   (strategy_id,passive_event_id,ticker,asset_class,timeframe,boundary,direction,
                    signal_time,evaluation_start,entry_price,target_price,stop_price,independent,
                    exclusion_reason,market_episode,regime_json,source)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (strategy["id"], event_id, event["ticker"], event["asset_class"], timeframe,
                 boundary, direction, now.isoformat(), pd.Timestamp(now).ceil("15min").isoformat(),
                 float(price), target, stop, 0 if overlap else 1,
                 "same market and strategy inside cooldown" if overlap else None,
                 f"{event['asset_class'] or 'unknown'}|{timeframe}|{direction}|{bucket}",
                 json.dumps(regime), event["source"]),
            )
            inserted += int(bool(cursor.rowcount))
    return inserted


def update_trials(ticker: str, candles: pd.DataFrame) -> int:
    migrate_canonical_trials()
    frame = candles.copy().sort_values("time").reset_index(drop=True)
    frame["time"] = pd.to_datetime(frame.time, utc=True)
    strategies = {item["id"]: item["config"] for item in active_strategies()}
    completed = 0
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM strategy_trials WHERE ticker=? AND status='open'", (ticker.upper(),)).fetchall()
        for trial in rows:
            config = strategies.get(int(trial["strategy_id"]))
            if not config:
                continue
            result = resolved_at = None
            ambiguous = 0
            future = frame[frame.time >= pd.Timestamp(trial["evaluation_start"])]
            for candle in future.itertuples():
                if trial["direction"] == "LONG":
                    target_hit = float(candle.high) >= float(trial["target_price"])
                    stop_hit = float(candle.low) <= float(trial["stop_price"])
                else:
                    target_hit = float(candle.low) <= float(trial["target_price"])
                    stop_hit = float(candle.high) >= float(trial["stop_price"])
                if target_hit and stop_hit:
                    result, ambiguous = "Ambiguous", 1
                elif target_hit:
                    result = "Win"
                elif stop_hit:
                    result = "Loss"
                if result:
                    resolved_at = pd.Timestamp(candle.time).isoformat()
                    break
            maximum = float(config.get("maximum_holding_hours", {}).get(trial["timeframe"], 72))
            elapsed = pd.Timestamp(frame.iloc[-1].time) - pd.Timestamp(trial["signal_time"])
            if result is None and elapsed >= pd.Timedelta(hours=maximum):
                result, resolved_at = "Expired", pd.Timestamp(frame.iloc[-1].time).isoformat()
            if not result:
                continue
            risk = abs(float(trial["entry_price"]) - float(trial["stop_price"]))
            reward = abs(float(trial["target_price"]) - float(trial["entry_price"]))
            gross_r = reward / max(risk, 1e-12) if result == "Win" else -1.0 if result == "Loss" else None
            price_return = reward / float(trial["entry_price"]) if result == "Win" else -risk / float(trial["entry_price"]) if result == "Loss" else None
            roi = None if price_return is None else price_return * float(config.get("leverage_for_reporting", 1)) * 100
            conn.execute(
                """UPDATE strategy_trials SET status='complete',result=?,resolved_at=?,gross_r=?,
                   gross_roi_pct=?,ambiguous=? WHERE id=?""",
                (result, resolved_at, gross_r, roi, ambiguous, trial["id"]),
            )
            completed += 1
    return completed


def backfill_price_regimes(ticker: str, frames: dict[str, pd.DataFrame]) -> int:
    """Recover strictly pre-signal price context; unavailable historical flow remains empty."""
    migrate_canonical_trials()
    prepared_frames = {}
    for timeframe, frame in frames.items():
        value = frame.copy().sort_values("time").reset_index(drop=True)
        value["time"] = pd.to_datetime(value.time, utc=True)
        prepared_frames[timeframe] = value
    written = 0
    with _connect() as conn:
        rows = conn.execute(
            """SELECT t.id,t.signal_time,t.regime_json,e.zone_side,e.timeframes,e.directions,
                      e.zone_low,e.zone_high,e.channel_json,o.context_json
               FROM strategy_trials t JOIN passive_events e ON e.id=t.passive_event_id
               LEFT JOIN passive_event_observations o ON o.event_id=e.id AND o.captured_at=(
                 SELECT MIN(x.captured_at) FROM passive_event_observations x WHERE x.event_id=e.id)
               WHERE t.ticker=?""", (ticker.upper(),),
        ).fetchall()
        for row in rows:
            try:
                existing = json.loads(row["regime_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                existing = {}
            if existing.get("asset_return_4h_pct") is not None:
                continue
            signal = pd.Timestamp(row["signal_time"])
            past = {key: value[value.time < signal].copy() for key, value in prepared_frames.items()}
            if any(len(value) < 120 for value in past.values()):
                continue
            try:
                extras = json.loads(row["context_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                extras = {}
            try:
                channel = json.loads(row["channel_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                channel = {}
            zone = {"Side": row["zone_side"], "Timeframes": row["timeframes"],
                    "Directions": row["directions"], "Zone low": row["zone_low"],
                    "Zone high": row["zone_high"], "Channel": channel}
            recovered = build_regime(past, extras, zone)
            merged = {**existing, **{key: value for key, value in recovered.items() if value is not None}}
            conn.execute("UPDATE strategy_trials SET regime_json=? WHERE id=?", (json.dumps(merged), row["id"]))
            written += 1
    return written


def trials_frame(strategy_id: int | None = None, independent_only: bool = False) -> pd.DataFrame:
    migrate_canonical_trials()
    clauses, params = [], []
    if strategy_id is not None:
        clauses.append("strategy_id=?"); params.append(int(strategy_id))
    if independent_only:
        clauses.append("independent=1")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connect() as conn:
        frame = pd.read_sql_query(f"SELECT * FROM strategy_trials {where} ORDER BY signal_time DESC", conn, params=params)
    if not frame.empty:
        regime = frame.regime_json.map(lambda value: json.loads(value or "{}"))
        frame = pd.concat([frame.drop(columns=["regime_json"]), pd.json_normalize(regime)], axis=1)
    return frame
