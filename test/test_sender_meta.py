# test/test_sender_meta.py
from __future__ import annotations
from typing import Any, Dict
import json
import types
import pytest

import services.sender_meta as sender_meta

class _MockResp:
    def __init__(self, status_code=200, body: Dict[str, Any] | None = None):
        self.status_code = status_code
        self._body = body or {"events_received": 1}
        self.ok = 200 <= status_code < 300
        self.text = json.dumps(self._body)
    def json(self):
        return self._body

def test_send_to_meta_success(monkeypatch):
    # Configure pixel/token/version
    monkeypatch.setattr(sender_meta, "META_PIXEL_ID", "1234567890", raising=False)
    monkeypatch.setattr(sender_meta, "META_TOKEN", "test_token", raising=False)
    monkeypatch.setattr(sender_meta, "META_API_VERSION", "v20.0", raising=False)

    captured = {}
    def fake_post(url, params=None, headers=None, data=None, timeout=None):
        captured["url"] = url
        captured["params"] = params
        captured["headers"] = headers
        captured["data"] = data
        captured["timeout"] = timeout
        return _MockResp(200, {"events_received": 1, "fbtrace_id": "abc"})

    monkeypatch.setattr(sender_meta.requests, "post", fake_post)

    evt = {
        "event_name": "Purchase",
        "event_time": 1710000000,
        "action_source": "app",
        "user_data": {"external_id": "u1"},
        "custom_data": {"value": 20.0, "currency": "USD"},
    }

    res = sender_meta.send_to_meta([evt])

    assert res.get("events_received") == 1
    assert "graph.facebook.com/v20.0/1234567890/events" in captured["url"]
    assert captured["params"]["access_token"] == "test_token"

    body = json.loads(captured["data"])
    assert isinstance(body.get("data"), list) and body["data"][0]["event_name"] == "Purchase"

def test_send_to_meta_api_error(monkeypatch):
    monkeypatch.setattr(sender_meta, "META_PIXEL_ID", "123", raising=False)
    monkeypatch.setattr(sender_meta, "META_TOKEN", "tok", raising=False)
    monkeypatch.setattr(sender_meta, "META_API_VERSION", "v20.0", raising=False)

    def fake_post(url, params=None, headers=None, data=None, timeout=None):
        return _MockResp(200, {"error": {"message": "bad stuff"}})

    monkeypatch.setattr(sender_meta.requests, "post", fake_post)

    with pytest.raises(sender_meta.MetaSenderError):
        sender_meta.send_to_meta([{"event_name": "Purchase", "event_time": 1710000000, "user_data": {}}])

def test_send_to_meta_missing_config(monkeypatch):
    # Unset config to trigger hard fail
    monkeypatch.setattr(sender_meta, "META_PIXEL_ID", "", raising=False)
    monkeypatch.setattr(sender_meta, "META_TOKEN", "", raising=False)

    with pytest.raises(sender_meta.MetaSenderError):
        sender_meta.send_to_meta([{"event_name": "Lead", "event_time": 1710000000, "user_data": {}}])
