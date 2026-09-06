"""Library over existing evidence; no raw copies or study activation."""
import json
import journal
import question_workflow as research
import forward_tests as forward
from quant_workflow import init_workflow_db
from study_registry import init_db as init_registry


def init_db():
    forward.init_db(); init_workflow_db(); init_registry()
    with journal._connect() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS research_question_links (
            question_id INTEGER PRIMARY KEY,parent_key TEXT NOT NULL,created_at TEXT NOT NULL,
            FOREIGN KEY(question_id) REFERENCES research_questions(id))''')


def entries():
    init_db(); output=[]
    with journal._connect() as conn:
        for q in conn.execute('SELECT * FROM research_questions ORDER BY id DESC'):
            run=conn.execute('SELECT result_json,created_at FROM exploration_runs WHERE question_id=? ORDER BY id DESC LIMIT 1',(q['id'],)).fetchone()
            result=json.loads(run['result_json']) if run else None
            answer=result['answer'] if result else 'This question has not been explored yet.'
            if result and result['plan']['mode']=='comparison' and result.get('pairs',0)<5:
                answer='Too little evidence to judge this relationship.'
            output.append(dict(key=f"question:{q['id']}",title=q['original_question'],kind='Exploration',
                state='Explored' if run else 'Question saved',date=run['created_at'] if run else q['created_at'],
                answer=answer,reason='Descriptive observations; not untouched confirmation.',question=q['original_question']))
        for c in conn.execute('SELECT * FROM forward_contracts ORDER BY id DESC'):
            contract=json.loads(c['contract_json'])
            state=conn.execute('SELECT * FROM forward_states WHERE test_id=? ORDER BY id DESC LIMIT 1',(c['id'],)).fetchone()
            output.append(dict(key=f"forward:{c['id']}",title=contract['original_question'],kind=contract['kind'],
                state=state['state'],date=state['created_at'],answer='Open this test to read its current evidence and decision.',
                reason=state['reason'],question=contract['original_question']))
        for r in conn.execute('SELECT * FROM research_study_registry ORDER BY created_at DESC'):
            output.append(dict(key='builtin:'+r['study_key'],title=r['name'],kind='Archived study' if r['status']=='Retired' else 'Legacy registered study',state=r['status'],
                date=r['updated_at'],answer='Ended with exploratory evidence; no forward confirmation claim.' if r['status']=='Retired' else 'Legacy observations; not a Phase 5 forward result.',
                reason=r['notes'],question=r['thesis']))
        for r in conn.execute('SELECT * FROM study_specifications ORDER BY id DESC'):
            spec=json.loads(r['specification_json'])
            state=conn.execute('SELECT * FROM study_state_events WHERE specification_id=? ORDER BY id DESC LIMIT 1',(r['id'],)).fetchone()
            output.append(dict(key=f"legacy:{r['id']}",title=spec['name'],kind='Legacy frozen study',
                state=state['state'] if state else 'Frozen',date=state['created_at'] if state else r['created_at'],
                answer='Older study evidence requires its original limitations; it is not a Phase 5 forward result.',
                reason=state['reason'] if state else 'No lifecycle decision recorded.',question=spec['thesis']))
        for r in conn.execute('SELECT * FROM research_thesis_proposals ORDER BY id DESC'):
            output.append(dict(key=f"proposal:{r['id']}",title=r['study_name'] or r['thesis'],kind='Unfrozen idea',
                state=r['status'],date=r['created_at'],answer='An AI-reviewed proposal, not a tested finding.',
                reason=r['decision'],question=r['thesis']))
    return sorted(output,key=lambda r:r['date'],reverse=True)


def detail(key):
    record=next((r for r in entries() if r['key']==key),None)
    if not record: raise ValueError('Library record not found.')
    kind,identifier=key.split(':',1)
    if kind=='forward': return dict(record=record,evidence=forward.result(int(identifier)))
    with journal._connect() as conn:
        def rows(query,args=()): return [dict(r) for r in conn.execute(query,args)]
        tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if kind=='question':
            evidence={'history':research.history(int(identifier)),'runs':research.runs(int(identifier)),
                      'parent':rows('SELECT * FROM research_question_links WHERE question_id=?',(identifier,)),
                      'forward_tests':rows('''SELECT c.id,c.started_at,c.ends_at FROM forward_contracts c JOIN exploration_runs e
                          ON e.id=c.run_id WHERE e.question_id=?''',(identifier,))}
        elif kind=='legacy':
            evidence={'specification':rows('SELECT * FROM study_specifications WHERE id=?',(identifier,)),
                'lifecycle':rows('SELECT * FROM study_state_events WHERE specification_id=? ORDER BY id',(identifier,)),
                'experiments':rows('SELECT * FROM experiment_ledger WHERE specification_id=? ORDER BY id',(identifier,)),
                'orderflow_summary':rows('''SELECT e.event_kind,COUNT(*) observations,SUM(s.completed) ended,
                    COUNT(s.final_return_bps) measured_outcomes FROM prospective_flow_events e
                    LEFT JOIN prospective_flow_event_summaries s ON s.event_id=e.id WHERE e.specification_id=? GROUP BY e.event_kind''',(identifier,)),
                'paper_records':rows('SELECT * FROM live_validation_events WHERE specification_id=? ORDER BY id',(identifier,))}
        elif kind=='proposal':
            evidence={'proposal':rows('SELECT * FROM research_thesis_proposals WHERE id=?',(identifier,))}
        else:
            tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if identifier=='vwap-return-zone':
                evidence={'events_by_status':rows('SELECT status,result,COUNT(*) observations FROM vwap_zone_events GROUP BY status,result') if 'vwap_zone_events' in tables else [],
                    'events':rows('SELECT * FROM vwap_zone_events ORDER BY detected_at DESC') if 'vwap_zone_events' in tables else [],
                    'lesson':'The original test lacked a matched ordinary comparison and dependable outage handling. Retained outcomes are exploratory. Discontinued events have no inferred outcome.'}
            elif identifier=='channel-incremental-value':
                evidence={'matched_results':rows('SELECT * FROM matched_pair_results') if 'matched_pair_results' in tables else [],
                    'lesson':'Early matched observations were unfavorable, but the planned minimum was not reached. Ending early does not establish that channels have no value.'}
            else:
                evidence={'lesson':'Use the original registered definition and lifecycle reason when interpreting this legacy record.'}
        evidence['followups']=rows('SELECT * FROM research_question_links WHERE parent_key=?',(key,))
        if kind in {'legacy','builtin'} and 'ai_research_reviews' in tables:
            scope=identifier if kind=='builtin' else json.loads(evidence['specification'][0]['specification_json'])['study_key']
            evidence['saved_reviews']=rows('SELECT id,created_at,evidence_cutoff,review_text FROM ai_research_reviews WHERE study_key=? ORDER BY id DESC',(scope,))
    return dict(record=record,evidence=evidence)


def create_followup(key):
    record=detail(key)['record']
    qid=research.create_question(record['question'])
    with journal._connect() as conn:
        conn.execute('INSERT INTO research_question_links VALUES(?,?,?)',(qid,key,research.stamp()))
    plan,_=research.suggest_plan(qid)  # local only; no test or AI service starts
    if plan:
        research.save_draft(qid,plan,origin='Unreviewed local follow-up suggestion; inspect before running')
    return qid
