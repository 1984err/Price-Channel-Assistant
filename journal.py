from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "channel_edge.db"
SCREENSHOT_DIR = DATA_DIR / "screenshots"
HORIZONS = (5, 10, 20)


def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS setups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                signal_time TEXT NOT NULL,
                ticker TEXT NOT NULL,
                market TEXT NOT NULL,
                interval TEXT NOT NULL,
                line_role TEXT NOT NULL,
                line_price REAL NOT NULL,
                price REAL NOT NULL,
                atr REAL NOT NULL,
                verdict TEXT NOT NULL,
                score INTEGER NOT NULL,
                confidence INTEGER NOT NULL,
                eligible INTEGER NOT NULL,
                regime TEXT NOT NULL,
                trigger REAL,
                invalidation REAL,
                target1 REAL,
                target2 REAL,
                evidence_json TEXT NOT NULL,
                extras_json TEXT NOT NULL,
                screenshot_path TEXT,
                model_version TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS outcomes (
                setup_id INTEGER NOT NULL,
                horizon INTEGER NOT NULL,
                evaluated_at TEXT NOT NULL,
                end_price REAL NOT NULL,
                mfe_r REAL NOT NULL,
                mae_r REAL NOT NULL,
                realized_r REAL NOT NULL,
                target_hit INTEGER NOT NULL,
                stop_hit INTEGER NOT NULL,
                PRIMARY KEY (setup_id, horizon),
                FOREIGN KEY (setup_id) REFERENCES setups(id)
            );
            CREATE TABLE IF NOT EXISTS market_snapshots (
                ticker TEXT NOT NULL,
                captured_minute TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                mark_price REAL,
                open_interest REAL,
                funding_rate REAL,
                oracle_basis_bps REAL,
                spread_bps REAL,
                book_imbalance REAL,
                taker_ratio REAL,
                extras_json TEXT NOT NULL,
                PRIMARY KEY (ticker, captured_minute)
            );
            """
        )
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(setups)").fetchall()}
        migrations = {
            "lane_position": "TEXT",
            "anchor1_time": "TEXT",
            "anchor1_price": "REAL",
            "anchor2_time": "TEXT",
            "anchor2_price": "REAL",
            "opposite_offset": "REAL",
        }
        for column, kind in migrations.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE setups ADD COLUMN {column} {kind}")
        outcome_existing = {row["name"] for row in conn.execute("PRAGMA table_info(outcomes)").fetchall()}
        if "first_hit_r" not in outcome_existing:
            conn.execute("ALTER TABLE outcomes ADD COLUMN first_hit_r REAL")


def save_screenshot(content: bytes | None, suffix: str = ".png") -> str | None:
    if not content:
        return None
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(content).hexdigest()[:20]
    path = SCREENSHOT_DIR / f"{digest}{suffix.lower()}"
    if not path.exists():
        path.write_bytes(content)
    return str(path.relative_to(ROOT))


def save_setup(result: dict[str, Any], meta: dict[str, Any], screenshot_path: str | None = None) -> tuple[int, bool]:
    signal_time = pd.Timestamp(result["data"].iloc[-1].time).isoformat()
    fingerprint_text = "|".join([
        meta["ticker"].upper(), meta["interval"], signal_time, meta["line_role"],
        f"{float(meta['line_price']):.8f}", result["model_version"],
    ])
    fingerprint = hashlib.sha256(fingerprint_text.encode()).hexdigest()
    targets = result.get("targets") or []
    values = (
        fingerprint, datetime.now(timezone.utc).isoformat(), signal_time, meta["ticker"].upper(),
        meta["market"], meta["interval"], meta["line_role"], float(meta["line_price"]),
        result["price"], result["atr"], result["verdict"], result["score"], result["confidence"],
        int(result["eligible"]), result["regime"], result.get("trigger"), result.get("invalidation"),
        targets[0] if len(targets) > 0 else None, targets[1] if len(targets) > 1 else None,
        json.dumps(result["evidence"]), json.dumps(meta.get("extras", {})), screenshot_path,
        result["model_version"],
    )
    with _connect() as conn:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO setups (
                fingerprint, created_at, signal_time, ticker, market, interval, line_role, line_price,
                price, atr, verdict, score, confidence, eligible, regime, trigger, invalidation,
                target1, target2, evidence_json, extras_json, screenshot_path, model_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values,
        )
        created = cursor.rowcount == 1
        row = conn.execute("SELECT id FROM setups WHERE fingerprint=?", (fingerprint,)).fetchone()
        conn.execute(
            """UPDATE setups SET lane_position=?, anchor1_time=?, anchor1_price=?,
                      anchor2_time=?, anchor2_price=?, opposite_offset=? WHERE id=?""",
            (result.get("lane_position"), result.get("anchor1_time"), result.get("anchor1_price"),
             result.get("anchor2_time"), result.get("anchor2_price"), result.get("opposite_offset"), row["id"]),
        )
        return int(row["id"]), created


def evaluate_pending(ticker: str, interval: str, candles: pd.DataFrame) -> int:
    frame = candles.copy().sort_values("time").reset_index(drop=True)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    written = 0
    with _connect() as conn:
        setups = conn.execute(
            """SELECT * FROM setups WHERE ticker=? AND interval=? AND eligible=1
               AND verdict IN ('LONG BIAS','SHORT BIAS','BOUNCE READY','REJECTION READY')""",
            (ticker.upper(), interval),
        ).fetchall()
        for setup in setups:
            future = frame[frame.time > pd.Timestamp(setup["signal_time"])].reset_index(drop=True)
            direction = 1 if setup["verdict"] in {"LONG BIAS", "BOUNCE READY"} else -1
            risk = abs(float(setup["price"]) - float(setup["invalidation"] or setup["price"]))
            if risk <= 0:
                continue
            for horizon in HORIZONS:
                if len(future) < horizon:
                    continue
                exists = conn.execute("SELECT 1 FROM outcomes WHERE setup_id=? AND horizon=?", (setup["id"], horizon)).fetchone()
                if exists:
                    continue
                window = future.iloc[:horizon]
                entry = float(setup["price"])
                if direction == 1:
                    mfe = (float(window.high.max()) - entry) / risk
                    mae = (float(window.low.min()) - entry) / risk
                else:
                    mfe = (entry - float(window.low.min())) / risk
                    mae = (entry - float(window.high.max())) / risk
                realized = direction * (float(window.iloc[-1].close) - entry) / risk
                first_hit_r = None
                for _, candle in window.iterrows():
                    favorable = ((float(candle.high) - entry) / risk) if direction == 1 else ((entry - float(candle.low)) / risk)
                    adverse = ((float(candle.low) - entry) / risk) if direction == 1 else ((entry - float(candle.high)) / risk)
                    if adverse <= -1:
                        first_hit_r = -1.0  # Conservative when stop and target occur inside the same candle.
                        break
                    if favorable >= 1.5:
                        first_hit_r = 1.5
                        break
                conn.execute(
                    """INSERT INTO outcomes
                       (setup_id,horizon,evaluated_at,end_price,mfe_r,mae_r,realized_r,target_hit,stop_hit,first_hit_r)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (setup["id"], horizon, datetime.now(timezone.utc).isoformat(), float(window.iloc[-1].close),
                     mfe, mae, realized, int(first_hit_r == 1.5), int(first_hit_r == -1), first_hit_r),
                )
                written += 1
    return written


