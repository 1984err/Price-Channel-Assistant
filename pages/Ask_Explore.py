from __future__ import annotations

import json
import pandas as pd
import streamlit as st

import hermes_adapter
import question_workflow as research

st.set_page_config(page_title='Ask & Explore · Market Research Hub', page_icon='🔎', layout='wide')
st.title('Ask & Explore')
st.caption('Start with something you noticed. Clarify it, inspect the data, and decide whether it deserves a forward test.')

with st.form('ask_question'):
    question=st.text_area('What would you like to understand?', placeholder='Does BTC tend to rise in the four hours after negative funding?', height=100)
    submitted=st.form_submit_button('Clarify my question', type='primary')
if submitted:
    try:
        qid=research.create_question(question)
        plan,notes=research.suggest_plan(qid)
        st.session_state[f'plan_{qid}']=plan
        st.session_state['question_picker']=qid
        st.rerun()
    except ValueError as exc: st.error(str(exc))

saved=research.questions()
requested=st.session_state.get('question_picker')
if requested is not None and requested not in saved.id.tolist():
    with research.journal._connect() as conn:
        older=pd.read_sql_query('SELECT * FROM research_questions WHERE id=?',conn,params=(int(requested),))
    if len(older): saved=pd.concat([older,saved],ignore_index=True)
    else: st.session_state.pop('question_picker',None)
if saved.empty:
    st.info('No questions saved yet. Start above, or choose an example. Clarification uses local rules; no AI call or test starts automatically.')
    for example in ['How has total stablecoin supply changed?', 'Does BTC rise after negative funding?', 'What is the latest ETH ETF flow report?']:
        if st.button(example):
            qid=research.create_question(example)
            plan,_=research.suggest_plan(qid)
            st.session_state[f'plan_{qid}']=plan
            st.session_state['question_picker']=qid
            st.rerun()
    st.stop()

names=dict(zip(saved.id,saved.original_question))
qid=st.selectbox('Saved questions', saved.id.tolist(), format_func=lambda i:names[i], key='question_picker')
st.subheader(names[qid])
with st.expander('Question and clarification history',expanded=True):
    for message in research.history(qid):
        with st.chat_message(message['role']): st.write(message['body'])
with st.form(f'followup_{qid}'):
    followup=st.text_input('Clarify or change the question', placeholder='For ETH instead, over 24 hours.')
    local=st.form_submit_button('Save clarification')
if local:
    try:
        research.add_message(qid,'user',followup)
        plan,_=research.suggest_plan(qid)
        st.session_state[f'plan_{qid}']=plan
        st.rerun()
    except ValueError as exc: st.error(str(exc))

st.caption('Optional: Hermes can help interpret the conversation. It receives the question and measurement catalog; this button makes an AI call but does not run analysis or start a study.')
if st.button('Ask Hermes to help clarify',disabled=not hermes_adapter.configured()):
    try:
        with st.spinner('Interpreting the question…'):
            plan,_=research.suggest_plan(qid,reviewer=hermes_adapter.clarify_research_question)
        st.session_state[f'plan_{qid}']=plan
        st.rerun()
    except Exception:
        st.error('Hermes could not produce a usable interpretation. Your question is saved; the manual choices below remain available.')

if f'plan_{qid}' not in st.session_state:
    with research.journal._connect() as conn:
        draft=conn.execute('SELECT plan_json FROM research_question_drafts WHERE question_id=? ORDER BY id DESC LIMIT 1',(qid,)).fetchone()
    st.session_state[f'plan_{qid}']=json.loads(draft[0]) if draft else None
suggestion=st.session_state[f'plan_{qid}']
defaults=suggestion or {'mode':'snapshot','metric':'funding','market':'BTC','horizon_hours':4,'operator':'>','threshold':0.0,'days':30}

