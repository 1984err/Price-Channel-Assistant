import traceback
from types import SimpleNamespace

import pytest
import requests

import context_data
import hermes_adapter
import telegram_alerts
import coinalyze_data


@pytest.mark.parametrize('operation', ['send', 'discover'])
def test_telegram_failures_do_not_expose_request_url(monkeypatch, operation):
    secret = 'synthetic-private-token'
    def fail(*args, **kwargs):
        assert kwargs['allow_redirects'] is False
        raise requests.ConnectionError('https://api.telegram.org/bot' + secret)
    monkeypatch.setattr(telegram_alerts, 'credentials', lambda: (secret, 'synthetic-chat'))
    monkeypatch.setattr(telegram_alerts.time, 'sleep', lambda _: None)
    monkeypatch.setattr(telegram_alerts.requests, 'post', fail)
    monkeypatch.setattr(telegram_alerts.requests, 'get', fail)
    with pytest.raises(RuntimeError) as error:
        if operation == 'send': telegram_alerts.send_message('test')
        else: telegram_alerts.discover_chat_id(secret)
    rendered = ''.join(traceback.format_exception(error.type, error.value, error.tb))
    assert secret not in rendered


@pytest.mark.parametrize('url', ['http://example.org/chat', 'https://user:password@example.org/chat', 'https://example.org/chat?key=private'])
def test_hermes_rejects_insecure_or_credential_bearing_urls(monkeypatch, url):
    monkeypatch.setattr(hermes_adapter.requests, 'post', lambda *a, **k: pytest.fail('Must reject before network access'))
    with pytest.raises(ValueError): hermes_adapter._post(url, timeout=1)


def test_hermes_does_not_forward_private_payload_on_redirect(monkeypatch):
    captured = {}
    def reply(url, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(status_code=307, raise_for_status=lambda: None)
    monkeypatch.setattr(hermes_adapter.requests, 'post', reply)
    with pytest.raises(RuntimeError):
        hermes_adapter._post('https://example.org/chat', json={'research': 'private'}, timeout=1)
    assert captured['allow_redirects'] is False


def test_coinalyze_does_not_forward_key_on_redirect(monkeypatch):
    captured = {}
    def reply(url, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(status_code=307, raise_for_status=lambda: None)
    monkeypatch.setattr(coinalyze_data, 'api_key', lambda: 'synthetic-key')
    monkeypatch.setattr(coinalyze_data, '_NEXT_REQUEST_AT', 0)
    monkeypatch.setattr(coinalyze_data._SESSION, 'get', reply)
    with pytest.raises(requests.RequestException): coinalyze_data._get('exchanges')
    assert captured['allow_redirects'] is False


def test_treasury_xml_rejects_entity_expansion():
    from defusedxml.common import DefusedXmlException
    xml = '<!DOCTYPE feed [<!ENTITY secret SYSTEM "file:///private">]><feed>&secret;</feed>'
    with pytest.raises(DefusedXmlException):
        context_data.parse_treasury(xml, 'https://example.org')