def comparable_stats(interval: str, line_role: str, regime: str, horizon: int = 10) -> dict[str, Any]:
    with _connect() as conn:
        row = conn.execute(
            """SELECT COUNT(*) n, AVG(COALESCE(o.first_hit_r,o.realized_r)) expected_r,
                      AVG(CASE WHEN COALESCE(o.first_hit_r,o.realized_r) > 0 THEN 1.0 ELSE 0.0 END) win_rate,
                      AVG(o.target_hit) target_rate, AVG(o.stop_hit) stop_rate
               FROM outcomes o JOIN setups s ON s.id=o.setup_id
               WHERE o.horizon=? AND s.interval=? AND s.line_role=? AND s.regime=?""",
            (horizon, interval, line_role, regime),
        ).fetchone()
    return {k: row[k] for k in row.keys()}


def journal_frame(limit: int = 500) -> pd.DataFrame:
    with _connect() as conn:
        return pd.read_sql_query(
            """SELECT s.id, s.created_at, s.ticker, s.interval, s.lane_position, s.line_price,
                      s.verdict, s.score, s.regime, s.eligible,
                      COALESCE(o.first_hit_r,o.realized_r) AS r_10, o.mfe_r AS mfe_10, o.mae_r AS mae_10
               FROM setups s LEFT JOIN outcomes o ON o.setup_id=s.id AND o.horizon=10
               ORDER BY s.id DESC LIMIT ?""", conn, params=(limit,),
        )


def record_market_snapshot(ticker: str, extras: dict[str, Any]) -> dict[str, Any]:
    """Persist public market context and return changes from the previous captured snapshot."""
    now = datetime.now(timezone.utc)
    minute = now.replace(second=0, microsecond=0).isoformat()
    enriched = dict(extras)
    with _connect() as conn:
        previous = conn.execute(
            "SELECT * FROM market_snapshots WHERE ticker=? ORDER BY captured_at DESC LIMIT 1", (ticker.upper(),)
        ).fetchone()
        conn.execute(
            """INSERT OR REPLACE INTO market_snapshots
               (ticker,captured_minute,captured_at,mark_price,open_interest,funding_rate,oracle_basis_bps,
                spread_bps,book_imbalance,taker_ratio,extras_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (ticker.upper(), minute, now.isoformat(), extras.get("mark_price"), extras.get("open_interest"),
             extras.get("funding_rate"), extras.get("oracle_basis_bps"), extras.get("spread_bps"),
             extras.get("book_imbalance"), extras.get("recent_taker_buy_sell_ratio"), json.dumps(extras)),
        )
    if previous:
        prior_oi = previous["open_interest"]
        if prior_oi and extras.get("open_interest") is not None:
            enriched["open_interest_change_pct"] = (float(extras["open_interest"]) / float(prior_oi) - 1) * 100
        prior_mark = previous["mark_price"]
        if prior_mark and extras.get("mark_price") is not None:
            enriched["mark_price_change_pct"] = (float(extras["mark_price"]) / float(prior_mark) - 1) * 100
        enriched["snapshot_comparison_time"] = previous["captured_at"]
    return enriched


init_db()
