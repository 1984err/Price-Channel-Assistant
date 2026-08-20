from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

from journal import _connect, init_db


HORIZONS = {"15m": timedelta(hours=12), "4h": timedelta(days=7), "1d": timedelta(days=30)}
BAR_WIDTH = {"15m": timedelta(minutes=15), "4h": timedelta(hours=1), "1d": timedelta(hours=1)}


def _utc(value: Any) -> pd.Timestamp:
    return pd.to_datetime(value, utc=True)


def _boundary_at(channel: dict[str, Any], when: pd.Timestamp, side: str) -> float | None:
    try:
        if "anchor1_time" in channel:
            t1, t2 = _utc(channel["anchor1_time"]), _utc(channel["anchor2_time"])
            p1, p2 = float(channel["anchor1_price"]), float(channel["anchor2_price"])
        else:
            a1 = channel.get("Anchor 1", channel.get("anchor1", {}))
            a2 = channel.get("Anchor 2", channel.get("anchor2", {}))
            t1, t2 = _utc(a1["time"]), _utc(a2["time"])
            p1, p2 = float(a1["price"]), float(a2["price"])
        elapsed = (when - t1).total_seconds()
        span = max((t2 - t1).total_seconds(), 1.0)
        line = p1 + (p2 - p1) * elapsed / span
        offset = float(channel.get("Opposite offset", channel.get("opposite_offset", 0)) or 0)
        position = str(channel.get("lane_position", ""))
        inferred = "lower" if "bottom" in position.lower() else ("upper" if "top" in position.lower() else side)
        anchor_side = str(channel.get("Line role", channel.get("line_role", inferred))).lower()
        if side.lower() == anchor_side:
            return line
        return line + offset if side.lower() == "upper" else line - offset
    except (KeyError, TypeError, ValueError):
        return None


