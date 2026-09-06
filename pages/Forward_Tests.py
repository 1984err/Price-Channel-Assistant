from __future__ import annotations

import json
import pandas as pd
import streamlit as st

import forward_tests as forward
import journal

st.set_page_config(page_title='Forward Tests · Market Research Hub',page_icon='🔬',layout='wide')
st.title('Forward Tests')
st.caption('Freeze a question, collect fresh comparisons, and get an answer at an agreed date. A positive average by itself is not confirmation.')
forward.init_db()
records=forward.tests()

st.subheader('What the fresh evidence says')
if not records:
    st.info('No forward test has started. Review a comparison below to prepare one; opening this page does not start collection.')
else:
    labels={r['id']:f"#{r['id']} · {json.loads(r['contract_json'])['original_question']} · {r['state']}" for r in records}
    if 'forward_next_selected' in st.session_state:
        st.session_state['forward_selected']=st.session_state.pop('forward_next_selected')
    test_id=st.selectbox('Choose a forward test',list(labels),format_func=labels.get,key='forward_selected')
    record=forward.result(test_id); result=record['result']; contract=record['contract']
    if not record['integrity_ok']:
        st.error('The evidence integrity check failed. This result cannot be relied on. Inspect the saved record before continuing.')
        st.stop()
    st.subheader(result['headline'])
    st.write(result['reason'])
    st.write('**Question:** '+contract['original_question'])
    st.write('**What this test measures:** '+contract['interpretation'])
    st.caption(contract['kind']+' · '+contract['plan']['market']+' · '+record['state']['state'])
    if contract['kind']=='Calibration behavior test':
        st.info('This run checks whether enough usable comparisons arrive and how much their results vary. A positive difference cannot confirm the idea in this run.')
    if record['state']['state'] not in forward.TERMINAL and forward.utcnow()<pd.Timestamp(contract['starts_at']):
        first_check=pd.Timestamp(contract['starts_at'])+pd.Timedelta(minutes=10)
        first_due=pd.Timestamp(contract['starts_at'])+pd.Timedelta(hours=contract['plan']['horizon_hours'])
        st.info(f"Scheduled; fresh observations have not started. The first entry window closes at {first_check.strftime('%Y-%m-%d %H:%M')} UTC. Its outcome cannot be ready before {first_due.strftime('%Y-%m-%d %H:%M')} UTC, and may take longer. A comparison also needs an eligible observation from the other group.")
    a,b,c=st.columns(3)
    a.metric('Condition: average price move','No result' if result['condition_pct'] is None else f"{result['condition_pct']:+.2f}%")
    b.metric('Ordinary: average price move','No result' if result['ordinary_pct'] is None else f"{result['ordinary_pct']:+.2f}%")
    c.metric('Valid matched comparisons',result['pairs'])
    if result['difference_pp'] is not None:
        st.write(f"**Difference toward a {contract['direction']} price move:** {result['difference_pp']:+.2f} percentage points. The useful difference chosen before starting was {contract['useful_pp']:g} percentage points.")
        st.caption('Each usable week receives equal weight. Before any week is usable, the numbers describe available pairs only. These are sampled mark-price changes, not trading returns.')
    if result['interval']:
        st.write(f"**Final uncertainty range:** {result['interval'][0]:+.2f} to {result['interval'][1]:+.2f} percentage points ({result['confidence_percent']:.2f}% interval with the workspace’s multiple-test allowance).")
        st.caption('This calculation assumes sufficiently independent, approximately normal weekly averages. It does not establish causation or eliminate false positives.')
    elif result['decision_reached']:
        st.write('**Uncertainty:** no reliable confirmation range is available for this result.')
    elif contract['kind']=='Calibration behavior test':
        st.write('**Uncertainty:** this calibration will report comparison frequency and variation at the end. It will not calculate a confirmation verdict, even if the averages look favorable.')
    else:
        st.write('**Uncertainty:** no confirmation range is tested while this run is underway. The final range and all evidence requirements will be checked once, at the scheduled decision.')
    a,b,c=st.columns(3)
    a.metric('Usable weekly evidence blocks',result['weeks'])
    b.metric('Distinct days in usable weeks',result['days'])
    c.metric('Unresolved outcomes',result['unresolved'])
    st.write(f"**Progress:** {result['matched_pairs']} pairs formed; {result['pending']} outcomes pending; {result['unmatched']} admitted observations without a match; {result['missing_slots']} of {result['scheduled_slots']} scheduled opportunities missing.")
    if contract['planning']['required_weeks']:
        p=contract['planning']
        st.write(f"**Evidence plan:** {p['required_weeks']} usable weeks, at least {p['minimum_pairs']} matched comparisons and {p['minimum_days']} distinct days. Reaching a count alone cannot produce a favorable answer.")
    st.write('**Collection period (UTC):** '+contract['starts_at'][:16].replace('T',' ')+' to '+contract['ends_at'][:16].replace('T',' '))
    runtime=record['runtime']
    st.write('**Last successful forward processing:** '+(runtime['last_tick'] if runtime else 'Waiting for the fresh observation period.'))
    st.write('**Next action:** '+result['next_action'])
    st.write('**Comparison:** Each condition observation is paired with one unused ordinary period from the same week, time of day and recent price-move group. A missing outcome is never replaced with a better-looking match.')
    st.info(contract['scope'])
    with st.expander('Frozen definition, data quality and prior attempts'):
        for key,label in [('event_rule','What counts as an observation'),('outcome_rule','What is measured'),('control_rule','Exact matching rules'),
                          ('independence_rule','What counts as separate evidence'),('decision_rule','When a decision happens'),
                          ('quality_rule','Missing data and stopping'),('source_rule','Sources and timestamps'),
                          ('evidence_rule','Saved inputs'),('uncertainty_rule','Statistical details')]:
            st.write('**'+label+':** '+contract[key])
        st.write(contract['planning']['explanation'])
        st.write(f"Workspace crypto attempt #{contract['attempt']}. Prior forward attempts: {len(contract['prior_forward_attempts'])}; recorded inspected periods: {len(contract['prior_exposure'])}.")
        if runtime and runtime['error']: st.error(runtime['error'])
        if result['weekly']:
            st.dataframe(pd.DataFrame(result['weekly']).rename(columns={'week':'Week index (starts at 0)','pairs':'Pairs','days':'Days',
                'condition_pct':'Condition move (%)','ordinary_pct':'Ordinary move (%)','difference_pp':'Oriented difference (pp)'}),hide_index=True,width='stretch')
    st.download_button('Download frozen contract and evidence',forward.encode(record),file_name=f'forward-test-{test_id}.json',mime='application/json')
    if record['state']['state'] not in forward.TERMINAL:
        with st.expander('End this test early'):
            with st.form(f'end_forward_{test_id}'):
                reason=st.text_input('Why are you ending it?',placeholder='For example: this question is no longer a priority.')
                stop=st.form_submit_button('End test and save the reason')
            if stop:
                try:
                    forward.end_test(test_id,reason)
                    st.rerun()
                except ValueError as exc: st.error(str(exc))

