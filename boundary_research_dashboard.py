from __future__ import annotations

import json
from typing import Any

import pandas as pd

import journal
from focused_channels import STUDY_VERSION, init_focused_db, live_channels


FEATURE_LABELS = {
    "of_30s_sell_share": "30-second selling pressure",
    "of_30s_taker_imbalance": "30-second aggressive-order balance",
    "of_30s_trade_price_change_bps": "30-second price response",
    "of_30s_bid_depth_25bps_change_pct": "nearby bid-liquidity change",
    "of_120s_sell_share": "2-minute selling pressure",
    "of_120s_taker_imbalance": "2-minute aggressive-order balance",
    "of_120s_trade_price_change_bps": "2-minute price response",
    "of_120s_bid_depth_25bps_change_pct": "2-minute bid-liquidity change",
    "spread_bps": "spread at contact",
    "book_imbalance": "book imbalance at contact",
    "open_interest": "Hyperliquid open interest",
    "coinalyze_oi_change_pct": "cross-exchange open-interest change",
    "coinalyze_taker_buy_share": "cross-exchange taker-buy share",
    "coinalyze_long_liquidations_usd": "long liquidations",
}


def research_cases() -> pd.DataFrame:
    init_focused_db()
    with journal._connect() as conn:
        cases = pd.read_sql_query(
            """SELECT c.id,c.ticker,c.contact_at,c.quality,c.touches,c.metadata_json,
                      r.status,r.result,r.max_inward_atr,r.max_outward_atr
               FROM lower_channel_candidates c LEFT JOIN lower_channel_results r ON r.candidate_id=c.id
               WHERE c.study_version=? AND c.contact_at IS NOT NULL""", conn, params=(STUDY_VERSION,))
        observations = pd.read_sql_query(
            """SELECT o.candidate_id,o.captured_at,o.context_json FROM lower_channel_observations o
               JOIN lower_channel_candidates c ON c.id=o.candidate_id
               WHERE c.study_version=? AND c.contact_at IS NOT NULL AND o.captured_at>=c.contact_at
               ORDER BY o.candidate_id,o.captured_at""", conn, params=(STUDY_VERSION,))
    if cases.empty:
        return cases
    first = observations.drop_duplicates("candidate_id", keep="first") if not observations.empty else observations
    contexts = []
    for row in first.itertuples():
        try:
            contexts.append({"id": int(row.candidate_id), "contact_observation_at": row.captured_at,
                             **json.loads(row.context_json or "{}")})
        except (json.JSONDecodeError, TypeError):
            contexts.append({"id": int(row.candidate_id)})
    if contexts:
        cases = cases.merge(pd.DataFrame(contexts), on="id", how="left")
    cases["respected"] = cases.result.astype(str).str.startswith("Moved at least")
    cases["failed"] = cases.result.astype(str).eq("Accepted below the boundary")
    cases["orderflow_complete"] = pd.to_numeric(
        cases.get("orderflow_stream_history_seconds"), errors="coerce"
    ).fillna(0).ge(120)
    if "contact_observation_at" in cases:
        latency = (
            pd.to_datetime(cases.contact_observation_at, utc=True, errors="coerce")
            - pd.to_datetime(cases.contact_at, utc=True, errors="coerce")
        ).dt.total_seconds()
        # A stream captured long after contact cannot explain the contact.
        cases["orderflow_complete"] &= latency.between(0, 120, inclusive="both")
    return cases


def study_summary(cases: pd.DataFrame | None = None) -> dict[str, int]:
    cases = research_cases() if cases is None else cases
    complete = cases[cases.status.eq("Complete")] if not cases.empty else cases
    return {
        "contacts": len(cases), "completed": len(complete),
        "recoveries": int(complete.respected.sum()) if not complete.empty else 0,
        "failures": int(complete.failed.sum()) if not complete.empty else 0,
        "unresolved": int((~complete.respected & ~complete.failed).sum()) if not complete.empty else 0,
        "completed_orderflow": int(complete.orderflow_complete.sum()) if not complete.empty else 0,
        "markets": int(complete.ticker.nunique()) if not complete.empty else 0,
        "days": int(pd.to_datetime(complete.contact_at, utc=True, errors="coerce").dt.date.nunique()) if not complete.empty else 0,
    }