def ensure_real_cases(event_id: int, earliest_candle: Any | None = None) -> int:
    """Freeze two predeclared entry rules for a saved channel contact."""
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM passive_events WHERE id=?", (event_id,)).fetchone()
        if not row or not row["channel_json"]:
            return 0
        timeframe = str(row["timeframes"]).split(",")[0].strip()
        if timeframe not in HORIZONS:
            return 0
        started = _utc(row["started_at"])
        if earliest_candle is not None and _utc(earliest_candle) > started + BAR_WIDTH[timeframe]:
            return 0  # The beginning of the path is missing; do not manufacture a result.
        regime = json.dumps({
            "asset_class": row["asset_class"], "liquidity_group": row["liquidity_group"],
            "directions": row["directions"], "atr_pct": float(row["reference_atr"]) / max(float(row["zone_center"]), 1e-12),
        })
        inserted = 0
        for variant in ("immediate", "rejection_close"):
            fingerprint = f"real-v1|{event_id}|{variant}|0.5|1.0"
            overlap = conn.execute(
                """SELECT 1 FROM validation_cases WHERE ticker=? AND timeframe=? AND entry_variant=?
                   AND case_type='real_channel' AND status IN ('pending_entry','open') AND overlap_excluded=0 LIMIT 1""",
                (row["ticker"], timeframe, variant),
            ).fetchone()
            cursor = conn.execute(
                """INSERT OR IGNORE INTO validation_cases
                   (fingerprint,passive_event_id,case_type,ticker,timeframe,boundary,entry_variant,started_at,
                    reference_atr,overlap_excluded,exclusion_reason,channel_json,regime_json,source)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (fingerprint, event_id, "real_channel", row["ticker"], timeframe, row["zone_side"], variant,
                 row["started_at"], row["reference_atr"], int(bool(overlap)), "overlapping exposure" if overlap else None,
                 row["channel_json"], regime, row["source"]),
            )
            inserted += cursor.rowcount
        return inserted


def record_away_control(ticker: str, timeframe: str, price: float, atr: float,
                        extras: dict[str, Any], hours: int = 6) -> bool:
    """Create a deterministic, non-boundary placebo observation at most once per time block."""
    init_db()
    now = datetime.now(timezone.utc)
    block = int(now.timestamp() // (hours * 3600))
    fingerprint = f"away-v1|{ticker}|{timeframe}|{block}"
    side = "Upper" if int(hashlib.sha256(fingerprint.encode()).hexdigest(), 16) % 2 else "Lower"
    regime = json.dumps({"asset_class": extras.get("asset_class"), "liquidity_group": extras.get("liquidity_group"),
                         "atr_pct": atr / max(price, 1e-12)})
    with _connect() as conn:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO validation_cases
               (fingerprint,case_type,ticker,timeframe,boundary,entry_variant,started_at,reference_atr,regime_json)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (fingerprint, "away_control", ticker, timeframe, side, "immediate", now.isoformat(), atr, regime),
        )
    return bool(cursor.rowcount)


def pending_timeframes(ticker: str) -> set[str]:
    init_db()
    with _connect() as conn:
        rows = conn.execute("SELECT DISTINCT timeframe FROM validation_cases WHERE ticker=? AND status IN ('pending_entry','open') AND overlap_excluded=0", (ticker,)).fetchall()
    return {str(row[0]) for row in rows}


def _enter(case: dict[str, Any], candles: pd.DataFrame) -> tuple[int, float, pd.Timestamp, float, float] | None:
    started = _utc(case["started_at"])
    channel = json.loads(case["channel_json"]) if case.get("channel_json") else {}
    side = str(case["boundary"])
    for idx, candle in candles.iterrows():
        when = _utc(candle.time)
        if when <= started:
            continue
        boundary = _boundary_at(channel, when, side) if channel else float(candle.open)
        if boundary is None:
            continue
        if case["entry_variant"] == "rejection_close":
            touched = float(candle.high) >= boundary if side == "Upper" else float(candle.low) <= boundary
            rejected = float(candle.close) < boundary if side == "Upper" else float(candle.close) > boundary
            if not (touched and rejected):
                continue
            entry = float(candle.close)
        else:
            entry = float(candle.open)
        atr = float(case["reference_atr"])
        stop = boundary + float(case["stop_atr"]) * atr if side == "Upper" else boundary - float(case["stop_atr"]) * atr
        risk = stop - entry if side == "Upper" else entry - stop
        if risk <= max(entry * 0.00002, 1e-12):
            continue
        target = entry - risk * float(case["rr_ratio"]) if side == "Upper" else entry + risk * float(case["rr_ratio"])
        return int(idx), entry, when, stop, target
    return None


def update_cases(ticker: str, candles: pd.DataFrame, timeframes: set[str]) -> int:
    """Resolve frozen experiments using exact candle order; ambiguous same-bar hits never count."""
    if candles.empty:
        return 0
    init_db()
    frame = candles.copy().reset_index(drop=True)
    frame["time"] = pd.to_datetime(frame.time, utc=True)
    earliest = frame.time.min()
    with _connect() as conn:
        events = conn.execute("SELECT id FROM passive_events WHERE ticker=? AND channel_json IS NOT NULL", (ticker,)).fetchall()
    for event in events:
        ensure_real_cases(int(event[0]), earliest)
    placeholders = ",".join("?" for _ in timeframes)
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM validation_cases WHERE ticker=? AND timeframe IN ({placeholders}) AND status IN ('pending_entry','open') AND overlap_excluded=0",
            (ticker, *sorted(timeframes)),
        ).fetchall()
    changed = 0
    round_trip_bps = max(0.0, float(os.getenv("VALIDATION_ROUND_TRIP_BPS", "9")))
    for raw in rows:
        case = dict(raw)
        entry_index = None
        if case["status"] == "pending_entry":
            entered = _enter(case, frame)
            if entered is None:
                if _utc(frame.time.max()) - _utc(case["started_at"]) >= HORIZONS[case["timeframe"]]:
                    with _connect() as conn:
                        conn.execute("UPDATE validation_cases SET status='timeout',result='No entry',resolved_at=? WHERE id=?", (frame.time.max().isoformat(), case["id"]))
                    changed += 1
                continue
            entry_index, entry, entry_time, stop, target = entered
            case.update(entry_price=entry, entry_time=entry_time.isoformat(), stop_price=stop, target_price=target, status="open")
            with _connect() as conn:
                conn.execute("UPDATE validation_cases SET status='open',entry_time=?,entry_price=?,stop_price=?,target_price=? WHERE id=?",
                             (case["entry_time"], entry, stop, target, case["id"]))
        if entry_index is None:
            indices = frame.index[frame.time >= _utc(case["entry_time"])].tolist()
            entry_index = indices[0] if indices else len(frame)
        if case["entry_variant"] == "rejection_close":
            entry_index += 1
        result = None
        resolved = None
        for _, candle in frame.iloc[entry_index:].iterrows():
            stop_hit = float(candle.high) >= case["stop_price"] if case["boundary"] == "Upper" else float(candle.low) <= case["stop_price"]
            target_hit = float(candle.low) <= case["target_price"] if case["boundary"] == "Upper" else float(candle.high) >= case["target_price"]
            if stop_hit and target_hit:
                result, resolved = "Ambiguous", candle.time; break
            if target_hit:
                result, resolved = "Win", candle.time; break
            if stop_hit:
                result, resolved = "Loss", candle.time; break
        if result is None and _utc(frame.time.max()) - _utc(case["started_at"]) >= HORIZONS[case["timeframe"]]:
            result, resolved = "Timeout", frame.time.max()
        if result:
            gross = 1.0 if result == "Win" else (-1.0 if result == "Loss" else None)
            risk = abs(float(case["entry_price"]) - float(case["stop_price"]))
            fee_r = round_trip_bps / 10000 * float(case["entry_price"]) / risk if gross is not None else None
            net = gross - fee_r if gross is not None else None
            with _connect() as conn:
                conn.execute("""UPDATE validation_cases SET status='complete',result=?,resolved_at=?,gross_r=?,fee_r=?,net_r=?,ambiguous=? WHERE id=?""",
                             (result, _utc(resolved).isoformat(), gross, fee_r, net, int(result == "Ambiguous"), case["id"]))
            changed += 1
    return changed


def cases_frame() -> pd.DataFrame:
    init_db()
    with _connect() as conn:
        return pd.read_sql_query("SELECT * FROM validation_cases ORDER BY started_at", conn)


def setup_summary() -> pd.DataFrame:
    data = cases_frame()
    if data.empty:
        return pd.DataFrame()
    decided = data[(data.overlap_excluded.eq(0)) & data.result.isin(["Win", "Loss"])].copy()
    rows = []
    for keys, group in decided.groupby(["case_type", "timeframe", "boundary", "entry_variant"]):
        group = group.sort_values("started_at")
        split = max(1, int(len(group) * .7)); later = group.iloc[split:]
        wins = group.result.eq("Win").mean(); expectancy = group.net_r.mean()
        later_expectancy = later.net_r.mean() if len(later) else None
        days = (pd.to_datetime(group.started_at, utc=True).max() - pd.to_datetime(group.started_at, utc=True).min()).days if len(group) > 1 else 0
        state = "Candidate"
        if len(group) >= 50 and later_expectancy is not None and later_expectancy > 0: state = "Forward testing"
        if len(group) >= 200 and len(later) >= 50 and later_expectancy > 0 and days >= 28: state = "Promising"
        rows.append(dict(zip(("Case", "Timeframe", "Boundary", "Entry"), keys)) |
                    {"Decided": len(group), "Win rate": wins, "Net expectancy": expectancy,
                     "Later trades": len(later), "Later expectancy": later_expectancy, "Days": days, "State": state})
    return pd.DataFrame(rows)
