import json
import pandas as pd
import streamlit as st
import research_library as library

st.set_page_config(page_title='Research Library · Market Research Hub',page_icon='📚',layout='wide')
st.title('Research Library')
st.caption('Find what was asked, what was learned, and why a study ended. Reuse a question without treating old evidence as fresh confirmation.')
records=library.entries()
if 'library_open' in st.session_state:
    st.session_state['library_search']=''
    st.session_state['library_kind']='All types'
    st.session_state['library_status']='All statuses'
search=st.text_input('Search questions and studies',placeholder='For example: funding, VWAP, or absorption',key='library_search')
kind=st.selectbox('Evidence type',['All types']+sorted({r['kind'] for r in records}),key='library_kind')
state=st.selectbox('Status',['All statuses']+sorted({r['state'] for r in records}),key='library_status')
filtered=[r for r in records if (kind=='All types' or kind==r['kind']) and (state=='All statuses' or state==r['state']) and
          (not search.strip() or search.casefold() in ' '.join(str(r[k]) for k in ('title','question','reason')).casefold())]
if not filtered:
    st.info('No matching records. Clear a filter or begin a question in Ask & Explore.')
else:
    names={r['key']:f"{r['title']} · {r['kind']} · {r['state']}"+
           (f" · #{r['key'].split(':')[1]}" if not r['key'].startswith('builtin:') else '') for r in filtered}
    selected=st.session_state.pop('library_open',None)
    if selected in names: st.session_state['library_picker']=selected
    if st.session_state.get('library_picker') not in names: st.session_state['library_picker']=next(iter(names))
    key=st.selectbox('Open a record',list(names),format_func=names.get,key='library_picker')
    full=library.detail(key); record=full['record']; evidence=full['evidence']
    st.subheader(record['title'])
    st.caption(record['kind']+' · '+record['state']+' · '+record['date'][:10]+' UTC')
    if key.startswith('forward:'):
        if not evidence['integrity_ok']: st.error('Evidence integrity check failed. This record cannot support a conclusion.')
        else:
            st.write('**Answer:** '+evidence['result']['headline'])
            st.write(evidence['result']['reason'])
        if st.button('Open the forward-test results'):
            st.session_state['forward_next_selected']=int(key.split(':')[1])
            st.switch_page('pages/Forward_Tests.py')
    else:
        st.write('**What was learned:** '+record['answer'])
        st.write('**Decision or limitation:** '+record['reason'])
    st.write('**Original question:** '+record['question'])
    if key.startswith('builtin:'):
        st.info(evidence['lesson'])
        data=evidence.get('events_by_status',evidence.get('matched_results',[]))
        st.write(f"**Retained evidence:** {sum(r['observations'] for r in data) if 'events_by_status' in evidence else len(data)} {'event records' if 'events_by_status' in evidence else 'matched result records'}.")
        if data:
            with st.expander('Archived observations and original field definitions'):
                st.caption('These original records use the retired study’s terminology and do not meet the new forward-test standard.')
                st.dataframe(pd.DataFrame(data),hide_index=True,width='stretch')
                if evidence.get('events'):
                    st.dataframe(pd.DataFrame(evidence['events'])[['ticker','detected_at','status','result','resolved_at']].rename(
                        columns={'ticker':'Market','detected_at':'Observed at','status':'Original status','result':'Original result','resolved_at':'Ended at'}),hide_index=True,width='stretch')
    if key.startswith('legacy:'):
        st.info('A stopped study is not necessarily a failed hypothesis. The lifecycle reason below takes precedence over any earlier recommendation.')
        for event in evidence['lifecycle']:
            st.write(f"{event['created_at'][:10]} · **{event['state']}** — {event['reason']}")
        if evidence['orderflow_summary']:
            st.dataframe(pd.DataFrame(evidence['orderflow_summary']).rename(columns={'event_kind':'Observation type','observations':'Recorded','ended':'Ended','measured_outcomes':'Measured outcomes'}),hide_index=True,width='stretch')
    if key.startswith('question:'):
        st.write(f"**Saved explorations:** {len(evidence['runs'])}. **Related forward tests:** {len(evidence['forward_tests'])}.")
        for index,run in enumerate(evidence['runs']):
            result=json.loads(run['result_json'])
            with st.expander('Exploration on '+run['created_at'][:16].replace('T',' ')+' UTC',expanded=index==0):
                st.write(result['interpretation'])
                st.caption('Exploration only. This period was inspected and cannot become untouched confirmation.')
                if result['plan']['mode']=='comparison':
                    st.write(f"**Valid comparisons:** {result['pairs']} · **Calendar weeks:** {result.get('weeks',0)}")
                    value=result.get('difference_pp')
                    st.write('**Observed difference:** '+('No matched result available.' if value is None else f'{value:+.2f} percentage points. This descriptive difference does not establish a reliable effect.'))
                    st.write('**Uncertainty:** '+result.get('uncertainty_note','No matched uncertainty estimate available.'))
                else:
                    value=result.get('latest_value')
                    st.write('**Latest recorded value:** '+('Unavailable' if value is None else f"{value:,.4f} {result['unit']}"))
                    if result.get('latest_date'): st.write(f"Date: {result['latest_date']} ({result.get('date_basis','measurement')} date).")
                    st.write(f"**Observations:** {result['observations']} · **Missing:** {result['missing_values']}")
                for limitation in result.get('limitations',[]): st.caption(limitation)
        if evidence['parent']: st.caption('Follow-up to library record '+evidence['parent'][0]['parent_key']+'. Earlier inspected data remains recorded as explored.')
        if st.button('Continue this question'):
            st.session_state['question_picker']=int(key.split(':')[1])
            st.switch_page('pages/Ask_Explore.py')
    if evidence.get('saved_reviews'):
        with st.expander('Saved AI commentary — historical and advisory'):
            for review in evidence['saved_reviews']:
                st.write(f"**Review #{review['id']} · {review['created_at'][:10]}** · Evidence available through {review['evidence_cutoff']}")
                st.write(review['review_text'])
    with st.expander('Saved evidence and provenance'):
        st.caption('Original records are retained for inspection. Older AI commentary and study reports are historical context, not a current recommendation.')
        st.json(evidence)
    st.download_button('Download this library record',json.dumps(full,indent=2,default=str),file_name=key.replace(':','-')+'.json',mime='application/json')
    if st.button('Start a distinct follow-up question'):
        st.session_state['question_picker']=library.create_followup(key)
        st.switch_page('pages/Ask_Explore.py')

with st.expander('Older research tools and saved reviews'):
    st.caption('Use these when inspecting the earlier workflow. They are separate from the new behavior tests. Opening them does not request an AI review.')
    st.page_link('pages/New_Study.py',label='Legacy study workshop')
    st.page_link('pages/Research_Inbox.py',label='Saved AI reviews and manual review tools')