def condition_map(cases: pd.DataFrame | None = None) -> pd.DataFrame:
    cases = research_cases() if cases is None else cases
    complete = cases[cases.status.eq("Complete") & cases.orderflow_complete].copy() if not cases.empty else cases
    definitions = [
        ("Selling absorbed at the boundary",
         lambda f: _numeric(f, "of_30s_sell_share").ge(.60)
         & _numeric(f, "of_30s_trade_price_change_bps").gt(-2)
         & _numeric(f, "of_30s_bid_depth_25bps_change_pct").ge(0)),
        ("Selling moved through weakening bids",
         lambda f: _numeric(f, "of_30s_sell_share").ge(.60)
         & _numeric(f, "of_30s_trade_price_change_bps").le(-2)
         & _numeric(f, "of_30s_bid_depth_25bps_change_pct").lt(0)),
        ("Buying pressure appeared at contact",
         lambda f: _numeric(f, "of_30s_taker_imbalance").ge(.20)),
        ("Bid liquidity replenished over two minutes",
         lambda f: _numeric(f, "of_120s_bid_depth_25bps_change_pct").gt(10)),
    ]
    rows = []
    for name, selector in definitions:
        selected = complete[selector(complete)] if not complete.empty else complete
        n = len(selected)
        rate = float(selected.respected.mean()) if n else None
        if n < 10:
            status = "Collecting"
        elif rate is not None and (rate >= .65 or rate <= .35):
            status = "Early separation"
        else:
            status = "No clear separation"
        rows.append({"Condition being mapped": name, "Completed cases": n,
                     "Recovery rate": rate, "Status": status})
    return pd.DataFrame(rows)


def _numeric(frame: pd.DataFrame, key: str) -> pd.Series:
    if key not in frame:
        return pd.Series(float("nan"), index=frame.index, dtype=float)
    return pd.to_numeric(frame[key], errors="coerce")


def strongest_differences(cases: pd.DataFrame | None = None) -> pd.DataFrame:
    cases = research_cases() if cases is None else cases
    complete = cases[cases.status.eq("Complete") & cases.orderflow_complete].copy() if not cases.empty else cases
    if complete.empty or complete.respected.sum() < 5 or complete.failed.sum() < 5:
        return pd.DataFrame()
    rows = []
    for feature, label in FEATURE_LABELS.items():
        if feature not in complete:
            continue
        values = pd.to_numeric(complete[feature], errors="coerce")
        winners = values[complete.respected].dropna()
        losers = values[complete.failed].dropna()
        if len(winners) < 5 or len(losers) < 5:
            continue
        scale = max(float(values.quantile(.75) - values.quantile(.25)), 1e-12)
        difference = (float(winners.median()) - float(losers.median())) / scale
        rows.append({"Measurement": label, "Recovery median": float(winners.median()),
                     "Failure median": float(losers.median()), "Separation": abs(difference),
                     "Observed more during": "Recoveries" if difference > 0 else "Failures"})
    return pd.DataFrame(rows).sort_values("Separation", ascending=False).head(6) if rows else pd.DataFrame()


def live_situations() -> pd.DataFrame:
    live = live_channels()
    if live.empty:
        return pd.DataFrame()
    live = live[live.phase.isin(["Approaching", "At boundary", "Waiting for confirmation"])].copy()
    rows = []
    for row in live.itertuples():
        try:
            context = json.loads(row.metadata_json or "{}")
        except (json.JSONDecodeError, TypeError):
            context = {}
        sell = context.get("of_30s_sell_share")
        price = context.get("of_30s_trade_price_change_bps")
        bids = context.get("of_30s_bid_depth_25bps_change_pct")
        if sell is None or price is None or bids is None:
            state = "Order flow warming up"
        elif float(sell) >= .60 and float(price) > -2 and float(bids) >= 0:
            state = "Possible selling absorption"
        elif float(sell) >= .60 and float(price) <= -2 and float(bids) < 0:
            state = "Selling moving through bids"
        else:
            state = "Mixed order flow"
        rows.append({"Market": row.ticker,
                     "Location": "At lower boundary" if float(row.distance_atr) <= .20 else "Approaching lower boundary",
                     "Order-flow state": state,
                     "30s selling": None if sell is None else float(sell),
                     "30s price response": None if price is None else float(price),
                     "Bid-liquidity change": None if bids is None else float(bids)})
    return pd.DataFrame(rows)


def recent_completed_cases(limit: int = 12, cases: pd.DataFrame | None = None) -> pd.DataFrame:
    cases = research_cases() if cases is None else cases
    if cases.empty:
        return cases
    complete = cases[cases.status.eq("Complete")].sort_values("contact_at", ascending=False).head(limit)
    return complete
