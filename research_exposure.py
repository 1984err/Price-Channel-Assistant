"""Shared record of data inspected by question and legacy historical workflows."""
from __future__ import annotations

import json
import pandas as pd
import journal


def init_db():
    journal.init_db()
    with journal._connect() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS research_data_exposure (
            id INTEGER PRIMARY KEY,created_at TEXT NOT NULL,market TEXT NOT NULL,
            period_start TEXT NOT NULL,period_end TEXT NOT NULL,origin TEXT NOT NULL,reference TEXT NOT NULL)''')


def record(markets, start, end, origin, reference):
    init_db()
    with journal._connect() as conn:
        conn.executemany('INSERT INTO research_data_exposure VALUES(NULL,?,?,?,?,?,?)',
                         [(pd.Timestamp.now(tz='UTC').isoformat(), m, str(start), str(end), origin, str(reference)) for m in markets])


def history():
    init_db()
    with journal._connect() as conn:
        rows = [dict(r) for r in conn.execute('SELECT * FROM research_data_exposure')]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'exploration_exposure' in tables:
            rows += [dict(r) | {'origin':'Question exploration','reference':str(r['run_id'])}
                     for r in conn.execute('SELECT * FROM exploration_exposure')]
        if 'experiment_ledger' in tables:
            for row in conn.execute('''SELECT e.id,e.created_at,e.result_json,s.specification_json
                    FROM experiment_ledger e JOIN study_specifications s ON s.id=e.specification_id'''):
                result=json.loads(row['result_json']); spec=json.loads(row['specification_json'])
                period=(result.get('data_readiness') or {}).get('period') or {}
                if period.get('start') and period.get('end'):
                    rows += [dict(market=m,period_start=period['start'],period_end=period['end'],
                                  origin='Historical research',reference=str(row['id'])) for m in spec['markets']]
    return rows


def overlaps(markets, start, end):
    # Treat BTC and ETH as a related research population, even under a new question.
    def related(m):
        return m in markets or m == 'ALL_ELIGIBLE' or 'ALL_ELIGIBLE' in markets or (
            m in {'BTC','ETH'} and bool({'BTC','ETH'}.intersection(markets)))
    return [r for r in history() if related(r['market']) and
            pd.Timestamp(r['period_start']) <= pd.Timestamp(end) and pd.Timestamp(r['period_end']) >= pd.Timestamp(start)]
