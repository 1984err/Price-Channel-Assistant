import copy
import json
import sqlite3

import numpy as np
import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import context_data as context
import forward_statistics as stats
import forward_tests as forward
import journal
import question_workflow as research
import research_exposure


@pytest.fixture
def workspace(monkeypatch,tmp_path):
    monkeypatch.setattr(journal,'DATA_DIR',tmp_path)
    monkeypatch.setattr(journal,'DB_PATH',tmp_path/'forward.db')
    monkeypatch.setattr(forward,'utcnow',lambda:pd.Timestamp('2026-01-05T10:00:00Z'))
    forward.init_db()
    with journal._connect() as conn:
        conn.execute('''CREATE TABLE canonical_market_snapshots (
            snapshot_id TEXT PRIMARY KEY,received_at TEXT,mark_price REAL,funding_rate REAL,
            spread_bps REAL,open_interest REAL,source TEXT,canonical_symbol TEXT,migrated INTEGER)''')
    return tmp_path


def exploration():
    qid=research.create_question('Does BTC rise after negative funding?')
    plan={'mode':'comparison','metric':'funding','market':'BTC','horizon_hours':1,
          'operator':'<','threshold':0.,'days':7}
    draft=research.save_draft(qid,plan)
    run,_=research.run_exploration(draft,as_of='2026-01-05T09:00:00Z')
    return run


def market(end='2026-01-06T12:00:00Z'):
    times=pd.date_range('2026-01-05T10:00:00Z',end,freq='5min')
    with journal._connect() as conn:
        conn.executemany('INSERT INTO canonical_market_snapshots VALUES(?,?,?,?,?,?,?,?,0)',
            [(f's-{i}',t.isoformat(),100+i*.01,-.0001 if t.hour==12 else .0001,1.,1000.,'hyperliquid','BTC') for i,t in enumerate(times)])


def start():
    preview=forward.prepare_contract(exploration())
    test_id=forward.start_contract(preview)
    return test_id


def test_contract_immutable_fresh_and_family_cannot_reset(workspace):
    run=exploration(); preview=forward.prepare_contract(run)
    bad=copy.deepcopy(preview); bad['outcome_rule']='Use later prices'
    with pytest.raises(ValueError,match='changed'):
        forward.start_contract(bad)
    test_id=forward.start_contract(preview)
    stored=forward.result(test_id)
    assert stored['contract']['starts_at']=='2026-01-05T12:00:00+00:00'
    assert stored['contract']['kind']=='Calibration behavior test'
    assert stored['contract']['prior_exposure']
    with pytest.raises(sqlite3.IntegrityError,match='immutable'),journal._connect() as conn:
        conn.execute("UPDATE forward_contracts SET ends_at='2099' WHERE id=?",(test_id,))
    with pytest.raises(ValueError,match='changed'):
        forward.start_contract(preview)
    second=forward.prepare_contract(exploration())
    assert second['attempt']==2 and second['alpha']<preview['alpha']
    assert sum(stats.alpha_for_attempt(i) for i in range(1,10000))<.05


def test_worker_pairs_without_reuse_and_outcomes_stay_inside_expiry(workspace):
    test_id=start(); market()
    for at in ('12:10','13:10','14:10','15:10'):
        forward.tick('2026-01-05T'+at+':00Z')
    result=forward.result(test_id)
    assert result['runtime']['error'] is None
    assert len(result['evidence']['pairs'])==1
    assert result['result']['pairs']==1
    assert result['result']['interval'] is None
    assert result['result']['headline']=='Too early to tell.'
    slots={r['id']:r for r in result['evidence']['slots']}
    for row in result['evidence']['outcomes']:
        outcome=json.loads(row['payload_json'])
        assert outcome['status']=='Measured'
        assert pd.Timestamp(outcome['outcome_at'])<=pd.Timestamp(slots[row['slot_id']]['due_at'])
        assert stats.interval([1.]*20,.05) is None
    forward.tick('2026-01-05T15:10:00Z')
    assert forward.result(test_id)['evidence_hash']==result['evidence_hash']
    # Raw retention cannot erase the inputs used by this result.
    with journal._connect() as conn: conn.execute('DELETE FROM canonical_market_snapshots')
    retained=forward.result(test_id)
    assert retained['evidence_hash']==result['evidence_hash'] and retained['integrity_ok']


