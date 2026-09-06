"""Frozen, observation-only forward comparisons. No orders, alerts or AI calls.

Admissions, matches, input vectors and outcomes are durable append-only records.
The worker uses capture-time market data and never takes an outcome after expiry.
"""
from __future__ import annotations

import hashlib
import json
import math
import time

import numpy as np
import pandas as pd

import context_data as context
import forward_statistics as statistics
import journal
import question_workflow as research
import research_exposure

VERSION = 'behavior-forward-1'
ARCHIVE_BUDGET = 128 * 1024**2
TERMINAL = {'Completed', 'Ended early'}


def utcnow():
    return pd.Timestamp.now(tz='UTC')


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def init_db():
    research.init_db()
    research_exposure.init_db()
    with journal._connect() as conn:
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS forward_contracts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,run_id INTEGER NOT NULL,
                started_at TEXT NOT NULL,ends_at TEXT NOT NULL,
                contract_json TEXT NOT NULL,contract_hash TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES exploration_runs(id));
            CREATE TABLE IF NOT EXISTS forward_states (
                id INTEGER PRIMARY KEY,test_id INTEGER NOT NULL,created_at TEXT NOT NULL,
                state TEXT NOT NULL,reason TEXT NOT NULL,
                FOREIGN KEY(test_id) REFERENCES forward_contracts(id));
            CREATE TABLE IF NOT EXISTS forward_slots (
                id INTEGER PRIMARY KEY,test_id INTEGER NOT NULL,slot_at TEXT NOT NULL,
                week INTEGER NOT NULL,side TEXT,session INTEGER,prior_group INTEGER,
                due_at TEXT,payload_json TEXT NOT NULL,UNIQUE(test_id,slot_at),
                FOREIGN KEY(test_id) REFERENCES forward_contracts(id));
            CREATE TABLE IF NOT EXISTS forward_pairs (
                id INTEGER PRIMARY KEY,test_id INTEGER NOT NULL,created_at TEXT NOT NULL,
                condition_id INTEGER NOT NULL UNIQUE,ordinary_id INTEGER NOT NULL UNIQUE,
                FOREIGN KEY(test_id) REFERENCES forward_contracts(id),
                FOREIGN KEY(condition_id) REFERENCES forward_slots(id),
                FOREIGN KEY(ordinary_id) REFERENCES forward_slots(id));
            CREATE TABLE IF NOT EXISTS forward_outcomes (
                slot_id INTEGER PRIMARY KEY,recorded_at TEXT NOT NULL,payload_json TEXT NOT NULL,
                FOREIGN KEY(slot_id) REFERENCES forward_slots(id));
            CREATE TABLE IF NOT EXISTS forward_decisions (
                test_id INTEGER PRIMARY KEY,created_at TEXT NOT NULL,result_json TEXT NOT NULL,
                evidence_hash TEXT NOT NULL,FOREIGN KEY(test_id) REFERENCES forward_contracts(id));
            CREATE TABLE IF NOT EXISTS forward_runtime (
                test_id INTEGER PRIMARY KEY,last_tick TEXT NOT NULL,error TEXT,
                FOREIGN KEY(test_id) REFERENCES forward_contracts(id));
            CREATE INDEX IF NOT EXISTS forward_state_lookup ON forward_states(test_id,id);
            CREATE INDEX IF NOT EXISTS forward_due_lookup ON forward_slots(test_id,due_at);
            CREATE INDEX IF NOT EXISTS forward_pair_lookup ON forward_pairs(test_id);
        ''')
        for table in ('forward_contracts','forward_states','forward_slots','forward_pairs','forward_outcomes','forward_decisions'):
            for action in ('UPDATE','DELETE'):
                conn.execute(f'''CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()}
                    BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'Forward evidence is immutable'); END''')


def prepare_contract(run_id, useful_pp=.25, direction='higher', weeks=4):
    init_db()
    if not math.isfinite(float(useful_pp)) or not .001 <= float(useful_pp) <= 20:
        raise ValueError('Choose a useful difference from 0.001 to 20 percentage points.')
    if direction not in {'higher','lower'} or type(weeks) is not int or not 2 <= weeks <= 52:
        raise ValueError('Choose higher or lower price movement, and a duration of 2–52 weeks.')
    with journal._connect() as conn:
        row=conn.execute('''SELECT e.*,q.original_question FROM exploration_runs e
            JOIN research_questions q ON q.id=e.question_id WHERE e.id=?''',(int(run_id),)).fetchone()
        attempt=conn.execute('SELECT COALESCE(MAX(id),0)+1 FROM forward_contracts').fetchone()[0]
        earlier=[dict(r) for r in conn.execute('SELECT id,run_id,started_at,ends_at,contract_hash FROM forward_contracts')]
    if row is None:
        raise ValueError('Exploration not found.')
    result=json.loads(row['result_json']); plan=research.validate_plan(result['plan'])
    if plan['mode'] != 'comparison':
        raise ValueError('First explore a price comparison. A description alone does not define a forward hypothesis.')
    if hashlib.sha256(row['evidence_json'].encode()).hexdigest()!=row['input_hash']:
        raise ValueError('The saved exploration input hash does not match its evidence.')
    evidence=json.loads(row['evidence_json']); pairs=pd.DataFrame(evidence.get('pair_data',[]))
    alpha=statistics.alpha_for_attempt(attempt)
    pilot_weeks=0; sd=None; needed=None; rate=None
    pilot_values=[]; pilot_sources=[]; occupied=[]
    # Completed forward evidence remains available after raw retention expires.
    # Use compatible frozen questions only, and never count overlapping weeks twice.
    with journal._connect() as conn:
        completed=conn.execute('''SELECT c.id,c.contract_json,d.result_json,d.evidence_hash FROM forward_contracts c
            JOIN forward_decisions d ON d.test_id=c.id WHERE
            (SELECT state FROM forward_states s WHERE s.test_id=c.id ORDER BY s.id DESC LIMIT 1)='Completed'
            ORDER BY c.id''').fetchall()
    for prior in completed:
        pc=json.loads(prior['contract_json'])
        if any(pc['plan'][k]!=plan[k] for k in ('metric','market','horizon_hours','operator','threshold')):
            continue
        for week in json.loads(prior['result_json'])['weekly']:
            begin=pd.Timestamp(pc['starts_at'])+pd.Timedelta(weeks=week['week']); finish=begin+pd.Timedelta('7D')
            if any(begin<b and finish>a for a,b in occupied): continue
            occupied.append((begin,finish))
            pilot_values.append(week['difference_pp']*(1 if pc['direction']==direction else -1))
            pilot_sources.append({'test_id':prior['id'],'week':week['week'],'evidence_hash':prior['evidence_hash']})
    if len(pairs):
        groups=pairs.groupby('week').difference_pp.agg(['mean','count'])
        groups=groups[groups['count'] >= 2]
        rate=float(len(pairs)/max(1, plan['days']/7))
        # Prefer actual forward pilot blocks when available; historical exploration
        # uses a slightly different sampling scheme and is only a planning approximation.
        if not pilot_values:
            pilot_values=groups['mean'].tolist()
            pilot_sources=[{'exploration_id':int(run_id),'input_hash':row['input_hash']}]
    pilot_weeks=len(pilot_values)
    if pilot_weeks>=8 and float(np.std(pilot_values,ddof=1))>1e-12:
        sd=float(np.std(pilot_values,ddof=1))*1.5
        needed=statistics.required_weeks(sd,float(useful_pp),alpha)
    confirm=needed is not None and weeks >= needed
    metric=research.METRICS[plan['metric']]
    planning_note=('Precision estimate from pilot weekly variation with a 50% allowance. It is not guaranteed power; actual uncertainty decides the answer.' if needed else
                   'There are not eight usable pilot weeks with measurable variation. This run can estimate frequency and noise, but cannot confirm a useful difference.')
    if needed is None and pilot_weeks>=8:
        planning_note=('The desired precision needs more than 1,040 usable weeks under the pilot estimate; a confirmation at this useful difference is not practical in the supported duration.' if sd else
                       'The pilot variation is too small to estimate uncertainty responsibly. Calibration cannot be promoted from identical measured results.')
    return {
        'version':VERSION,'run_id':int(run_id),'question_id':int(row['question_id']),
        'original_question':row['original_question'],'plan':plan,'metric_definition':dict(metric),'exploration_hash':row['input_hash'],
        'interpretation':research.describe_plan(plan).replace(f"during the last {plan['days']} days",'on fresh observations after starting'),
        'kind':'Confirmation behavior test' if confirm else 'Calibration behavior test',
        'direction':direction,'useful_pp':float(useful_pp),'weeks':weeks,
        'attempt':attempt,'alpha':alpha,'family':'All crypto behavior tests in this workspace, including BTC and ETH',
        'prior_forward_attempts':earlier,'prior_exposure':research_exposure.history(),
        'planning':{'pilot_weeks':pilot_weeks,'pilot_sources':pilot_sources,'weekly_sd_with_allowance_pp':sd,
                    'estimated_pairs_per_week':rate,'required_weeks':needed,
                    'minimum_pairs':2*needed if needed else None,'minimum_days':2*needed if needed else None,
                    'target_half_width_pp':float(useful_pp)/2,
                    'explanation':planning_note},
        'event_rule':f"First captured Hyperliquid mark in each scheduled ten-minute entry window, every {plan['horizon_hours']+1} hours. Admit after the window closes and no later than 25 minutes after its start; a later worker restart records a missed slot. Reset the grid at each seven-day block and omit entries whose full outcome could cross its end. Evaluate the reviewed condition once; no first-touch claim or trading side.",
        'outcome_rule':f"100 × (last sampled mark at or before entry + {plan['horizon_hours']} hours / entry mark − 1). Final sample must be within ten minutes before expiry; never after. Reject any path gap over fifteen minutes.",
        'control_rule':'Pair with the oldest unused opposite-condition observation in the same test week, six-hour UTC session and prior-hour move group (below −0.5%, −0.5% to below +0.5%, or at least +0.5%). Freeze the pair on admission without reading either outcome. Never replace a missing pair member.',
        'independence_rule':'One market per test; entry/outcome windows do not overlap. Group pairs into non-overlapping seven-day blocks and give each usable week equal weight, requiring at least two pairs over two distinct entry days. BTC and ETH attempts share the same multiple-test allowance; they are not independent replications.',
        'decision_rule':'One final decision at the fixed end date. No early positive decision and no extension. Calibration runs always end without a confirmation claim. A confirmation requires planned weeks, pairs and days, sound data, and an uncertainty range wholly above or below the useful difference.',
        'uncertainty_rule':'Two-sided Student t interval on weekly mean paired differences, oriented toward the chosen higher/lower direction. Assumes approximately normal, independent weekly means. Also check adjacent two-week blocks; unresolved dependence blocks a confident answer. Alpha = 0.05 / (attempt × (attempt + 1)); the sum across versions stays below 5%.',
        'quality_rule':'Admission pauses when required data is absent or stale. Missing slots and outcomes remain missing. Stop after 72 hours without worker/source progress, or more than 20% missing scheduled slots after at least 24 slots. Any missing slot or unresolved admitted outcome blocks a confident final claim in this version.',
        'source_rule':f"Market source: Hyperliquid REST, actual capture timestamps, no migrated rows. Context: {metric.get('source','none')}; use only the revision already available at entry, latest measurement date, maximum age four days for ETF reports or eight days for other context. Missing values never become zero. ETF capture date is not its unverified flow trading date.",
        'evidence_rule':'Freeze normalized prior/entry/outcome inputs, source IDs and context revision metadata in the append-only 128 MiB forward archive. These are sufficient to reproduce this sampled-mark test after raw partition retention expires. Never retain entire order books for this test.',
        'scope':'Association in matched observed periods; residual market direction, volatility, reporting delays and selection may explain it. No executable orders, fees, fill assumptions, trade alerts or profitability claim.'}


def start_contract(preview):
    """Only the explicit start action calls this; never backdate the fresh period."""
    fresh=prepare_contract(preview['run_id'],preview['useful_pp'],preview['direction'],preview['weeks'])
    if encode(preview) != encode(fresh):
        raise ValueError('The draft or related research history changed. Review a fresh contract before starting.')
    now=utcnow(); start=now.ceil('h')+pd.Timedelta('2h'); end=start+pd.Timedelta(weeks=preview['weeks'])
    frozen={**fresh,'frozen_at':now.isoformat(),'starts_at':start.isoformat(),'ends_at':end.isoformat()}
    if any(pd.Timestamp(r['period_end']) >= start for r in frozen['prior_exposure']):
        raise ValueError('The proposed fresh period overlaps previously inspected data.')
    with journal._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT COALESCE(MAX(id),0)+1 FROM forward_contracts').fetchone()[0] != preview['attempt']:
            raise ValueError('Another test started. Review the updated comparison allowance first.')
        active=conn.execute('''SELECT COUNT(*) FROM forward_contracts c WHERE
            (SELECT state FROM forward_states s WHERE s.test_id=c.id ORDER BY s.id DESC LIMIT 1)
            NOT IN ('Completed','Ended early')''').fetchone()[0]
        if active >= 4:
            raise ValueError('Four tests are already running. Finish or end one before adding another.')
        test_id=conn.execute('INSERT INTO forward_contracts VALUES(NULL,?,?,?,?,?)',
            (preview['run_id'],start.isoformat(),end.isoformat(),encode(frozen),digest(frozen))).lastrowid
        conn.execute('INSERT INTO forward_states VALUES(NULL,?,?,?,?)',
                     (test_id,now.isoformat(),'Collecting','User started the reviewed frozen contract. Fresh observations begin '+start.isoformat()))
    return int(test_id)


def tests():
    init_db()
    with journal._connect() as conn:
        return [dict(r) for r in conn.execute('''SELECT c.*,
            (SELECT state FROM forward_states s WHERE s.test_id=c.id ORDER BY s.id DESC LIMIT 1) state
            FROM forward_contracts c ORDER BY id DESC''')]


def _state(conn,test_id,state,reason,now):
    latest=conn.execute('SELECT state,reason FROM forward_states WHERE test_id=? ORDER BY id DESC LIMIT 1',(test_id,)).fetchone()
    if latest and latest['state'] in TERMINAL:
        return
    if latest is None or latest['state'] != state or latest['reason'] != reason:
        conn.execute('INSERT INTO forward_states VALUES(NULL,?,?,?,?)',(test_id,now.isoformat(),state,reason))


def _path(frame,start,end):
    return frame[(frame.time >= start)&(frame.time <= end)].copy() if len(frame) else frame


def _path_ok(frame,start,end):
    if frame.empty or frame.time.min() > start or end-frame.time.max() > pd.Timedelta('10min'):
        return False
    prices=pd.to_numeric(frame.mark_price,errors='coerce')
    return bool(prices.notna().all() and np.isfinite(prices).all() and (prices>0).all() and
                not (frame.time.diff() > pd.Timedelta('15min')).any())


def _vectors(frame):
    # Compact self-contained input vectors, including all prices used to check gaps.
    columns=[c for c in ('snapshot_id','received_at','mark_price','funding_rate','spread_bps','open_interest') if c in frame]
    return research._records(frame[columns])


def _context_at(metric,market,at):
    data=research._point_in_time(metric,market,at)
    if data.empty:
        return None
    latest=data.sort_values(['observation_date','available_at','revision','id']).iloc[-1]
    limit=pd.Timedelta(days=4 if metric.get('source')=='cryptodata_etf' else 8)
    if at-pd.Timestamp(latest.available_at)>limit or (latest.date_basis=='measurement' and
            at.normalize()-pd.Timestamp(latest.observation_date,tz='UTC')>limit) or pd.isna(latest.value):
        return None
    # Retain publication and first-seen metadata as well as the feature value.
    with context.connect() as conn:
        return dict(conn.execute('SELECT * FROM context_observations WHERE id=?',(int(latest.id),)).fetchone())


def _admission(frame,slot,contract):
    plan=contract['plan']; metric=contract['metric_definition']
    entries=_path(frame,slot,slot+pd.Timedelta('10min'))
    if entries.empty:
        return {'reason':'No entry observation in the scheduled window.'}
    entry=entries.iloc[0]; at=entry.time
    before=frame[frame.time <= at-pd.Timedelta('1h')]
    if before.empty or at-pd.Timedelta('1h')-before.iloc[-1].time>pd.Timedelta('10min'):
        return {'reason':'The prior hour was missing.'}
    prior=before.iloc[-1]; path=_path(frame,prior.time,at)
    if not _path_ok(path,prior.time,at):
        return {'reason':'The prior price path was missing or invalid.'}
    prior_return=float(100*(entry.mark_price/prior.mark_price-1)); context_row=None
    if 'source' in metric:
        context_row=_context_at(metric,plan['market'],at)
        value=context_row['value'] if context_row else None
    elif plan['metric']=='price_change':
        value=prior_return
    elif plan['metric']=='oi_change':
        value=100*(entry.open_interest/prior.open_interest-1) if pd.notna(prior.open_interest) and prior.open_interest>0 and pd.notna(entry.open_interest) else None
    else:
        value=entry[metric['field']]*metric['factor']
    if value is None or not np.isfinite(value):
        return {'reason':'The condition measurement was missing or stale.'}
    condition=value>plan['threshold'] if plan['operator']=='>' else value<plan['threshold']
    return {'side':'condition' if condition else 'ordinary','entry_at':at.isoformat(),
            'entry_price':float(entry.mark_price),'due_at':(at+pd.Timedelta(hours=plan['horizon_hours'])).isoformat(),
            'value':float(value),'prior_return_pct':prior_return,'session':at.hour//6,
            'prior_group':int(np.digitize(prior_return,[-.5,.5])),
            'source':'hyperliquid','market':plan['market'],'context':context_row,'entry_inputs':_vectors(path)}


def _match(conn,slot_id,test_id,week,payload,now):
    opposite='ordinary' if payload['side']=='condition' else 'condition'
    other=conn.execute('''SELECT id FROM forward_slots s WHERE test_id=? AND week=? AND side=?
        AND session=? AND prior_group=? AND NOT EXISTS
        (SELECT 1 FROM forward_pairs p WHERE p.condition_id=s.id OR p.ordinary_id=s.id)
        ORDER BY slot_at,id LIMIT 1''',(test_id,week,opposite,payload['session'],payload['prior_group'])).fetchone()
    if other:
        event,control=(slot_id,other[0]) if payload['side']=='condition' else (other[0],slot_id)
        conn.execute('INSERT INTO forward_pairs VALUES(NULL,?,?,?,?)',(test_id,now.isoformat(),event,control))


def _resolve(conn,test_id,frame,now):
    rows=conn.execute('''SELECT * FROM forward_slots s WHERE test_id=? AND side IS NOT NULL AND due_at<=?
        AND NOT EXISTS(SELECT 1 FROM forward_outcomes o WHERE o.slot_id=s.id)''',(test_id,now.isoformat())).fetchall()
    for row in rows:
        admission=json.loads(row['payload_json']); at=pd.Timestamp(admission['entry_at']); due=pd.Timestamp(row['due_at'])
        path=_path(frame,at,due)
        if _path_ok(path,at,due):
            value=float(100*(path.iloc[-1].mark_price/admission['entry_price']-1))
            payload={'status':'Measured','return_pct':value,'outcome_at':path.iloc[-1].time.isoformat(),
                     'inputs':_vectors(path),'reason':'Last in-window sample; no path gap over fifteen minutes.'}
        else:
            payload={'status':'Unresolved','return_pct':None,'outcome_at':None,'inputs':_vectors(path),
                     'reason':'We do not know how this event ended. The in-window path was missing or invalid; later prices cannot repair it.'}
        payload['input_hash']=digest(payload['inputs'])
        conn.execute('INSERT INTO forward_outcomes VALUES(?,?,?)',(row['id'],now.isoformat(),encode(payload)))


def _evidence(conn,test_id):
    return {table:[dict(r) for r in conn.execute(query,(test_id,))] for table,query in {
        'slots':'SELECT * FROM forward_slots WHERE test_id=? ORDER BY id',
        'pairs':'SELECT * FROM forward_pairs WHERE test_id=? ORDER BY id',
        'outcomes':'SELECT o.* FROM forward_outcomes o JOIN forward_slots s ON s.id=o.slot_id WHERE s.test_id=? ORDER BY o.slot_id'}.items()}


def summarize(contract,evidence,final=False):
    slots={r['id']:r for r in evidence['slots']}
    outcomes={r['slot_id']:json.loads(r['payload_json']) for r in evidence['outcomes']}
    missing=sum(r['side'] is None for r in slots.values())
    unresolved=sum(r['status']=='Unresolved' for r in outcomes.values())
    admitted=len(slots)-missing
    pending=admitted-len(outcomes)
    pairs=[]
    for pair in evidence['pairs']:
        a=outcomes.get(pair['condition_id']); b=outcomes.get(pair['ordinary_id'])
        if a and b and a['status']==b['status']=='Measured':
            event=slots[pair['condition_id']]; control=slots[pair['ordinary_id']]
            pairs.append({'week':event['week'],'day':event['slot_at'][:10],
                          'ordinary_day':control['slot_at'][:10],
                          'condition_pct':a['return_pct'],'ordinary_pct':b['return_pct'],
                          'difference_pp':(a['return_pct']-b['return_pct'])*(1 if contract['direction']=='higher' else -1)})
    frame=pd.DataFrame(pairs); weekly=[]; days=set()
    for week in sorted({p['week'] for p in pairs}):
        sample=frame[frame.week==week]
        distinct=set(sample.day)|set(sample.ordinary_day)
        if len(sample)>=2 and len(distinct)>=2:
            weekly.append({'week':week,'pairs':len(sample),'days':len(distinct),
                           'condition_pct':float(sample.condition_pct.mean()),'ordinary_pct':float(sample.ordinary_pct.mean()),
                           'difference_pp':float(sample.difference_pp.mean())})
            days.update(distinct)
    result={'headline':'No answer yet.','reason':'Waiting for scheduled condition observations and comparable ordinary periods.',
            'stage':contract['kind'],'decision_reached':final,'interval':None,
            'difference_pp':None,'condition_pct':None,'ordinary_pct':None,'pairs':len(pairs),
            'matched_pairs':len(evidence['pairs']),'weeks':len(weekly),'days':len(days),
            'scheduled_slots':len(slots),'missing_slots':missing,'unresolved':unresolved,'pending':pending,
            'unmatched':admitted-2*len(evidence['pairs']),'weekly':weekly,
            'confidence_percent':100*(1-contract['alpha']),'useful_pp':contract['useful_pp'],
            'next_action':'Continue only under the frozen plan until '+contract['ends_at'],
            'quality_blocks':[]}
    if pairs:
        # The displayed estimand equals the one used for the interval: equal week weight.
        sample=weekly or pairs
        for column in ('difference_pp','condition_pct','ordinary_pct'):
            result[column]=float(np.mean([r[column] for r in sample]))
        result.update(headline='Too early to tell.',reason='Observed differences are descriptive while the test is running. No success decision is made from interim results.')
    if not final:
        return result
    result.update(headline='This test did not give a clear answer.',next_action='This version is finished. A follow-up needs a new frozen contract and fresh observations.')
    if contract['kind']=='Calibration behavior test':
        result['reason']='Calibration completed. Use its frequency and weekly variation to plan a later test; this run cannot confirm the relationship.'
        return result
    blocks=[]; planning=contract['planning']; needed=planning['required_weeks']
    if missing or unresolved or pending:
        blocks.append('Missing or unresolved data may select which observations survive.')
    if needed is None or len(weekly)<needed or sum(w['pairs'] for w in weekly)<planning['minimum_pairs'] or len(days)<planning['minimum_days']:
        blocks.append('The planned usable weeks, comparisons or distinct days were not reached.')
    values=[w['difference_pp'] for w in weekly]
    interval=statistics.interval(values,contract['alpha'])
    if interval is None:
        blocks.append('There are too few usable weeks or too little measurable variation to estimate uncertainty.')
    # A coarse dependence sensitivity check, not a claim to have proven independence.
    adjacent=[]
    lookup={w['week']:w['difference_pp'] for w in weekly}
    for w in range(0,contract['weeks'],2):
        if w in lookup and w+1 in lookup:
            adjacent.append((lookup[w]+lookup[w+1])/2)
    sensitivity=statistics.interval(adjacent,contract['alpha']) if len(adjacent)>=12 else None
    if len(values)>=4:
        array=np.asarray(values)
        corr=float(np.corrcoef(array[:-1],array[1:])[0,1]) if np.std(array[:-1])>1e-12 and np.std(array[1:])>1e-12 else 0
        if abs(corr)>.3 and sensitivity is None:
            blocks.append('Weekly results remain correlated; this sample cannot resolve that dependence.')
    if sensitivity and interval:
        interval=[min(interval[0],sensitivity[0]),max(interval[1],sensitivity[1])]
    result.update(interval=interval,quality_blocks=blocks)
    if blocks:
        result['reason']=' '.join(blocks)
    elif interval[0] > contract['useful_pp']:
        result.update(headline='This test supports a useful difference.',
                      reason='The final comparison range is above the useful difference chosen in advance. This applies to this sampled behavior and its statistical assumptions, not trading profitability.')
    elif interval[1] < contract['useful_pp']:
        result.update(headline='No useful difference was found in this test.',
                      reason='The final comparison range rules out the chosen useful improvement in the chosen direction. Smaller effects may remain.')
    else:
        result['reason']='The final range includes both useful and unhelpful differences. An unclear result is not evidence of no relationship.'
    return result


def _finish(conn,test_id,contract,now,reason=None):
    evidence=_evidence(conn,test_id)
    result=summarize(contract,evidence,final=True)
    if reason:
        result.update(headline='This test ended without a reliable answer.',reason=reason,
                      interval=None,next_action='Review the end reason. Ending early does not reject the relationship.')
    conn.execute('INSERT OR IGNORE INTO forward_decisions VALUES(?,?,?,?)',
                 (test_id,now.isoformat(),encode(result),digest(evidence)))
    _state(conn,test_id,'Ended early' if reason else 'Completed',reason or result['reason'],now)


def end_test(test_id,reason):
    if not reason or not reason.strip():
        raise ValueError('Record why this test is ending.')
    init_db()
    with journal._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT * FROM forward_contracts WHERE id=?',(test_id,)).fetchone()
        if not row: raise ValueError('Test not found.')
        if conn.execute('SELECT 1 FROM forward_decisions WHERE test_id=?',(test_id,)).fetchone(): return
        _finish(conn,test_id,json.loads(row['contract_json']),utcnow(),'Ended by user: '+reason.strip())


def _tick_test(row,now):
    contract=json.loads(row['contract_json']); test_id=row['id']
    if digest(contract)!=row['contract_hash'] or contract['version']!=VERSION:
        raise ValueError('Contract integrity or calculation version mismatch.')
    start=pd.Timestamp(row['started_at']); end=pd.Timestamp(row['ends_at'])
    if now<start: return
    with journal._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT 1 FROM forward_decisions WHERE test_id=?',(test_id,)).fetchone(): return
        runtime=conn.execute('SELECT * FROM forward_runtime WHERE test_id=?',(test_id,)).fetchone()
        last_progress=pd.Timestamp(runtime['last_tick']) if runtime else start
        if now-last_progress>pd.Timedelta('72h'):
            _finish(conn,test_id,contract,now,'The forward worker did not run for over 72 hours. Missed live admission cannot be reconstructed as a fresh test.')
            return
        size=conn.execute('SELECT COALESCE(SUM(LENGTH(payload_json)),0) FROM forward_slots').fetchone()[0]
        size+=conn.execute('SELECT COALESCE(SUM(LENGTH(payload_json)),0) FROM forward_outcomes').fetchone()[0]
        if size>=ARCHIVE_BUDGET-2*1024**2:
            _finish(conn,test_id,contract,now,'The compact forward archive reached its storage allowance.')
            return
        last=conn.execute('SELECT MAX(slot_at) FROM forward_slots WHERE test_id=?',(test_id,)).fetchone()[0]
        pending=conn.execute('''SELECT MIN(json_extract(s.payload_json,'$.entry_at')) FROM forward_slots s
            WHERE test_id=? AND side IS NOT NULL AND NOT EXISTS
            (SELECT 1 FROM forward_outcomes o WHERE o.slot_id=s.id)''',(test_id,)).fetchone()[0]
        read_start=min(pd.Timestamp(last) if last else start,pd.Timestamp(pending) if pending else now)-pd.Timedelta('2h')
        frame=research.local_market(contract['plan']['market'],read_start,min(now,end))
        latest_row=conn.execute("SELECT MAX(received_at) FROM canonical_market_snapshots WHERE source='hyperliquid' AND canonical_symbol=? AND migrated=0 AND received_at<=?",
                                (contract['plan']['market'],now.isoformat())).fetchone()[0]
        latest=max(start,pd.Timestamp(latest_row)) if latest_row else start
        if now-latest>pd.Timedelta('72h'):
            _finish(conn,test_id,contract,now,'The market source was missing for over 72 hours.')
            return
        cadence=pd.Timedelta(hours=contract['plan']['horizon_hours']+1)
        next_slot=pd.Timestamp(last)+cadence if last else start
        # Leave every outcome inside its seven-day block; no partial-week spillover.
        while next_slot+pd.Timedelta('10min')<=min(now,end):
            week=int((next_slot-start)//pd.Timedelta('7D'))
            week_end=start+pd.Timedelta(weeks=week+1)
            if next_slot+pd.Timedelta(hours=contract['plan']['horizon_hours'],minutes=10)>week_end:
                next_slot=start+pd.Timedelta(weeks=week+1)
                if next_slot>=end: break
                continue
            payload=_admission(frame,next_slot,contract)
            # A restarted worker may reconcile captured data only within 15 minutes
            # of the scheduled admission close. Older opportunities remain missing.
            if now-next_slot>pd.Timedelta('25min'):
                payload={'reason':'The admission window was missed by the forward worker; no retrospective entry.'}
            slot_id=conn.execute('INSERT OR IGNORE INTO forward_slots VALUES(NULL,?,?,?,?,?,?,?,?)',
                (test_id,next_slot.isoformat(),week,payload.get('side'),payload.get('session'),payload.get('prior_group'),payload.get('due_at'),encode(payload))).lastrowid
            if payload.get('side'):
                _match(conn,slot_id,test_id,week,payload,now)
            next_slot+=cadence
        _resolve(conn,test_id,frame,now)
        counts=conn.execute('SELECT COUNT(*),SUM(side IS NULL) FROM forward_slots WHERE test_id=?',(test_id,)).fetchone()
        if counts[0]>=24 and counts[1]/counts[0]>.2:
            _finish(conn,test_id,contract,now,'More than 20% of scheduled observations were missing after at least 24 opportunities.')
        elif now>=end:
            _finish(conn,test_id,contract,now)
        else:
            current=bool(latest_row) and now-pd.Timestamp(latest_row)<=pd.Timedelta('15min')
            if current and len(frame):
                metric=contract['metric_definition']
                if 'source' in metric:
                    current=_context_at(metric,contract['plan']['market'],now) is not None
            previous=conn.execute('SELECT state,created_at FROM forward_states WHERE test_id=? ORDER BY id DESC LIMIT 1',(test_id,)).fetchone()
            if not current and previous['state']=='Data interrupted' and now-pd.Timestamp(previous['created_at'])>pd.Timedelta('72h'):
                _finish(conn,test_id,contract,now,'A required source remained unavailable for over 72 hours.')
            else:
                _state(conn,test_id,'Collecting' if current else 'Data interrupted',
                       'Following the frozen schedule.' if current else 'Required observations are missing or stale. Affected admissions remain missing; the last comparison is stale.',now)
        conn.execute('INSERT OR REPLACE INTO forward_runtime VALUES(?,?,NULL)',(test_id,now.isoformat()))


def tick(now=None):
    moment=pd.Timestamp(now) if now is not None else utcnow()
    for row in tests():
        if row['state'] in TERMINAL: continue
        try:
            _tick_test(row,moment)
        except Exception as exc:
            with journal._connect() as conn:
                # Do not refresh last progress on a failed transaction.
                conn.execute('''INSERT INTO forward_runtime VALUES(?,?,?) ON CONFLICT(test_id)
                    DO UPDATE SET error=excluded.error''',(row['id'],row['started_at'],str(exc)))
                _state(conn,row['id'],'Data interrupted','Forward processing failed; no current answer is available.',moment)


def result(test_id):
    init_db()
    with journal._connect() as conn:
        row=conn.execute('SELECT * FROM forward_contracts WHERE id=?',(test_id,)).fetchone()
        if not row: raise ValueError('Test not found.')
        contract=json.loads(row['contract_json'])
        decision=conn.execute('SELECT * FROM forward_decisions WHERE test_id=?',(test_id,)).fetchone()
        state=dict(conn.execute('SELECT * FROM forward_states WHERE test_id=? ORDER BY id DESC LIMIT 1',(test_id,)).fetchone())
        runtime=conn.execute('SELECT * FROM forward_runtime WHERE test_id=?',(test_id,)).fetchone()
        evidence=_evidence(conn,test_id)
    output=json.loads(decision['result_json']) if decision else summarize(contract,evidence)
    if not decision and utcnow()>=pd.Timestamp(row['started_at']):
        stale=runtime is None or runtime['error'] or utcnow()-pd.Timestamp(runtime['last_tick'])>pd.Timedelta('5min')
        if stale or state['state']=='Data interrupted':
            output.update(headline='We cannot update the answer reliably.',reason='The forward worker or a required source is interrupted. The displayed comparison is stale.',
                          next_action='Restore collection. Missing periods stay visible; the decision date does not move.')
    return {'contract':contract,'contract_hash':row['contract_hash'],'state':state,'result':output,
            'runtime':dict(runtime) if runtime else None,'evidence':evidence,'evidence_hash':digest(evidence),
            'integrity_ok':digest(contract)==row['contract_hash'] and (decision is None or digest(evidence)==decision['evidence_hash'])}


def collection_loop():
    while True:
        try:
            tick()
        except Exception as exc:
            print(f'[Forward tests] Worker will retry: {exc}',flush=True)
        time.sleep(60)
