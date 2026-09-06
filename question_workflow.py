"""Question-scoped exploration. No study activation, trading, or implicit AI calls."""
from datetime import datetime, timezone
import hashlib
import json
import re

import numpy as np
import pandas as pd

import context_data as context
import journal

VERSION = 1
METRICS = {
    'funding': {'label': 'Hyperliquid funding rate', 'unit': 'percent per funding interval', 'field': 'funding_rate', 'factor': 100},
    'spread': {'label': 'Hyperliquid bid–ask spread', 'unit': 'basis points', 'field': 'spread_bps', 'factor': 1},
    'oi_change': {'label': 'Change in open interest over the previous hour', 'unit': 'percent', 'field': 'open_interest', 'factor': 1},
    'price_change': {'label': 'Price change over the previous hour', 'unit': 'percent', 'field': 'mark_price', 'factor': 1},
    'stablecoins': {'label': 'Total USD stablecoin supply', 'unit': 'USD nominal supply', 'source': 'stablecoins', 'series': 'USD_STABLECOINS'},
    'usdt': {'label': 'USDT supply', 'unit': 'tokens', 'source': 'stablecoins', 'series': 'USDT'},
    'usdc': {'label': 'USDC supply', 'unit': 'tokens', 'source': 'stablecoins', 'series': 'USDC'},
    'us_2y': {'label': 'U.S. Treasury 2-year yield', 'unit': 'percent per year', 'source': 'treasury', 'series': 'US_2Y'},
    'us_10y': {'label': 'U.S. Treasury 10-year yield', 'unit': 'percent per year', 'source': 'treasury', 'series': 'US_10Y'},
    'effr': {'label': 'Effective federal funds rate', 'unit': 'percent per year', 'source': 'effr', 'series': 'EFFR'},
    'etf': {'label': 'Latest ETF net-flow report available when captured', 'unit': 'USD', 'source': 'cryptodata_etf', 'series': '{market}.latest_report_usd'},
    'btc_vol': {'label': 'BTC realized volatility over 30 days', 'unit': 'annualized percent', 'source': 'cryptodata_volatility', 'series': 'BTC.realized_30d'},
    'btc_implied': {'label': 'BTC options-implied volatility over 30 days', 'unit': 'annualized percent', 'source': 'cryptodata_volatility', 'series': 'BTC.implied_30d'},
    'market_vol': {'label': 'Market realized volatility over 30 days', 'unit': 'annualized percent', 'source': 'cryptodata_volatility', 'series': 'MARKET.realized_30d'},
}


def stamp():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, sort_keys=True, default=str, allow_nan=False)


