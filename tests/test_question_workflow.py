import json

import numpy as np
import pandas as pd
import pytest

import context_data as context
import journal
import question_workflow as research


@pytest.fixture
def workspace(monkeypatch,tmp_path):
    monkeypatch.setattr(journal,'DATA_DIR',tmp_path)
    monkeypatch.setattr(journal,'DB_PATH',tmp_path/'research.db')
    research.init_db()
    context.init_db()
    return tmp_path


def plan(**kw):
    return dict({'mode':'comparison','metric':'funding','market':'BTC','horizon_hours':1,
                 'operator':'<','threshold':0.0,'days':7},**kw)


def market(hours=12):
    times=pd.date_range('2026-01-05',periods=hours*12+1,freq='5min',tz='UTC')
    return pd.DataFrame({'time':times,'received_at':times.astype(str),'snapshot_id':[f'id-{i}' for i in range(len(times))],
                         'mark_price':100+np.arange(len(times))*.01,'funding_rate':.0001,
                         'spread_bps':1.,'open_interest':1000+np.arange(len(times))})


def test_clarification_keeps_original_and_never_starts_study(workspace):
    qid=research.create_question('Does BTC rise after negative funding?')
    p,_=research.suggest_plan(qid)
    assert p['metric']=='funding' and p['operator']=='<' and p['mode']=='comparison'
    research.add_message(qid,'user','Use ETH over 24 hours instead')
    p,_=research.suggest_plan(qid)
    assert p['market']=='ETH' and p['horizon_hours']==24
    assert research.questions().iloc[0].original_question=='Does BTC rise after negative funding?'
    with journal._connect() as conn:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='study_specifications'").fetchone()


def test_first_touch_cannot_be_converted_into_a_different_event(workspace):
    qid=research.create_question('Does a first touch of Keltner followed by negative funding recover?')
    p,notes=research.suggest_plan(qid,reviewer=lambda _:json.dumps({'plan':plan(),'clarifications':[]}))
    assert p is None and any('will not be replaced' in n for n in notes)


def test_ai_unknown_fields_do_not_become_executable(workspace):
    qid=research.create_question('What happens after funding changes?')
    with pytest.raises(ValueError,match='converted safely'):
        research.suggest_plan(qid,reviewer=lambda _:json.dumps({'plan':{**plan(),'sql':'DROP TABLE x'},'clarifications':[]}))
    assert len(research.history(qid))==1


def test_outcomes_never_bridge_outages_or_extend_beyond_tolerance(workspace):
    frame=market()
    complete,excluded=research.candidates(frame,plan(),frame.time.max())
    assert len(complete)>5
    broken=frame.drop(frame.index[30:42])
    data,_=research.candidates(broken,plan(),frame.time.max())
    for row in data.itertuples():
        assert not (pd.Timestamp(row.time)<frame.iloc[30].time and pd.Timestamp(row.end)>frame.iloc[41].time)
    assert all(pd.Timestamp(r.end)-pd.Timestamp(r.time)>=pd.Timedelta('1h') for r in data.itertuples())
    assert all(pd.Timestamp(r.end)-pd.Timestamp(r.time)<=pd.Timedelta('70min') for r in data.itertuples())
    assert all(pd.Timestamp(complete.iloc[i].time)>=pd.Timestamp(complete.iloc[i-1].end) for i in range(1,len(complete)))


def test_snapshot_changes_do_not_require_a_future_price(workspace):
    frame=market()
    data,excluded=research.candidates(frame,plan(metric='oi_change'),frame.time.max(),with_outcome=False)
    assert data.iloc[-1].time==frame.iloc[-1].time.isoformat()
    assert excluded['missing_outcome_or_path']==0


