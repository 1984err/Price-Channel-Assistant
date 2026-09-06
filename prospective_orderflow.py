from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import time
from typing import Any

import pandas as pd

import journal
from orderflow_stream import ensure_orderflow_symbols, orderflow_features
from quant_workflow import (append_state, init_workflow_db, latest_state, load_specification,
                            specifications_frame, StudySpecification)
from canonical_store import storage_budget_available
from study_modules import get_study_module


_LAST_TRUE: dict[tuple[int, str], bool] = {}
_ARMED: dict[tuple[int, str], dict[str, Any]] = {}


def absorption_exhaustion_specification() -> StudySpecification:
    """The first frozen order-flow thesis; thresholds are fixed before collection."""
    return StudySpecification(
        study_key="sell-absorption-exhaustion-v1",
        name="Sell-Side Absorption and Exhaustion",
        family_key="sell-absorption-exhaustion",
        thesis=("After an active two-minute sell imbalance and a five-minute decline, a rapid weakening "
                "of aggressive selling accompanied by non-negative short-term price response and replenishing "
                "bid depth precedes a stronger one-hour rebound than the initial pressure event or ordinary windows."),
        engine="orderflow_transition", markets=("ALL_ELIGIBLE",), timeframe="15m",
        event={
            "mode": "arm_then_confirm", "metric": "of_120s_taker_imbalance", "operator": "<=",
            "threshold": -.60, "minimum_history_seconds": 300, "trade_direction": "long",
            "cooldown_seconds": 900, "within_seconds": 300,
            "arming_conditions": [
                {"field": "of_300s_trade_price_change_bps", "operator": "<=", "value": -20},
                {"field": "of_120s_spread_last_bps", "operator": "<=", "value": 10},
            ],
            "confirmation": {"metric": "of_30s_taker_imbalance", "operator": ">=", "threshold": -.10},
            "confirmation_conditions": [
                {"field": "of_30s_trade_price_change_bps", "operator": ">=", "value": 0},
                {"field": "of_120s_bid_depth_10bps_change_pct", "operator": ">=", "value": 5},
            ],
            "required_fields": ["Hyperliquid live trades", "Hyperliquid live order book"],
        },
        conditions=(), outcome={"horizon_seconds": 3600, "primary_measure": "directional_return_bps"},
        control={"cohorts": ["initial sell-pressure baseline", "ordinary same-market windows"],
                 "match_on": ["market", "UTC session", "activity", "volatility"]},
        costs={"fee_bps": 3.5, "slippage_bps": 2.0},
        discovery_fraction=.67, minimum_events=100, minimum_market_days=20,
        maximum_family_tests=3,
        stopping_rules={
            "evidence_to_advance": ("At least 100 completed confirmations across 20 market days; the later-period "
                                    "median one-hour move must exceed both baselines by at least 10 basis points after costs."),
            "retire": ("Retire or redesign if 150 completed confirmations across 30 market days fail to exceed both "
                       "baselines, or if the effect reverses in the untouched later period."),
        },
    )


def begin_collection(specification_id: int) -> tuple[bool, str]:
    spec = load_specification(specification_id)
    module = get_study_module(spec.engine)
    if module is None or module.execution_mode != "prospective":
        return False, "This study uses historical research rather than prospective order-flow collection."
    state = latest_state(specification_id)
    if state == "Prospective collection":
        return False, "Prospective collection is already active."
    if state != "Frozen":
        return False, f"Collection cannot start while the study is {state.lower()}."
    append_state(specification_id, "Prospective collection",
                 "The frozen order-flow rule began collecting live observations and ordinary-window controls.",
                 actor="User confirmation")
    return True, "Prospective order-flow collection is active. No trade signal or strategy claim is being made."


def active_targets(default_markets: list[str]) -> list[tuple[int, str]]:
    frame = specifications_frame()
    if frame.empty:
        return []
    targets: list[tuple[int, str]] = []
    for row in frame.itertuples():
        if row.current_state != "Prospective collection":
            continue
        spec = load_specification(int(row.id))
        module = get_study_module(spec.engine)
        if module is None or module.execution_mode != "prospective":
            continue
        markets = default_markets if "ALL_ELIGIBLE" in spec.markets else list(spec.markets)
        targets.extend((int(row.id), market) for market in markets)
    return sorted(set(targets))