st.subheader('Make the question measurable')
st.caption('These choices define the exploration. Review the units and meaning before running it.')
with st.form(f'explore_{qid}_{len(research.history(qid))}'):
    metric=st.selectbox('Measurement',list(research.METRICS),index=list(research.METRICS).index(defaults['metric']),format_func=lambda k:research.METRICS[k]['label']+' · '+research.METRICS[k]['unit'])
    market=st.selectbox('Market',['BTC','ETH'],index=['BTC','ETH'].index(defaults['market']))
    mode=st.radio('What answer do you want?',['snapshot','comparison'],index=['snapshot','comparison'].index(defaults['mode']),
                  format_func=lambda v:'Describe recent observations' if v=='snapshot' else 'Compare the price move afterward')
    a,b,c=st.columns(3)
    op=a.selectbox('Condition',['>','<'],index=['>','<'].index(defaults['operator']),format_func=lambda v:'Above' if v=='>' else 'Below')
    threshold=b.number_input('Threshold in the measurement’s units',value=float(defaults['threshold']),format='%.6f')
    horizon=c.selectbox('Hours afterward',[1,4,24],index=[1,4,24].index(defaults['horizon_hours']))
    days=st.selectbox('Days to inspect',[7,30,60,90],index=[7,30,60,90].index(defaults['days']))
    different=st.checkbox('I want to explore the simpler question defined by these choices; keep my original question saved.') if suggestion is None else True
    st.caption('Threshold and hours afterward apply only to a comparison. Explorations use local data and never activate a test.')
    preview=st.form_submit_button('Check data and interpretation')
    run=st.form_submit_button('Run this exploration',type='primary')

if preview or run:
    if not different:
        st.warning('The original question cannot be interpreted exactly yet. Clarify it, or explicitly choose the simpler question above.')
    else:
        plan={'mode':mode,'metric':metric,'market':market,'horizon_hours':horizon,'operator':op,'threshold':threshold,'days':days}
        try:
            draft_id=research.save_draft(qid,plan)
            st.session_state[f'checked_{qid}']={'interpretation':research.describe_plan(plan),'coverage':research.coverage(plan)}
            if run:
                with st.spinner('Comparing recorded observations…'):
                    research.run_exploration(draft_id)
                st.success('Exploration saved. This period is recorded as viewed evidence, not untouched confirmation.')
        except (ValueError,RuntimeError) as exc: st.error(str(exc))

if st.session_state.get(f'checked_{qid}'):
    checked=st.session_state[f'checked_{qid}']
    st.write('**Interpretation:** '+checked['interpretation'])
    cov=checked['coverage']
    st.write(f"Local market observations: **{cov['market_rows']:,}**. From {cov['market_from'] or 'not available'} through {cov['market_through'] or 'not available'}.")
    if 'context_rows' in cov:
        st.write(f"Context observations: **{cov['context_rows']:,}**. First captured: {cov.get('first_capture') or 'not available'}.")
        st.caption('Historical context can be described now. A price comparison uses only values already captured at each observation time; downloading old dates does not create old availability.')

st.subheader('What the data says')
all_runs=research.runs(qid)
if not all_runs:
    st.info('No exploration has run for this question. No result or zero effect is implied.')
