import pytest
from streamlit.testing.v1 import AppTest
import streamlit as st

import context_data as context
import hermes_adapter
import journal


def click(app,label):
    next(b for b in app.button if b.label==label).click().run(timeout=30)
    assert not app.exception


@pytest.fixture
def app(monkeypatch,tmp_path):
    monkeypatch.setattr(journal,'DATA_DIR',tmp_path)
    monkeypatch.setattr(journal,'DB_PATH',tmp_path/'ui.db')
    monkeypatch.setattr(st,'page_link',lambda *args,**kwargs:None)
    monkeypatch.setattr(hermes_adapter,'configured',lambda:False)
    context.store_rows('stablecoins',[{'series':'USD_STABLECOINS','date':context.utc().date().isoformat(),
        'value':300000000000,'unit':'USD nominal supply','url':'https://example.org'}])
    return AppTest.from_file('../pages/Ask_Explore.py').run(timeout=30)


def test_question_exploration_and_forward_outline_ui(app):
    assert not app.exception
    app.text_area[0].set_value('How has total stablecoin supply changed?')
    click(app,'Clarify my question')
    click(app,'Check data and interpretation')
    click(app,'Run this exploration')
    assert any('Exploration saved' in s.value for s in app.success)
    click(app,'Prepare a forward-test outline')
    assert any('before explicitly starting' in w.value for w in app.info)
    assert len(app.dataframe)==1


def test_unsupported_question_requires_explicit_different_interpretation(app):
    app.text_area[0].set_value('Does first contact with a Keltner band cause absorption?')
    click(app,'Clarify my question')
    click(app,'Run this exploration')
    assert any('cannot be interpreted exactly' in w.value for w in app.warning)
    with journal._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM exploration_runs').fetchone()[0]==0
