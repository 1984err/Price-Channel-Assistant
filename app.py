"""One navigation shell for the neutral research workspace."""
import streamlit as st
from research_service import service_status
st.set_page_config(page_title='Market Research Hub',page_icon='🔎',layout='wide')
def ask_alias():
    st.switch_page('pages/Ask_Explore.py')
pages=[
    st.Page('pages/Ask_Explore.py',title='Ask & Explore',icon='🔎',url_path='Explore',default=True),
    st.Page('pages/Forward_Tests.py',title='Forward Tests',icon='🔬',url_path='Forward_Tests'),
    st.Page('pages/Research_Library.py',title='Research Library',icon='📚',url_path='Research_Library'),
    st.Page('pages/Settings.py',title='Data & Settings',icon='⚙️',url_path='Settings'),
    st.Page(ask_alias,title='Ask & Explore',url_path='Ask_Explore',visibility='hidden'),
    st.Page('pages/New_Study.py',title='Legacy study workshop',url_path='New_Study',visibility='hidden'),
    st.Page('pages/Research_Inbox.py',title='Saved AI reviews',url_path='Research_Inbox',visibility='hidden'),
    st.Page('pages/VWAP_Return_Zone.py',title='Archived VWAP study',url_path='VWAP_Return_Zone',visibility='hidden'),
    st.Page('pages/Secondary_Research.py',title='Archived channel study',url_path='Secondary_Research',visibility='hidden'),
]
page=st.navigation(pages)
with st.sidebar:
    st.title('Market Research Hub')
    st.caption('Explore ideas. Test with data. Understand the evidence.')
    status=service_status()
    st.caption('● Shared collection is current' if status.get('healthy') else 'Shared collection needs attention' if status.get('running') else 'Shared collection is stopped')
    st.caption('Collection health does not tell us whether a hypothesis is supported.')
page.run()