def _comparison(value: float, operator: str, threshold: float) -> bool:
    return {">": value > threshold, ">=": value >= threshold,
            "<": value < threshold, "<=": value <= threshold}[operator]


def _conditions_match(features: dict[str, Any], conditions: list[dict[str, Any]]) -> bool:
    for condition in conditions:
        value = features.get(str(condition["field"]))
        if value is None or not _comparison(float(value), str(condition["operator"]), float(condition["value"])):
            return False
    return True


def _direction(rule: str, value: float) -> str:
    if rule in {"long", "short"}:
        return rule
    positive = value >= 0
    if rule == "opposite_metric_sign":
        positive = not positive
    return "long" if positive else "short"


def _event_key(specification_id: int, market: str, kind: str, opened: datetime) -> str:
    raw = f"{specification_id}|{market}|{kind}|{opened.isoformat()}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _recent_event(specification_id: int, market: str, kind: str, since: datetime) -> bool:
    with journal._connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM prospective_flow_events WHERE specification_id=? AND market=? "
            "AND event_kind=? AND opened_at>=? LIMIT 1",
            (specification_id, market, kind, since.isoformat()),
        ).fetchone()
    return bool(row)


def _open_event(specification_id: int, market: str, kind: str, now: datetime,
                direction: str, price: float, value: float | None, features: dict[str, Any],
                horizon_seconds: int) -> int | None:
    key = _event_key(specification_id, market, kind, now)
    clean = {k: v for k, v in features.items() if v is None or isinstance(v, (str, int, float, bool))}
    with journal._connect() as conn:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO prospective_flow_events
               (created_at,specification_id,event_key,market,event_kind,opened_at,due_at,direction,
                entry_price,trigger_value,context_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (now.isoformat(), specification_id, key, market, kind, now.isoformat(),
             (now + timedelta(seconds=horizon_seconds)).isoformat(), direction, price, value,
             json.dumps(clean, sort_keys=True)),
        )
        return int(cursor.lastrowid) if cursor.rowcount else None