def test_context_join_uses_event_time_revisions_and_never_backdates(workspace):
    frame=market(18)
    row={'series':'US_2Y','date':'2026-01-02','value':4.,'unit':'percent per year','url':'https://example.org'}
    context.store_rows('treasury',[row],'2026-01-05T05:00:00Z')
    context.store_rows('treasury',[dict(row,value=5.)],'2026-01-05T10:00:00Z')
    data,_=research.candidates(frame,plan(metric='us_2y'),frame.time.max())
    assert pd.to_datetime(data.time,utc=True).min()>=pd.Timestamp('2026-01-05T05:00:00Z')
    assert set(data.loc[pd.to_datetime(data.time,utc=True)<pd.Timestamp('2026-01-05T10:00:00Z'),'value'])=={4.}
    assert set(data.loc[pd.to_datetime(data.time,utc=True)>=pd.Timestamp('2026-01-05T10:00:00Z'),'value'])=={5.}


def test_late_old_date_revision_does_not_replace_latest_day_and_missing_does_not_fill(workspace):
    frame=market(18)
    row={'series':'US_2Y','date':'2026-01-02','value':4.,'unit':'percent per year','url':'https://example.org'}
    context.store_rows('treasury',[row,dict(row,date='2026-01-03',value=5.)],'2026-01-05T02:00:00Z')
    context.store_rows('treasury',[dict(row,value=8.)],'2026-01-05T06:00:00Z')
    context.store_rows('treasury',[dict(row,date='2026-01-03',value=None)],'2026-01-05T10:00:00Z')
    data,_=research.candidates(frame,plan(metric='us_2y'),frame.time.max())
    assert set(data.value)=={5.}
    assert pd.to_datetime(data.time,utc=True).max()<pd.Timestamp('2026-01-05T10:00:00Z')


def test_matching_does_not_use_outcomes_or_reuse_controls(workspace):
    data=pd.DataFrame([{'time':f'2026-01-0{d}T0{h}:00:00+00:00','value':v,'return_pct':r,
                         'week':'2026-01-05','session':0,'prior_group':1}
                       for d,h,v,r in [(5,1,-1,1),(5,3,-1,2),(6,1,1,-8),(6,3,1,50)]])
    result=research.compare(data,plan())
    changed=research.compare(data.assign(return_pct=[1,2,100,-500]),plan())
    assert [r['control_time'] for r in result['pair_data']]==[r['control_time'] for r in changed['pair_data']]
    assert len({r['control_time'] for r in result['pair_data']})==2
    assert result['uncertainty'] is None
    assert result['stage']=='Exploration only'


def test_exploration_snapshot_and_outline_are_durable_without_activation(workspace):
    context.store_rows('cryptodata_etf',[{'series':'BTC.latest_report_usd','date':'2026-01-05','value':100,
        'unit':'USD','quality':'trading date unverified','date_basis':'capture','url':'https://example.org'}],'2026-01-05T10:00:00Z')
    qid=research.create_question('What is the latest BTC ETF report?')
    draft=research.save_draft(qid,plan(mode='snapshot',metric='etf'))
    run,result=research.run_exploration(draft,'2026-01-05T12:00:00Z')
    assert result['latest_value']==100 and result['date_basis']=='capture'
    assert any('do not sum' in s for s in result['limitations'])
    assert research.runs(qid)[0]['input_hash']
    outline=research.prepare_forward_outline(run)
    assert 'not collecting' in outline['status']
    assert outline==research.prepare_forward_outline(run)
    with journal._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM exploration_exposure').fetchone()[0]==1
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='study_specifications'").fetchone()
    earlier=research.run_exploration(draft,'2026-01-05T09:00:00Z')[1]
    assert earlier['latest_value'] is None


def test_comparison_missing_data_is_not_zero(workspace,monkeypatch):
    qid=research.create_question('Does negative funding precede a rise?')
    draft=research.save_draft(qid,plan())
    monkeypatch.setattr(research,'local_market',lambda *args:pd.DataFrame())
    _,result=research.run_exploration(draft,'2026-01-05T12:00:00Z')
    assert result['difference_pp'] is None and result['pairs']==0