def test_expiry_across_outage_cannot_be_repaired_by_later_price(workspace):
    test_id=start(); market()
    with journal._connect() as conn:
        conn.execute("DELETE FROM canonical_market_snapshots WHERE received_at>='2026-01-05T12:40:00+00:00' AND received_at<='2026-01-05T13:00:00+00:00'")
        conn.execute("UPDATE canonical_market_snapshots SET mark_price=10000 WHERE received_at>'2026-01-05T13:00:00+00:00'")
    forward.tick('2026-01-05T12:10:00Z')
    forward.tick('2026-01-05T13:10:00Z')
    result=forward.result(test_id)
    assert result['result']['unresolved']==1
    outcome=json.loads(result['evidence']['outcomes'][0]['payload_json'])
    assert outcome['return_pct'] is None and outcome['outcome_at'] is None
    forward.tick('2026-01-05T13:20:00Z')
    assert forward.result(test_id)['evidence']['outcomes']==result['evidence']['outcomes']


def test_restart_does_not_create_retrospective_entries_or_move_deadline(workspace):
    test_id=start(); market()
    deadline=forward.result(test_id)['contract']['ends_at']
    forward.tick('2026-01-05T12:10:00Z')
    forward.tick('2026-01-05T16:10:00Z')
    result=forward.result(test_id)
    assert result['result']['missing_slots']==1
    missed=[s for s in result['evidence']['slots'] if s['side'] is None][0]
    assert 'no retrospective entry' in json.loads(missed['payload_json'])['reason']
    assert result['contract']['ends_at']==deadline
    forward.tick('2026-01-09T17:00:00Z')
    assert forward.result(test_id)['state']['state']=='Ended early'


def test_interruption_is_visible_and_quality_stop_does_not_reject_idea(workspace,monkeypatch):
    test_id=start()
    now=pd.Timestamp('2026-01-05T12:10:00Z')
    forward.tick(now)
    monkeypatch.setattr(forward,'utcnow',lambda:now)
    assert forward.result(test_id)['result']['headline']=='We cannot update the answer reliably.'
    for at in pd.date_range(now+pd.Timedelta('2h'),periods=23,freq='2h'):
        forward.tick(at)
    result=forward.result(test_id)
    assert result['state']['state']=='Ended early'
    assert '20%' in result['result']['reason']
    assert result['result']['difference_pp'] is None


def test_end_reason_is_terminal_no_scientific_rejection(workspace):
    test_id=start(); market()
    forward.tick('2026-01-05T12:10:00Z')
    forward.end_test(test_id,'Question is no longer a priority')
    before=forward.result(test_id)
    forward.tick('2026-01-05T16:10:00Z')
    after=forward.result(test_id)
    assert before==after
    assert 'ended without a reliable answer' in after['result']['headline']
    assert 'priority' in after['result']['reason']
    assert after['result']['pending']==1


def sample_contract_and_evidence(workspace,mean=1.,kind='Confirmation behavior test'):
    c=forward.prepare_contract(exploration())
    c.update(kind=kind,weeks=24,ends_at='2026-07-01T00:00:00+00:00')
    c['planning'].update(required_weeks=12,minimum_pairs=24,minimum_days=24)
    rng=np.random.default_rng(1841)
    evidence={'slots':[],'outcomes':[],'pairs':[]}
    for week in range(24):
        variation=float(rng.normal(0,.08))
        for pair in range(2):
            event=week*4+pair*2+1; ordinary=event+1
            when=pd.Timestamp('2026-01-05T12:00:00Z')+pd.Timedelta(weeks=week,days=pair)
            for slot,side,value in ((event,'condition',mean+variation),(ordinary,'ordinary',0.)):
                evidence['slots'].append({'id':slot,'week':week,'slot_at':when.isoformat(),'side':side})
                evidence['outcomes'].append({'slot_id':slot,'payload_json':json.dumps({'status':'Measured','return_pct':value})})
            evidence['pairs'].append({'condition_id':event,'ordinary_id':ordinary})
    return c,evidence