def observe_market(specification_id: int, market: str, now: datetime | None = None) -> int:
    init_workflow_db()
    spec = load_specification(specification_id)
    moment = now or datetime.now(timezone.utc)
    features = orderflow_features(market)
    price = features.get("orderflow_mid_price")
    history = float(features.get("orderflow_stream_history_seconds") or 0)
    age_value = features.get("orderflow_stream_age_seconds")
    age = float(age_value) if age_value is not None else math.inf
    metric = str(spec.event["metric"])
    value = features.get(metric)
    if (not features.get("orderflow_stream_connected") or price is None or value is None or
            history < float(spec.event["minimum_history_seconds"]) or age > 10):
        return 0
    value, price = float(value), float(price)
    true_now = (_comparison(value, str(spec.event["operator"]), float(spec.event["threshold"])) and
                _conditions_match(features, list(spec.event.get("arming_conditions") or [])))
    cache_key = (specification_id, market)
    was_true = _LAST_TRUE.get(cache_key, true_now)
    _LAST_TRUE[cache_key] = true_now
    created = 0
    cooldown = max(60, int(spec.event.get("cooldown_seconds", 900)))
    horizon = int(spec.outcome["horizon_seconds"])
    mode = str(spec.event.get("mode") or "threshold")
    if mode == "arm_then_confirm":
        armed = _ARMED.get(cache_key)
        within = int(spec.event["within_seconds"])
        if true_now and not was_true and not _recent_event(specification_id, market, "Baseline",
                                                            moment - timedelta(seconds=cooldown)):
            _ARMED[cache_key] = {"armed_at": moment, "expires_at": moment + timedelta(seconds=within),
                                 "arming_value": value}
            armed = _ARMED[cache_key]
            created += int(_open_event(specification_id, market, "Baseline", moment,
                                       _direction(str(spec.event["trade_direction"]), value),
                                       price, value, features, horizon) is not None)
        if armed and moment <= armed["expires_at"]:
            confirmation = dict(spec.event["confirmation"])
            confirmation_value = features.get(str(confirmation["metric"]))
            confirmed = (confirmation_value is not None and
                         _comparison(float(confirmation_value), str(confirmation["operator"]),
                                     float(confirmation["threshold"])) and
                         _conditions_match(features, list(spec.event.get("confirmation_conditions") or [])))
            if confirmed and not _recent_event(specification_id, market, "Trigger",
                                                moment - timedelta(seconds=cooldown)):
                created += int(_open_event(specification_id, market, "Trigger", moment,
                                           _direction(str(spec.event["trade_direction"]), value),
                                           price, float(confirmation_value), features, horizon) is not None)
                _ARMED.pop(cache_key, None)
        elif armed:
            _ARMED.pop(cache_key, None)
    elif true_now and not was_true and not _recent_event(specification_id, market, "Trigger",
                                                          moment - timedelta(seconds=cooldown)):
        created += int(_open_event(specification_id, market, "Trigger", moment,
                                   _direction(str(spec.event["trade_direction"]), value),
                                   price, value, features, horizon) is not None)
    # One ordinary observation per 15-minute market bucket, only while the trigger is absent.
    control_opened = moment.replace(minute=(moment.minute // 15) * 15, second=0, microsecond=0)
    sequence_active = mode == "arm_then_confirm" and armed is not None
    if not true_now and not sequence_active and not _recent_event(specification_id, market, "Control", control_opened):
        created += int(_open_event(specification_id, market, "Control", moment,
                                   _direction(str(spec.event["trade_direction"]), value),
                                   price, value, features, horizon) is not None)
    return created


def resolve_open_events(now: datetime | None = None) -> int:
    init_workflow_db()
    moment = now or datetime.now(timezone.utc)
    specifications = specifications_frame()
    active_ids = [int(row.id) for row in specifications.itertuples()
                  if row.current_state == "Prospective collection"]
    if not active_ids:
        return 0
    placeholders = ",".join("?" for _ in active_ids)
    with journal._connect() as conn:
        rows = conn.execute(
            f"""SELECT e.* FROM prospective_flow_events e
               WHERE e.specification_id IN ({placeholders})
                 AND NOT EXISTS (SELECT 1 FROM prospective_flow_event_summaries s
                                 WHERE s.event_id=e.id)
                 AND NOT EXISTS (SELECT 1 FROM prospective_flow_observations o
                                 WHERE o.event_id=e.id AND o.is_final=1)""",
            active_ids,
        ).fetchall()
    completed = 0
    feature_cache: dict[str, dict[str, Any]] = {}
    for row in rows:
        market = str(row["market"])
        due = datetime.fromisoformat(str(row['due_at']))
        if moment > due:
            _close_with_in_window_evidence(row, moment)
            completed += 1
            continue
        if market not in feature_cache:
            feature_cache[market] = orderflow_features(market)
        features = feature_cache[market]
        price = features.get("orderflow_mid_price")
        age_value = features.get("orderflow_stream_age_seconds")
        age = float(age_value) if age_value is not None else math.inf
        if price is None or not math.isfinite(float(price)) or float(price) <= 0 or age > 10:
            if moment == due:
                _close_with_in_window_evidence(row, moment)
                completed += 1
            continue
        direction = 1 if row["direction"] == "long" else -1
        return_bps = (float(price) / float(row["entry_price"]) - 1) * 10_000 * direction
        final = int(moment == due)
        with journal._connect() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO prospective_flow_observations
                   (created_at,event_id,observed_at,price,directional_return_bps,is_final,features_json)
                   VALUES (?,?,?,?,?,?,?)""",
                (moment.isoformat(), int(row["id"]), moment.isoformat(), float(price), return_bps, final, "{}"),
            )
        if final:
            _close_with_in_window_evidence(row, moment)
        completed += final
    return completed


def _close_with_in_window_evidence(event, moment):
    """Legacy observations are descriptive; a later live quote is never an exit."""
    due = datetime.fromisoformat(event['due_at'])
    opened = datetime.fromisoformat(event['opened_at'])
    with journal._connect() as conn:
        rows = conn.execute('''SELECT * FROM prospective_flow_observations WHERE event_id=?
            AND observed_at>=? AND observed_at<=? ORDER BY observed_at''',
            (event['id'],event['opened_at'],event['due_at'])).fetchall()
        times = [opened] + [datetime.fromisoformat(r['observed_at']) for r in rows]
        valid = bool(rows and (due-times[-1]).total_seconds() <= 30 and
                     all((b-a).total_seconds() <= 60 for a,b in zip(times,times[1:])))
        final = float(rows[-1]['directional_return_bps']) if valid else None
        values = [float(r['directional_return_bps']) for r in rows]
        path = [{'status':'Measured' if valid else 'Unresolved',
                 'reason':'Last in-window observation within 30 seconds, with no gap over 60 seconds.' if valid else
                 'We do not know how this event ended. Later prices cannot resolve the missing in-window path.',
                 'observations':[dict(r) for r in rows]}]
        conn.execute('''INSERT OR IGNORE INTO prospective_flow_event_summaries
            (event_id,summarized_at,observation_count,first_observed_at,last_observed_at,first_price,last_price,
             best_move_bps,worst_move_bps,final_return_bps,completed,path_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,1,?)''',
            (event['id'],moment.isoformat(),len(rows),rows[0]['observed_at'] if rows else None,
             rows[-1]['observed_at'] if rows else None,rows[0]['price'] if rows else None,rows[-1]['price'] if rows else None,
             max(values) if values else None,min(values) if values else None,final,json.dumps(path)))
        conn.execute('DELETE FROM prospective_flow_observations WHERE event_id=?',(event['id'],))


def collection_frame(specification_id: int) -> pd.DataFrame:
    init_workflow_db()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT e.id,e.opened_at,e.market,e.event_kind,e.direction,e.entry_price,e.trigger_value,
                      COALESCE(MAX(o.directional_return_bps),s.best_move_bps) AS best_move_bps,
                      COALESCE(MIN(o.directional_return_bps),s.worst_move_bps) AS worst_move_bps,
                      COALESCE(MAX(CASE WHEN o.is_final=1 THEN o.directional_return_bps END),
                               s.final_return_bps) AS final_return_bps,
                      MAX(COALESCE(o.is_final,0),COALESCE(s.completed,0)) AS completed
               FROM prospective_flow_events e
               LEFT JOIN prospective_flow_observations o ON o.event_id=e.id
               LEFT JOIN prospective_flow_event_summaries s ON s.event_id=e.id
               WHERE e.specification_id=? GROUP BY e.id ORDER BY e.id DESC""",
            conn, params=(int(specification_id),),
        )


def collection_summary(specification_id: int) -> dict[str, Any]:
    frame = collection_frame(specification_id)
    done = frame[frame.completed.eq(1)] if not frame.empty else frame
    def stats(kind: str) -> dict[str, Any]:
        sample = done[done.event_kind.eq(kind)]
        returns = pd.to_numeric(sample.final_return_bps, errors="coerce").dropna()
        days = pd.to_datetime(sample.opened_at, utc=True, errors="coerce").dt.floor("D").nunique()
        return {"events": int(len(returns)), "positive_rate": float((returns > 0).mean()) if len(returns) else None,
                "median_return_bps": float(returns.median()) if len(returns) else None,
                "market_days": int(days)}
    return {"total_events": int(len(frame)), "completed_events": int(len(done)),
            "unresolved_events": int(done.final_return_bps.isna().sum()) if len(done) else 0,
            "baseline": stats("Baseline"), "trigger": stats("Trigger"), "control": stats("Control")}


def collection_loop(default_markets: list[str], interval_seconds: int = 30) -> None:
    while True:
        if not storage_budget_available():
            time.sleep(60)
            continue
        try:
            targets = active_targets(default_markets)
            ensure_orderflow_symbols([market for _, market in targets])
            for specification_id, market in targets:
                observe_market(specification_id, market)
            resolve_open_events()
        except Exception as exc:
            print(f"[Prospective order flow] collection will retry: {exc}", flush=True)
        time.sleep(max(15, interval_seconds))