for index,run_record in enumerate(all_runs):
    result=json.loads(run_record['result_json']); evidence=json.loads(run_record['evidence_json'])
    with st.expander(f"{run_record['created_at'][:16].replace('T',' ')} UTC · {result['interpretation']}",expanded=index==0):
        headline=result['answer']
        if result['plan']['mode']=='comparison' and result['pairs'] and (result['pairs']<5 or result.get('weeks',0)<2):
            headline='Too little evidence to judge this relationship.'
        st.write('**'+headline+'**')
        st.caption('Exploration only · Data available as of '+result['as_of'])
        if result['plan']['mode']=='comparison':
            a,b,c=st.columns(3)
            a.metric('Matched comparisons',result['pairs'])
            b.metric('Condition: average price change','No result' if result.get('event_mean_pct') is None else f"{result['event_mean_pct']:+.2f}%")
            c.metric('Ordinary: average price change','No result' if result.get('control_mean_pct') is None else f"{result['control_mean_pct']:+.2f}%")
            if result['difference_pp'] is not None:
                st.write(f"**Difference:** {result['difference_pp']:+.2f} percentage points in the subsequent price move. This is not a modeled trading return.")
            st.write('**Uncertainty:** '+result.get('uncertainty_note','No matched comparison is available.'))
            if result['uncertainty']: st.write(f"Exploratory resampling range: {result['uncertainty'][0]:+.2f} to {result['uncertainty'][1]:+.2f} percentage points.")
            st.write('**Ordinary comparison:** '+result['comparison_rule'])
            st.write('**Other explanations:** '+result['alternative'])
            st.write(f"Unmatched condition observations: {result.get('unmatched_events',0)}. Calendar weeks represented: {result.get('weeks',0)}.")
            st.write('**Excluded observations:**',result['excluded'])
        else:
            st.write(f"**Observations:** {result['observations']} · **Missing values:** {result['missing_values']}")
            latest=result['latest_value']
            st.write('**Latest value:** '+('Missing or unavailable' if latest is None else f"{latest:,.6f}".rstrip('0').rstrip('.')+' '+result['unit']))
            if result.get('latest_date'): st.write(f"**Date:** {result['latest_date']} ({'capture date' if result.get('date_basis')=='capture' else 'measurement date'}).")
            if result.get('snapshot_note'): st.caption(result['snapshot_note'])
            if result.get('period_change'):
                change=result['period_change']
                unit='percentage points' if result['plan']['metric'] in {'funding','us_2y','us_10y','effr','btc_vol','btc_implied','market_vol'} else result['unit']
                amount=f"{change['absolute']:+,.6f}".rstrip('0').rstrip('.')
                st.write(f"**Change across available observations:** {amount} {unit}, from {change['from']} to {change['to']}.")
                if result['plan']['metric'] in {'stablecoins','usdt','usdc'} and change['percent'] is not None:
                    st.write(f"That is a {change['percent']:+.2f}% change in supply; it does not measure buying pressure.")
        for limitation in result['limitations']: st.info(limitation)
        rows=evidence.get('observations',evidence.get('pair_data',[]))
        if rows:
            display=pd.DataFrame(rows)
            if result['plan']['mode']=='snapshot':
                columns=[c for c in ('observation_date','time','value','unit','available_at') if c in display]
                display=display[columns].rename(columns={'observation_date':'Date', 'time':'Observed at', 'value':'Value',
                                                         'unit':'Unit','available_at':'First available to this app'})
            else:
                display=display[['event_time','control_time','event_return_pct','control_return_pct','difference_pp']].rename(
                    columns={'event_time':'Condition observed at','control_time':'Ordinary comparison at',
                             'event_return_pct':'Price change after condition (%)','control_return_pct':'Ordinary price change (%)',
                             'difference_pp':'Difference (percentage points)'})
            st.dataframe(display,hide_index=True,width='stretch')
        st.download_button('Download this exploration record',research.encode({'question':names[qid],'result':result,'evidence':evidence,'input_hash':run_record['input_hash']}),
                           file_name=f"exploration-{run_record['id']}.json",mime='application/json',key=f"export_{run_record['id']}")
        if st.button('Prepare a forward-test outline',key=f"prepare_outline_{run_record['id']}"):
            st.session_state[f"outline_{run_record['id']}"]=research.prepare_forward_outline(run_record['id'])
        if st.session_state.get(f"outline_{run_record['id']}"):
            outline=st.session_state[f"outline_{run_record['id']}"]
            st.info('Outline saved. Review its measurement, useful difference and duration in Forward Tests before explicitly starting a frozen contract.')
            st.page_link('pages/Forward_Tests.py',label='Review a forward-test contract',icon='🔬')
            st.write('Still needed before starting:',outline['must_define_before_start'])
            st.download_button('Download forward-test outline',research.encode(outline),file_name='forward-test-outline.json',mime='application/json',key=f"outline_download_{run_record['id']}")