def test_final_decision_distinguishes_useful_small_and_unclear(workspace):
    c,e=sample_contract_and_evidence(workspace)
    assert forward.summarize(c,e)['interval'] is None
    assert forward.summarize(c,e,True)['headline']=='This test supports a useful difference.'
    c,e=sample_contract_and_evidence(workspace,mean=0.)
    assert forward.summarize(c,e,True)['headline']=='No useful difference was found in this test.'
    c,e=sample_contract_and_evidence(workspace,mean=.25)
    assert forward.summarize(c,e,True)['headline']=='This test did not give a clear answer.'
    c,e=sample_contract_and_evidence(workspace,kind='Calibration behavior test')
    assert forward.summarize(c,e,True)['headline']=='This test did not give a clear answer.'
    assert 'Calibration completed' in forward.summarize(c,e,True)['reason']


def test_missingness_and_evidence_requirements_override_positive_effect(workspace):
    c,e=sample_contract_and_evidence(workspace)
    e['slots'].append({'id':1000,'side':None})
    result=forward.summarize(c,e,True)
    assert result['headline']=='This test did not give a clear answer.'
    assert 'Missing' in result['reason']
    c,e=sample_contract_and_evidence(workspace)
    c['planning']['required_weeks']=30
    assert 'not reached' in forward.summarize(c,e,True)['reason']


def test_planning_uses_pilot_variation_useful_difference_and_family_penalty(workspace):
    run=exploration()
    pairs=[{'week':str(w),'difference_pp':float(v)} for w,v in enumerate([-.2,.1,.3,-.1,.2,0.,-.3,.15]) for _ in range(3)]
    with journal._connect() as conn:
        inputs=forward.encode({'pair_data':pairs})
        import hashlib
        conn.execute('UPDATE exploration_runs SET evidence_json=?,input_hash=? WHERE id=?',(inputs,hashlib.sha256(inputs.encode()).hexdigest(),run))
    p=forward.prepare_contract(run,useful_pp=1.,weeks=52)
    assert p['planning']['pilot_weeks']==8 and p['kind']=='Confirmation behavior test'
    small=forward.prepare_contract(run,useful_pp=.1,weeks=52)
    assert small['planning']['required_weeks']>p['planning']['required_weeks']
    assert stats.required_weeks(.4,.25,.005)>stats.required_weeks(.4,.25,.05)
    # A known t interval checks the library calculation and the weekly mean scale.
    values=np.arange(1,13,dtype=float)
    low,high=stats.interval(values,.05)
    assert low==pytest.approx(4.20915,abs=.0001)
    assert high==pytest.approx(8.79085,abs=.0001)


def test_context_entry_uses_captured_revision_and_missing_does_not_fill(workspace):
    metric=research.METRICS['us_2y']
    row={'series':'US_2Y','date':'2026-01-05','value':4.,'unit':'percent per year','url':'https://example.org'}
    context.store_rows('treasury',[row],'2026-01-05T11:00:00Z')
    context.store_rows('treasury',[dict(row,value=5.)],'2026-01-05T13:00:00Z')
    context.store_rows('treasury',[dict(row,value=None)],'2026-01-05T14:00:00Z')
    value=forward._context_at(metric,'BTC',pd.Timestamp('2026-01-05T12:00:00Z'))
    assert value['value']==4. and value['first_seen_at']
    assert forward._context_at(metric,'BTC',pd.Timestamp('2026-01-05T14:00:00Z')) is None


def test_exposure_crosses_question_names_markets_and_legacy_paths(workspace):
    exploration()
    overlap=research_exposure.overlaps(['ETH'],'2026-01-01T00:00:00Z','2026-01-05T08:00:00Z')
    assert overlap and overlap[0]['origin']=='Question exploration'
    research_exposure.record(['BTC'],'2026-01-10T00:00:00Z','2026-01-11T00:00:00Z','Historical research','test')
    assert research_exposure.overlaps(['BTC'],'2026-01-10T12:00:00Z','2026-01-10T14:00:00Z')
    assert not research_exposure.overlaps(['BTC'],'2026-02-01T00:00:00Z','2026-02-02T00:00:00Z')


