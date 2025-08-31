# test/test_validate.py
from __future__ import annotations
import time
import hmac
import hashlib
import pytest
from flask import Flask

from schemas import AppEvent, UserData
import auth  # your auth.py

def test_app_event_valid():
    evt = AppEvent(
        source="team_event_lock_ios",
        event_name="Purchase",
        event_time=1_710_000_000,
        user_data=UserData(external_id="u1"),
        custom_data={"value": 20.0, "currency": "USD", "order_id": "ORD1"},
    )
    assert evt.event_name == "Purchase"
    assert evt.user_data.external_id == "u1"

def test_app_event_invalid_missing_event_name():
    with pytest.raises(Exception):
        AppEvent(
            source="team_event_lock_ios",
            event_name="",
            event_time=1_710_000_000,
        )

def _sign(secret: str, ts: str, body_bytes: bytes) -> str:
    # must match auth.verify_hmac implementation: HMAC_SHA256(secret, f"{ts}.{raw_body}")
    msg = ts.encode("utf-8") + b"." + body_bytes
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()

def test_verify_hmac_valid(monkeypatch):
    app = Flask(__name__)
    secret = "topsecret"
    monkeypatch.setattr(auth, "HMAC_SECRET", secret, raising=False)

    body = b'{"hello":"world"}'
    ts = str(int(time.time()))
    sig = _sign(secret, ts, body)

    with app.test_request_context(
        "/webhooks/meta",
        method="POST",
        data=body,
        headers={"X-Timestamp": ts, "X-Signature": sig, "Content-Type": "application/json"},
    ):
        assert auth.verify_hmac() is True

def test_verify_hmac_invalid_signature(monkeypatch):
    app = Flask(__name__)
    secret = "topsecret"
    monkeypatch.setattr(auth, "HMAC_SECRET", secret, raising=False)

    body = b'{"hello":"world"}'
    ts = str(int(time.time()))
    bad_sig = "0"*64

    with app.test_request_context(
        "/webhooks/meta",
        method="POST",
        data=body,
        headers={"X-Timestamp": ts, "X-Signature": bad_sig, "Content-Type": "application/json"},
    ):
        assert auth.verify_hmac() is False
