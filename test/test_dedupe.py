# test/test_dedupe.py
from __future__ import annotations
import types
from typing import Any, Dict, Optional
import utils.dedupe as dedupe

def test_build_key_stable_and_sensitive():
    k1 = dedupe.build_key("meta", "Purchase", "acct_1", 1710000000, event_id="E1", extra={"order_id": "O1"})
    k2 = dedupe.build_key("meta", "Purchase", "acct_1", 1710000000, event_id="E1", extra={"order_id": "O1"})
    assert k1 == k2  # deterministic

    k3 = dedupe.build_key("meta", "Purchase", "acct_1", 1710000001, event_id="E1", extra={"order_id": "O1"})
    assert k3 != k1  # timestamp change -> different key

def test_memory_duplicate_cycle():
    key = dedupe.build_key("meta", "Lead", "userX", 1710000000)
    assert dedupe.is_duplicate_memory(key) is False
    dedupe.mark_seen_memory(key)
    assert dedupe.is_duplicate_memory(key) is True

def test_db_idempotent_insert_with_fake_conn(monkeypatch):
    """
    Simulate first insert returns a new id, second returns duplicate (None).
    """
    calls = {"count": 0}

    class FakeCursor:
        def __init__(self):
            self._row = None
        def execute(self, sql, params):
            calls["count"] += 1
            # On first call, pretend it inserted and returned id=123
            if calls["count"] == 1:
                self._row = {"id": 123}
            else:
                self._row = None
        def fetchone(self):
            return self._row
    class FakeConn:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def cursor(self): return FakeCursor()

    # monkeypatch get_conn used inside utils.dedupe
    monkeypatch.setattr(dedupe, "get_conn", lambda: FakeConn(), raising=False)

    dkey, inserted, row_id = dedupe.check_then_insert_ingest(
        source="meta",
        event_name="Purchase",
        user_key="acct_1",
        ts_epoch_seconds=1710000000,
        event_id="E1",
        extra={"order_id": "O1"},
        payload={"ok": True},
        table="events_ingest",
    )
    assert inserted is True and row_id == 123

    # second time should be duplicate (memory or DB), inserted=False
    dkey2, inserted2, row_id2 = dedupe.check_then_insert_ingest(
        source="meta",
        event_name="Purchase",
        user_key="acct_1",
        ts_epoch_seconds=1710000000,
        event_id="E1",
        extra={"order_id": "O1"},
        payload={"ok": True},
        table="events_ingest",
    )
    assert dkey2 == dkey
    assert inserted2 is False and row_id2 is None