def test_forward_ui_requires_review_and_explicit_start_then_end(workspace,monkeypatch):
    exploration()
    monkeypatch.setattr(st,'page_link',lambda *args,**kwargs:None)
    app=AppTest.from_file('../pages/Forward_Tests.py').run(timeout=30)
    assert not app.exception and forward.tests()==[]
    def click(label):
        next(b for b in app.button if b.label==label).click().run(timeout=30)
        assert not app.exception
    click('Review the proposed contract')
    assert forward.tests()==[]
    assert any('will not declare' in w.value for w in app.warning)
    click('Freeze this contract and start the test')
    assert len(forward.tests())==1
    assert any('No answer yet' in h.value for h in app.subheader)
    app.text_input[0].set_value('No longer a priority')
    click('End test and save the reason')
    assert forward.tests()[0]['state']=='Ended early'
    click('Review the proposed contract')
    click('Freeze this contract and start the test')
    assert len(forward.tests())==2


def test_complete_calibration_stops_once_and_can_plan_a_fresh_followup(workspace):
    preview=forward.prepare_contract(exploration(),weeks=2)
    test_id=forward.start_contract(preview)
    market(end='2026-01-19T12:00:00Z')
    for at in pd.date_range('2026-01-05T12:10:00Z','2026-01-19T12:10:00Z',freq='2h'):
        forward.tick(at)
    completed=forward.result(test_id)
    assert completed['runtime']['error'] is None
    assert completed['state']['state']=='Completed'
    assert completed['result']['missing_slots']==0
    assert completed['result']['unresolved']==0
    assert completed['result']['weeks']==2
    assert completed['result']['interval'] is None
    assert 'Calibration completed' in completed['result']['reason']
    followup=forward.prepare_contract(preview['run_id'])
    assert followup['planning']['pilot_weeks']==2
    assert {r['test_id'] for r in followup['planning']['pilot_sources']}=={test_id}
    forward.tick('2026-02-01T12:00:00Z')
    assert forward.result(test_id)==completed


def test_whole_app_question_to_completed_calibration_and_library(workspace,monkeypatch):
    import research_library as library
    import research_service
    import hermes_adapter
    monkeypatch.setattr(research_service,'service_status',lambda:{'running':False,'healthy':False})
    monkeypatch.setattr(hermes_adapter,'configured',lambda:False)
    original_run=research.run_exploration
    monkeypatch.setattr(research,'run_exploration',lambda draft:original_run(draft,as_of='2026-01-05T10:00:00Z'))
    app=AppTest.from_file('../app.py').run(timeout=30)
    def click(label):
        next(b for b in app.button if b.label==label).click().run(timeout=30)
        assert not app.exception
    app.text_area[0].set_value('Does BTC rise 1 hour after negative funding?')
    click('Clarify my question')
    click('Run this exploration')
    assert len(research.runs(1))==1 and forward.tests()==[]
    click('Prepare a forward-test outline')
    assert forward.tests()==[]
    app.switch_page('pages/Forward_Tests.py').run(timeout=30)
    next(n for n in app.number_input if n.label=='Maximum duration in weeks').set_value(2)
    click('Review the proposed contract')
    assert forward.tests()==[]
    click('Freeze this contract and start the test')
    assert any('first entry window closes' in i.value for i in app.info)
    assert any('will not calculate a confirmation verdict' in m.value for m in app.markdown)
    assert [m.value for m in app.metric[:2]]==['No result','No result']
    test_id=forward.tests()[0]['id']
    market(end='2026-01-19T12:00:00Z')
    for at in pd.date_range('2026-01-05T12:10:00Z','2026-01-19T12:10:00Z',freq='2h'):
        forward.tick(at)
    completed=forward.result(test_id)
    app.run(timeout=30)
    assert not app.exception and completed['state']['state']=='Completed'
    assert any('did not give a clear answer' in h.value for h in app.subheader)
    assert not any('first entry window closes' in i.value for i in app.info)
    app.session_state['library_open']=f'forward:{test_id}'
    app.switch_page('pages/Research_Library.py').run(timeout=30)
    assert not app.exception
    assert library.detail(f'forward:{test_id}')['evidence']==completed
    click('Open the forward-test results')
    assert app.title[0].value=='Forward Tests'
    assert forward.result(test_id)==completed