def init_db():
    journal.init_db()
    with journal._connect() as conn:
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS research_questions (
                id INTEGER PRIMARY KEY,created_at TEXT NOT NULL,original_question TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS research_question_messages (
                id INTEGER PRIMARY KEY,question_id INTEGER NOT NULL,created_at TEXT NOT NULL,
                role TEXT NOT NULL,body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS research_question_drafts (
                id INTEGER PRIMARY KEY,question_id INTEGER NOT NULL,created_at TEXT NOT NULL,
                plan_json TEXT NOT NULL,origin TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS exploration_runs (
                id INTEGER PRIMARY KEY,question_id INTEGER NOT NULL,draft_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,as_of TEXT NOT NULL,version INTEGER NOT NULL,
                result_json TEXT NOT NULL,evidence_json TEXT NOT NULL,input_hash TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS exploration_exposure (
                run_id INTEGER PRIMARY KEY,question_id INTEGER NOT NULL,market TEXT NOT NULL,
                source TEXT NOT NULL,period_start TEXT NOT NULL,period_end TEXT NOT NULL,
                reason TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS research_forward_outlines (
                id INTEGER PRIMARY KEY,question_id INTEGER NOT NULL,run_id INTEGER NOT NULL UNIQUE,
                created_at TEXT NOT NULL,outline_json TEXT NOT NULL);
        ''')


def create_question(text):
    if not 5 <= len(text.strip()) <= 4000:
        raise ValueError('Please describe one question in 5–4,000 characters.')
    init_db()
    with journal._connect() as conn:
        qid = conn.execute('INSERT INTO research_questions VALUES (NULL,?,?)', (stamp(), text.strip())).lastrowid
        conn.execute('INSERT INTO research_question_messages VALUES (NULL,?,?,?,?)', (qid, stamp(), 'user', text.strip()))
    return qid


def add_message(qid, role, body):
    if role not in {'user', 'assistant'} or not 1 <= len(body.strip()) <= 6000:
        raise ValueError('Invalid question message')
    init_db()
    with journal._connect() as conn:
        if not conn.execute('SELECT 1 FROM research_questions WHERE id=?', (qid,)).fetchone():
            raise ValueError('Question not found')
        conn.execute('INSERT INTO research_question_messages VALUES (NULL,?,?,?,?)', (qid, stamp(), role, body.strip()))


def questions():
    init_db()
    with journal._connect() as conn:
        return pd.read_sql_query('SELECT * FROM research_questions ORDER BY id DESC LIMIT 100', conn)


def history(qid):
    init_db()
    with journal._connect() as conn:
        return [dict(r) for r in conn.execute('SELECT role,body FROM research_question_messages WHERE question_id=? ORDER BY id', (qid,))]


def validate_plan(plan):
    if not isinstance(plan, dict):
        raise ValueError('The interpretation must be a structured plan.')
    allowed = {'mode', 'metric', 'market', 'horizon_hours', 'operator', 'threshold', 'days'}
    if set(plan) != allowed:
        raise ValueError('The interpretation has missing or unsupported choices. Review it before running.')
    if plan['mode'] not in {'snapshot', 'comparison'} or plan['metric'] not in METRICS:
        raise ValueError('Choose a supported measurement and exploration type.')
    if plan['market'] not in {'BTC', 'ETH'}:
        raise ValueError('This exploration currently supports BTC and ETH separately.')
    if plan['horizon_hours'] not in {1,4,24} or plan['days'] not in {7,30,60,90}:
        raise ValueError('Choose a supported horizon and period.')
    if plan['operator'] not in {'>', '<'} or isinstance(plan['threshold'], bool):
        raise ValueError('Use a fixed above/below threshold.')
    if not isinstance(plan['threshold'], (float,int)) or not np.isfinite(plan['threshold']):
        raise ValueError('The threshold must be a finite number.')
    return dict(plan)


def suggest_plan(qid, reviewer=None):
    messages = history(qid)
    if not messages:
        raise ValueError('Question not found')
    user_text = ' '.join(m['body'] for m in messages if m['role'] == 'user')
    plan = {'mode': 'snapshot', 'metric': 'funding', 'market': 'BTC', 'horizon_hours': 4,
            'operator': '>', 'threshold': 0.0, 'days': 30}
    notes = []
    if reviewer is not None:
        payload = {'conversation': messages[-12:], 'allowed_metrics': METRICS, 'plan_schema_example': plan,
                   'supported_modes': ['snapshot','comparison'], 'markets': ['BTC','ETH'],
                   'horizons_hours': [1,4,24], 'period_days': [7,30,60,90]}
        raw = reviewer(payload)
        try:
            answer = json.loads(raw.strip().removeprefix('```json').removeprefix('```').removesuffix('```').strip())
            plan = validate_plan(answer['plan']) if answer.get('plan') is not None else None
            notes = answer.get('clarifications', [])
            if not isinstance(notes,list) or any(not isinstance(n,str) for n in notes) or len(notes)>2:
                raise ValueError('Invalid clarification format')
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError('The AI response could not be converted safely. Use the visible choices or clarify your question.') from exc
    else:
        text = user_text.lower()
        matches = []
        patterns = {'funding': r'funding', 'spread': r'spread', 'oi_change': r'open interest|\boi\b',
                    'price_change': r'price (?:drop|fall|rise|change)|selloff', 'etf': r'\betf',
                    'usdt': r'\busdt\b', 'usdc': r'\busdc\b', 'us_2y': r'2.year|two.year',
                    'us_10y': r'10.year|ten.year', 'effr': r'federal funds|\beffr\b',
                    'btc_implied': r'implied volatility', 'btc_vol': r'\bbtc.*volatility|bitcoin.*volatility',
                    'market_vol': r'market volatility', 'stablecoins': r'stablecoin'}
        for metric, pattern in patterns.items():
            if re.search(pattern,text): matches.append(metric)
        if 'btc_implied' in matches and 'btc_vol' in matches: matches.remove('btc_vol')
        if any(k in matches for k in ('usdt','usdc')) and 'stablecoins' in matches: matches.remove('stablecoins')
        if len(matches) != 1:
            plan = None
            notes = ['Which single measurement should we explore first?', 'Do you want its recent history, or the price move after a specific condition?']
        else:
            plan['metric'] = matches[0]
            markets = re.findall(r'\b(BTC|ETH|bitcoin|ethereum|ether)\b', user_text, re.I)
            if markets: plan['market'] = 'ETH' if markets[-1].lower() in {'eth','ethereum','ether'} else 'BTC'
            if re.search(r'after|when|predict|follow|recover|rebound',text): plan['mode']='comparison'
            if re.search(r'negative|below|fall|drop',text): plan['operator']='<'
            horizon = re.findall(r'\b(1|4|24)\s*(?:h\b|hour)',text)
            if horizon: plan['horizon_hours']=int(horizon[-1])
            notes = ['Review the suggested measurement, market, threshold and horizon below. They are editable defaults, not an approved test.']
    if re.search(r'keltner|bollinger|vwap|first (?:live )?(?:contact|touch)|absorption|exhaustion', user_text, re.I):
        plan = None
        notes = ['This question needs an explicit event detector; the current exploration cannot measure that exact event.',
                 'A first-touch event will not be replaced with a candle close or a sampled price move. The question remains saved for a separate definition.']
    explanation = '\n'.join(notes)
    if plan: explanation += '\nSuggested interpretation: ' + describe_plan(plan)
    add_message(qid, 'assistant', explanation or 'Review the interpretation below.')
    return plan, notes


def describe_plan(plan):
    p = validate_plan(plan)
    metric = METRICS[p['metric']]
    if p['mode']=='snapshot':
        return f"Show {metric['label']} ({p['market']} where applicable) over the last {p['days']} days."
    relation = 'above' if p['operator']=='>' else 'below'
    return (f"For {p['market']}, compare the next {p['horizon_hours']}-hour sampled-price change when "
            f"{metric['label']} is {relation} {p['threshold']:g} {metric['unit']}, versus observations "
            f"not meeting that condition, during the last {p['days']} days.")


def save_draft(qid, plan, origin='User reviewed choices'):
    p = validate_plan(plan)
    init_db()
    with journal._connect() as conn:
        if not conn.execute('SELECT 1 FROM research_questions WHERE id=?',(qid,)).fetchone(): raise ValueError('Question not found')
        return conn.execute('INSERT INTO research_question_drafts VALUES (NULL,?,?,?,?)', (qid, stamp(), encode(p), origin)).lastrowid


def local_market(market, start, end):
    with journal._connect() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='canonical_market_snapshots'").fetchone():
            return pd.DataFrame()
        frame = pd.read_sql_query('''SELECT snapshot_id,received_at,mark_price,funding_rate,spread_bps,open_interest
            FROM canonical_market_snapshots WHERE source='hyperliquid' AND canonical_symbol=? AND migrated=0
            AND received_at>=? AND received_at<=? ORDER BY received_at''', conn, params=(market,start.isoformat(),end.isoformat()))
    if not frame.empty:
        frame['time'] = pd.to_datetime(frame.received_at,utc=True)
        frame = frame.drop_duplicates('time',keep='last')
    return frame


def coverage(plan, as_of=None):
    p=validate_plan(plan); end=pd.Timestamp(context.utc(as_of)); start=end-pd.Timedelta(days=p['days'])
    metric=METRICS[p['metric']]
    frame=local_market(p['market'],start,end)
    result={'market_rows':len(frame), 'market_from':str(frame.time.min()) if len(frame) else None,
            'market_through':str(frame.time.max()) if len(frame) else None, 'as_of':end.isoformat()}
    if 'source' in metric:
        data=context.observations(metric['source'],end)
        data=data[data.series==metric['series'].format(market=p['market'])]
        result.update(context_rows=len(data),context_from=data.observation_date.min() if len(data) else None,
                      first_capture=data.first_seen_at.min() if len(data) else None)
    return result


def _records(frame):
    return json.loads(frame.to_json(orient='records',date_format='iso'))


def context_series(metric, market, as_of):
    data=context.observations(metric['source'],as_of)
    return data[data.series==metric['series'].format(market=market)].copy()


def _point_in_time(metric, market, as_of):
    # Keep every revision for event-time joins, not just today's final history.
    context.init_db()
    with context.connect() as conn:
        return pd.read_sql_query('''SELECT id,observation_date,value,available_at,revision,quality,date_basis
            FROM context_observations WHERE source=? AND series=? AND available_at<=?
            ORDER BY available_at,id''',conn,params=(metric['source'],metric['series'].format(market=market),as_of.isoformat()))


def candidates(frame, plan, as_of, with_outcome=True):
    """Sample one opportunity per hour; reject missing paths, never bridge outages."""
    excluded={'missing_price_or_feature':0,'missing_prior_hour':0,'missing_outcome_or_path':0,'overlap':0}
    if frame.empty: return pd.DataFrame(),excluded
    metric=METRICS[plan['metric']]; horizon=pd.Timedelta(hours=plan['horizon_hours'])
    frame=frame.sort_values('time').reset_index(drop=True)
    times=frame.time.astype('datetime64[ns, UTC]').astype('int64').to_numpy(); hour=pd.Timedelta('1h').value
    prices=pd.to_numeric(frame.mark_price,errors='coerce').to_numpy()
    valid_price=np.isfinite(prices)&(prices>0)
    bad_edge=np.r_[0,np.diff(times)>pd.Timedelta('15min').value]
    bad_prefix=np.cumsum(bad_edge)
    context_rows=_point_in_time(metric,plan['market'],as_of) if 'source' in metric else pd.DataFrame()
    context_groups=[]
    if len(context_rows):
        # Applying old-date revisions must not replace a more recent observation date.
        context_groups=[(pd.Timestamp(t).value,g) for t,g in context_rows.groupby('available_at',sort=True)]
    latest_by_date={}; cg=0; output=[]; last_end=-1
    indices=frame.groupby(frame.time.dt.floor('h'),sort=True).head(1).index
    for i in indices:
        t=times[i]
        if t<last_end: excluded['overlap']+=1; continue
        before=np.searchsorted(times,t-hour,side='right')-1
        after=np.searchsorted(times,t+horizon.value,side='left') if with_outcome else i
        if before<0 or t-hour-times[before]>pd.Timedelta('10min').value or bad_prefix[i]!=bad_prefix[before]:
            excluded['missing_prior_hour']+=1; continue
        if with_outcome and (after>=len(frame) or times[after]-(t+horizon.value)>pd.Timedelta('10min').value or bad_prefix[after]!=bad_prefix[i]):
            excluded['missing_outcome_or_path']+=1; continue
        if not valid_price[[before,i,after]].all(): excluded['missing_price_or_feature']+=1; continue
        prior=100*(prices[i]/prices[before]-1); context_id=None
        if 'source' in metric:
            while cg<len(context_groups) and context_groups[cg][0]<=t:
                for r in context_groups[cg][1].itertuples(): latest_by_date[r.observation_date]=r
                cg+=1
            r=latest_by_date[max(latest_by_date)] if latest_by_date else None
            max_age=pd.Timedelta(days=4 if plan['metric']=='etf' else 8)
            observed=pd.Timestamp(t,tz='UTC')
            fresh = r and observed-pd.Timestamp(r.available_at)<=max_age
            if fresh and r.date_basis=='measurement':
                fresh = observed.normalize()-pd.Timestamp(r.observation_date,tz='UTC')<=max_age
            value=r.value if fresh else None
            context_id=int(r.id) if r else None
        elif plan['metric']=='price_change': value=prior
        elif plan['metric']=='oi_change':
            previous=frame.iloc[before].open_interest; current=frame.iloc[i].open_interest
            value=100*(current/previous-1) if pd.notna(previous) and previous>0 and pd.notna(current) else None
        else: value=frame.iloc[i][metric['field']]*metric['factor'] if pd.notna(frame.iloc[i][metric['field']]) else None
        if value is None or not np.isfinite(value): excluded['missing_price_or_feature']+=1; continue
        time=frame.iloc[i].time
        output.append({'time':time.isoformat(),'end':frame.iloc[after].time.isoformat(),'value':float(value),
                       'return_pct':float(100*(prices[after]/prices[i]-1)), 'prior_return_pct':float(prior),
                       'session':time.hour//6,'prior_group':int(np.digitize(prior,[-.5,.5])),
                       'week':(time.normalize()-pd.Timedelta(days=time.weekday())).isoformat(),
                       'snapshot_id':frame.iloc[i].snapshot_id,'outcome_id':frame.iloc[after].snapshot_id,
                       'prior_id':frame.iloc[before].snapshot_id,'context_id':context_id})
        last_end=times[after] if with_outcome else t+hour
    return pd.DataFrame(output),excluded


def compare(data, plan):
    base={'stage':'Exploration only','answer':'The available data cannot answer this comparison yet.',
          'pairs':0,'difference_pp':None,'uncertainty':None,'pair_data':[]}
    if data.empty: return base
    condition=data.value>plan['threshold'] if plan['operator']=='>' else data.value<plan['threshold']
    events=data[condition]; controls=data[~condition]; used=set(); pairs=[]
    for event in events.itertuples():
        pool=controls[(controls.week==event.week)&(controls.session==event.session)&(controls.prior_group==event.prior_group)]
        pool=pool[~pool.index.isin(used)]
        if pool.empty: continue
        chosen=(pd.to_datetime(pool.time,utc=True)-pd.Timestamp(event.time)).abs().idxmin()
        control=pool.loc[chosen]; used.add(chosen)
        pairs.append({'event_time':event.time,'control_time':control.time,'week':event.week,
                      'event_return_pct':event.return_pct,'control_return_pct':float(control.return_pct),
                      'difference_pp':float(event.return_pct-control.return_pct)})
    base.update(events=int(condition.sum()),ordinary=int((~condition).sum()),unmatched_events=len(events)-len(pairs))
    if not pairs: return base
    pairs=pd.DataFrame(pairs); difference=float(pairs.difference_pp.mean())
    weeks=pairs.groupby('week').difference_pp.agg(['sum','count'])
    interval=None
    if len(weeks)>=8:
        rng=np.random.default_rng(1741); draws=rng.integers(0,len(weeks),size=(2000,len(weeks)))
        boot=weeks['sum'].to_numpy()[draws].sum(axis=1)/weeks['count'].to_numpy()[draws].sum(axis=1)
        interval=[float(v) for v in np.quantile(boot,[.025,.975])]
    base.update(answer='Too little evidence to judge this relationship.' if len(pairs)<5 or len(weeks)<2 else
                'This is a descriptive difference in the explored sample; it does not establish a reliable effect.',
                pairs=len(pairs),difference_pp=difference,event_mean_pct=float(pairs.event_return_pct.mean()),
                control_mean_pct=float(pairs.control_return_pct.mean()),weeks=len(weeks),
                uncertainty=interval,pair_data=_records(pairs),
                uncertainty_note='Exploratory 95% week-resampling range; not a confirmation threshold.' if interval else
                    'Too few calendar weeks to estimate uncertainty responsibly (at least eight required by this display).')
    return base


def run_exploration(draft_id, as_of=None):
    init_db(); end=pd.Timestamp(context.utc(as_of))
    if end>pd.Timestamp.now(tz='UTC'): raise ValueError('Cannot explore future data')
    with journal._connect() as conn:
        draft=conn.execute('SELECT * FROM research_question_drafts WHERE id=?',(draft_id,)).fetchone()
    if not draft: raise ValueError('Draft not found')
    plan=validate_plan(json.loads(draft['plan_json'])); metric=METRICS[plan['metric']]
    start=end-pd.Timedelta(days=plan['days']); evidence={}; result={}
    if plan['mode']=='snapshot' and 'source' in metric:
        data=context_series(metric,plan['market'],end)
        data=data[data.observation_date>=start.date().isoformat()]
        data=data.sort_values('observation_date')
        columns=['id','observation_date','value','unit','quality','available_at','date_basis','provider_at','source_url']
        evidence={'observations':_records(data[columns])}
        result={'stage':'Exploration only','answer':'Recent observations are available; this is a description, not evidence of a predictive effect.' if len(data) else 'No observations are available for this period.',
                'observations':len(data),'missing_values':int(data.value.isna().sum()),
                'latest_value':float(data.iloc[-1].value) if len(data) and pd.notna(data.iloc[-1].value) else None,
                'latest_date':str(data.iloc[-1].observation_date) if len(data) else None,
                'date_basis':str(data.iloc[-1].date_basis) if len(data) else None,
                'series':metric['series'].format(market=plan['market'])}
    else:
        frame=local_market(plan['market'],start-pd.Timedelta('2h'),end)
        if plan['mode']=='comparison':
            data,excluded=candidates(frame,plan,end)
            if len(data): data=data[pd.to_datetime(data.time,utc=True)>=start].reset_index(drop=True)
            result=compare(data,plan); result['excluded']=excluded
            evidence={'candidates':_records(data),'pair_data':result.pop('pair_data')}
        else:
            # The same feature construction, without requiring a future outcome,
            # is provided by the direct snapshot summary below.
            data=frame[frame.time>=start].copy() if len(frame) else frame
            if len(data):
                if plan['metric'] in {'oi_change','price_change'}:
                    data,excluded=candidates(frame,{**plan,'horizon_hours':1},end,with_outcome=False)
                    if len(data): data=data[pd.to_datetime(data.time,utc=True)>=start]
                    result['exclusions']=excluded
                    result['snapshot_note']='Hourly changes require a prior-hour sample within ten minutes and no intervening gap over fifteen minutes.'
                else:
                    data=data.groupby(data.time.dt.floor('h')).head(1)
                    data=data[['time','snapshot_id',metric['field']]].rename(columns={metric['field']:'value'})
                    data['value']=data.value*metric['factor']
            evidence={'observations':_records(data)}
            usable=pd.to_numeric(data.value,errors='coerce').dropna() if len(data) else pd.Series(dtype=float)
            result.update(stage='Exploration only',answer='Observed values describe this sample; they do not establish predictive value.' if len(usable) else 'No usable observations are available.',
                          observations=len(data),missing_values=len(data)-len(usable),latest_value=float(usable.iloc[-1]) if len(usable) else None)
    if plan['mode']=='snapshot' and plan['metric']!='etf' and len(data)>1 and result.get('latest_value') is not None:
        values=data.dropna(subset=['value'])
        if len(values)>1:
            first,last=values.iloc[0],values.iloc[-1]
            date_field='observation_date' if 'observation_date' in values else 'time'
            result['period_change']={'from':str(first[date_field]),'to':str(last[date_field]),
                                     'absolute':float(last.value-first.value),
                                     'percent':float(100*(last.value/first.value-1)) if first.value>0 else None}
    result.update(plan=plan,interpretation=describe_plan(plan),unit=metric['unit'],as_of=end.isoformat(),
                  limitations=['The same period has now been explored and is not untouched confirmation.',
                               'Prices are sampled Hyperliquid marks, not executed trades; fees and fills are not modeled.'],
                  alternative='General market direction, volatility and reporting delays may explain the relationship.')
    if plan['mode']=='comparison':
        result['comparison_rule']='One unused ordinary observation from the same calendar week, six-hour UTC session and prior-hour price-move group; nearest in time, never chosen by its outcome.'
        result['limitations'] += ['Candidate horizons do not overlap. Missing paths with a gap over 15 minutes are excluded; selective missingness can still bias the sample.',
                                  'Outcome price is the first sample at or after the horizon, at most ten minutes later. Matching is descriptive and does not establish causation.']
    if plan['metric']=='etf': result['limitations'].append('These are latest-report snapshots by capture date. The flow trading date is unverified; do not sum snapshots or infer zero flow from an unchanged value.')
    inputs=encode(evidence); digest=hashlib.sha256(inputs.encode()).hexdigest()
    if len(inputs.encode())>4*1024**2: raise ValueError('Exploration is too large to retain compactly. Choose a shorter period.')
    with journal._connect() as conn:
        size=conn.execute('SELECT COALESCE(SUM(LENGTH(evidence_json)+LENGTH(result_json)),0) FROM exploration_runs').fetchone()[0]
        if size+len(inputs.encode())>256*1024**2: raise ValueError('Exploration archive reached its 256 MiB budget.')
        run=conn.execute('INSERT INTO exploration_runs VALUES (NULL,?,?,?,?,?,?,?,?)',
                         (draft['question_id'],draft_id,stamp(),end.isoformat(),VERSION,encode(result),inputs,digest)).lastrowid
        conn.execute('INSERT INTO exploration_exposure VALUES (?,?,?,?,?,?,?)',
                     (run,draft['question_id'],plan['market'],metric.get('source','hyperliquid'),start.isoformat(),end.isoformat(),'Explored; not untouched confirmation'))
    return run,result


def runs(qid):
    init_db()
    with journal._connect() as conn:
        return [dict(r) for r in conn.execute('SELECT * FROM exploration_runs WHERE question_id=? ORDER BY id DESC',(qid,))]


def prepare_forward_outline(run_id):
    init_db()
    with journal._connect() as conn:
        run=conn.execute('SELECT * FROM exploration_runs WHERE id=?',(run_id,)).fetchone()
        if not run: raise ValueError('Exploration not found')
        result=json.loads(run['result_json'])
        original=conn.execute('SELECT original_question FROM research_questions WHERE id=?',(run['question_id'],)).fetchone()[0]
        outline={'status':'Draft only — not collecting', 'original_question':original,'candidate':result['plan'],
                 'evidence_kind':'Behavior question; no trading claim', 'explored_through':run['as_of'],
                 'related_runs':[r[0] for r in conn.execute('SELECT id FROM exploration_runs WHERE question_id=?',(run['question_id'],))],
                 'must_define_before_start':['Exact event and outcome timing', 'Control sampling and independence',
                    'Useful difference, sample plan and decision date', 'Missingness and source-date rules',
                    'Evidence pins and exposure checks across related questions'],
                 'next_step':'Open Forward Tests, review the contract and explicitly start it; this outline cannot activate a study.'}
        conn.execute('INSERT OR IGNORE INTO research_forward_outlines VALUES (NULL,?,?,?,?)',
                     (run['question_id'],run_id,stamp(),encode(outline)))
        return json.loads(conn.execute('SELECT outline_json FROM research_forward_outlines WHERE run_id=?',(run_id,)).fetchone()[0])
