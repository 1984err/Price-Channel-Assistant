import json
from datetime import datetime, timezone

import pytest

import context_data as context
import journal


def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    context.init_db()


def row(value=100):
    return {"series":"BTC.IBIT.net_flow_usd", "date":"2026-01-01", "value":value,
            "unit":"USD reported net flow", "url":"https://example.org/source"}


def test_history_is_not_available_before_capture_and_revisions_do_not_rewrite_it(monkeypatch,tmp_path):
    setup(monkeypatch,tmp_path)
    assert context.store_rows("etf_reported",[row()],"2026-01-03T10:00:00Z")==1
    assert context.observations("etf_reported","2026-01-02T00:00:00Z").empty
    assert context.store_rows("etf_reported",[row()],"2026-01-03T11:00:00Z")==0
    assert context.store_rows("etf_reported",[row(120)],"2026-01-04T10:00:00Z")==1
    assert context.observations("etf_reported","2026-01-03T12:00:00Z").iloc[0].value==100
    assert context.observations("etf_reported","2026-01-05T00:00:00Z").iloc[0].value==120
    # A revision back to the original value must not disappear through global hash deduplication.
    assert context.store_rows("etf_reported",[row()],"2026-01-05T10:00:00Z")==1


def test_import_is_atomic_validates_units_dates_and_does_not_backdate(monkeypatch,tmp_path):
    setup(monkeypatch,tmp_path)
    csv="date,asset,fund,net_flow_usd,published_at\n2026-01-01,BTC,TOTAL,-25000000,2026-01-02T12:00:00Z\n"
    assert context.import_etf_csv(csv,"https://example.org/flows","2026-01-05T12:00:00Z")==1
    assert context.observations("etf_reported","2026-01-03T00:00:00Z").empty
    bad=csv+"2026-01-02,DOGE,TOTAL,0,\n"
    with pytest.raises(ValueError):context.import_etf_csv(bad,"https://example.org/flows")
    with pytest.raises(ValueError):context.store_rows("etf_reported",[row(float('nan'))])
    with context.connect() as conn:assert conn.execute("SELECT COUNT(*) FROM context_observations").fetchone()[0]==1


def test_missing_revision_does_not_forward_fill_last_value(monkeypatch,tmp_path):
    setup(monkeypatch,tmp_path)
    context.store_rows("etf_reported",[row()],"2026-01-03T10:00:00Z")
    context.store_rows("etf_reported",[row(None)],"2026-01-04T10:00:00Z")
    latest=context.observations("etf_reported","2026-01-05T00:00:00Z").iloc[0]
    assert latest.quality=='missing' and latest.value is None


def test_treasury_parses_missing_rates_without_zero_fill():
    xml='<feed xmlns="a" xmlns:m="b" xmlns:d="c"><entry><content><m:properties><d:NEW_DATE>2026-01-02T00:00:00</d:NEW_DATE><d:BC_2YEAR>4.1</d:BC_2YEAR><d:BC_10YEAR m:null="true"/></m:properties></content></entry></feed>'
    rows=context.parse_treasury(xml,'https://example.org')
    assert context.number(rows[0]['value'])==4.1
    assert context.number(rows[1]['value']) is None


def test_source_failure_is_isolated_and_reports_partial_etf_coverage(monkeypatch,tmp_path):
    setup(monkeypatch,tmp_path)
    def fetch(source,*args):
        if source=='treasury':raise ValueError('bad response')
        return [row()]
    monkeypatch.setattr(context,'fetch_source',fetch)
    results=context.collect_once(force=True)
    assert results['treasury']['state']=='Needs attention'
    assert results['effr']['state']=='Collected'
    assert 'Partial' in context.status_frame().set_index('Source').loc[context.SOURCES['etf_holdings'][0],'Status']
    monkeypatch.setattr(context,'fetch_source',lambda *args: (_ for _ in ()).throw(ValueError('offline')))
    context.collect_once(force=True)
    assert context.status_frame().set_index('Source').loc[context.SOURCES['etf_holdings'][0],'Status']=='Needs attention'


def test_cryptodata_etf_preserves_capture_date_and_provider_time(monkeypatch,tmp_path):
    setup(monkeypatch,tmp_path)
    monkeypatch.setattr(context,'cryptodata_key',lambda:'test-only-key')
    now=context.utc()
    class Session:
        def get(self,url,**kwargs):
            assert kwargs['allow_redirects'] is False
            asset='BTC' if '/btc/' in url else 'ETH'
            class Response:
                status_code=200
                def raise_for_status(self): pass
                def json(self): return {'asset':asset,'flows':[{'time':int(now.timestamp()),'flow_usd':100}]}
            return Response()
    rows=context.fetch_source('cryptodata_etf',session=Session())
    assert all(r['date_basis']=='capture' and r['date']==now.date().isoformat() for r in rows)
    assert all('published_at' not in r for r in rows)
    context.store_rows('cryptodata_etf',rows)
    loaded=context.observations('cryptodata_etf')
    assert set(loaded.date_basis)=={'capture'}
    assert loaded.provider_at.notna().all()
    assert all('never sum' in q for q in loaded.quality)


def test_cryptodata_volatility_keeps_missing_values_and_rejects_stale_response(monkeypatch,tmp_path):
    setup(monkeypatch,tmp_path)
    monkeypatch.setattr(context,'cryptodata_key',lambda:'test-only-key')
    payload={'as_of':context.utc().isoformat(),'cvi_realized_30':40,'cvi_realized_7':30,
             'majors':[{'symbol':'BTC','realized_30':25,'implied_dvol':None}]}
    class Session:
        def get(self,*args,**kwargs):
            class Response:
                status_code=200
                def raise_for_status(self): pass
                def json(self): return payload
            return Response()
    rows=context.fetch_source('cryptodata_volatility',session=Session())
    assert rows[-1]['value'] is None
    payload['as_of']='2020-01-01T00:00:00Z'
    with pytest.raises(ValueError,match='stale'): context.fetch_source('cryptodata_volatility',session=Session())