st.divider()
st.subheader('Prepare a new forward test')
with journal._connect() as conn:
    runs=[dict(r) for r in conn.execute('''SELECT e.id,e.created_at,e.result_json,q.original_question
        FROM exploration_runs e JOIN research_questions q ON q.id=e.question_id
        WHERE json_extract(e.result_json,'$.plan.mode')='comparison' ORDER BY e.id DESC''')]
if not runs:
    st.info('First run a comparison in Ask & Explore. A saved description alone does not define a condition and an ordinary comparison.')
    st.page_link('pages/Ask_Explore.py',label='Explore a question',icon='🔎')
    st.stop()
names={r['id']:f"#{r['id']} · {r['original_question']} · {r['created_at'][:10]}" for r in runs}
with st.form('prepare_forward'):
    run_id=st.selectbox('Exploration to build on',list(names),format_func=names.get)
    direction=st.selectbox('Which difference would support your idea?',['higher','lower'],
        format_func=lambda x:'A higher price move after the condition' if x=='higher' else 'A lower price move after the condition')
    useful=st.number_input('Smallest difference worth investigating (percentage points)',min_value=.001,max_value=20.,value=.25,step=.05,format='%.3f')
    st.caption('For example, 0.25 points means a condition move of +0.50% versus an ordinary move of +0.25%. This is a research threshold, not a profit target.')
    weeks=st.number_input('Maximum duration in weeks',min_value=2,max_value=52,value=4,step=1)
    review=st.form_submit_button('Review the proposed contract')
if review:
    try:
        st.session_state['forward_preview']=forward.prepare_contract(run_id,useful,direction,weeks)
    except ValueError as exc: st.error(str(exc))
preview=st.session_state.get('forward_preview')
if preview:
    st.subheader('Review before starting')
    st.write('**'+preview['kind']+'**')
    st.write(preview['interpretation'])
    if preview['planning']['required_weeks'] is None:
        st.write('There is too little usable history to estimate how long a convincing test would take. A calibration run measures how often comparisons occur and how much their results vary.' if preview['planning']['pilot_weeks']<8 else preview['planning']['explanation'])
    else:
        st.write('The suggested evidence requirement comes from variation in earlier comparisons. It is an estimate; the final uncertainty still determines what can be concluded.')
    if preview['kind']=='Calibration behavior test':
        st.warning('This run can help plan a proper confirmation test. It will not declare the relationship supported, even if the observed difference is positive.')
    if preview['planning']['required_weeks']:
        st.write(f"Estimated requirement: {preview['planning']['required_weeks']} usable weeks. Selected duration: {preview['weeks']} weeks.")
    st.write(f"Look for a {preview['direction']} move by at least **{preview['useful_pp']:g} percentage points**, over **{preview['weeks']} weeks**. Fresh collection starts at the next UTC hour plus a two-hour warm-up; there is no automatic extension.")
    st.write(f"**What is measured:** the price change over {preview['plan']['horizon_hours']} hours, using the last price captured within ten minutes before the deadline. A price arriving later cannot repair a missing result.")
    st.write('**Ordinary comparison:** one unused observation from the same week, time of day and recent price-move group. Matches are chosen without using their results.')
    st.write('**When you get an answer:** once, at the end of the agreed period. A positive average while it is running does not establish that the condition helps.')
    st.write('**If collection fails:** affected observations remain missing. This version cannot give a confident final answer when scheduled data or outcomes are missing, and it stops early after a prolonged outage or too many missed observations.')
    with st.expander('Full contract and prior research history'):
        st.json(preview)
    if st.button('Freeze this contract and start the test',type='primary'):
        try:
            new_id=forward.start_contract(preview)
            st.session_state.pop('forward_preview',None)
            st.session_state['forward_next_selected']=new_id
            st.rerun()
        except ValueError as exc: st.error(str(exc))
