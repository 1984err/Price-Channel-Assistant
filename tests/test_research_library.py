import json
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest
import journal
import research_library as library
import question_workflow as research
import forward_tests as forward
import research_service
import hermes_adapter


@pytest.fixture
def workspace(monkeypatch,tmp_path):
    monkeypatch.setattr(journal,'DATA_DIR',tmp_path)
    monkeypatch.setattr(journal,'DB_PATH',tmp_path/'library.db')
    monkeypatch.setattr(hermes_adapter,'configured',lambda:False)
    monkeypatch.setattr(research_service,'service_status',lambda:{'running':False,'healthy':False})
    library.init_db()


def test_retirement_reason_and_followup_preserve_source(workspace):
    before=library.detail('builtin:channel-incremental-value')
    assert 'does not establish' in before['record']['reason']
    qid=library.create_followup('builtin:channel-incremental-value')
    after=library.detail('builtin:channel-incremental-value')
    assert before['record']==after['record']
    child=library.detail(f'question:{qid}')
    assert child['evidence']['parent'][0]['parent_key']=='builtin:channel-incremental-value'
    assert len(after['evidence']['followups'])==1
    assert forward.tests()==[]
    assert child['record']['question']==before['record']['question']


def test_question_no_result_does_not_become_zero_effect(workspace):
    qid=research.create_question('What happens after negative BTC funding?')
    item=library.detail(f'question:{qid}')
    assert 'not been explored' in item['record']['answer']
    assert item['evidence']['runs']==[]


def test_library_filters_and_archived_lesson(workspace,monkeypatch):
    monkeypatch.setattr(st,'page_link',lambda *args,**kwargs:None)
    app=AppTest.from_file('../pages/Research_Library.py').run(timeout=30)
    assert not app.exception
    app.text_input[0].set_value('channel').run()
    assert not app.exception
    assert any('does not establish' in i.value for i in app.info)
    app.text_input[0].set_value('does not exist').run()
    assert any('No matching records' in i.value for i in app.info)
    app.session_state['library_open']='builtin:vwap-return-zone'
    app.run()
    assert not app.exception
    assert any('VWAP Return Zone'==h.value for h in app.subheader)


def test_shell_lands_on_questions_and_routes_legacy_bookmarks(workspace):
    app=AppTest.from_file('../app.py').run(timeout=30)
    assert not app.exception
    assert app.title[0].value=='Ask & Explore'
    app.switch_page('pages/Research_Library.py').run(timeout=30)
    assert not app.exception and app.title[0].value=='Research Library'
    app.switch_page('pages/VWAP_Return_Zone.py').run(timeout=30)
    assert not app.exception and app.title[0].value=='Research Library'
    assert any(h.value=='VWAP Return Zone' for h in app.subheader)
    assert forward.tests()==[]


def test_library_forward_record_keeps_terminal_reason_and_integrity(workspace):
    qid=research.create_question('Does BTC rise after negative funding?')
    plan,_=research.suggest_plan(qid)
    draft=research.save_draft(qid,plan)
    run,_=research.run_exploration(draft)
    test_id=forward.start_contract(forward.prepare_contract(run))
    forward.end_test(test_id,'Question is no longer a priority')
    original=forward.result(test_id)
    entry=library.detail(f'forward:{test_id}')
    assert entry['evidence']==original
    assert entry['evidence']['integrity_ok']
    assert entry['record']['state']=='Ended early'
    assert 'priority' in entry['record']['reason']
    assert 'ended without a reliable answer' in entry['evidence']['result']['headline']


def test_library_can_reopen_questions_outside_recent_picker(workspace):
    qid=research.create_question('An older BTC funding question')
    with journal._connect() as conn:
        conn.executemany('INSERT INTO research_questions VALUES(NULL,?,?)',
                         [(research.stamp(),f'Newer question number {i}') for i in range(101)])
    app=AppTest.from_file('../app.py')
    app.session_state['question_picker']=qid
    app.run(timeout=30)
    assert not app.exception
    assert any(h.value=='An older BTC funding question' for h in app.subheader)
