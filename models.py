# models.py
from __future__ import annotations
from typing import Any, Dict, Optional, Tuple
from db import get_conn

# ------------- Ingest -------------
def insert_event_ingest(*, source: str, event_name: str, user_key: Optional[str],
                        ts_epoch_seconds: int, dedupe_key: str, payload: Dict[str, Any]
                        ) -> Tuple[bool, Optional[int]]:
    """
    Idempotent write; returns (inserted, id). Duplicate -> (False, None).
    """
    sql = """
    insert into events_ingest (source, event_name, user_key, ts_utc, dedupe_key, payload)
    values (%s, %s, %s, to_timestamp(%s), %s, %s)
    on conflict (dedupe_key) do nothing
    returning id
    """
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, (source, event_name, user_key, ts_epoch_seconds, dedupe_key, payload))
        row = cur.fetchone()
        return (True, row["id"]) if row else (False, None)

def get_event_by_dedupe(dedupe_key: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("select * from events_ingest where dedupe_key=%s limit 1", (dedupe_key,))
        row = cur.fetchone()
        return row

# ------------- Orders / Payments -------------
def upsert_app_user(email: Optional[str], phone_e164: Optional[str],
                    email_hash: Optional[str], phone_hash: Optional[str]) -> int:
    sql = """
    insert into app_user (email, phone_e164, email_hash, phone_hash)
    values (%s,%s,%s,%s)
    on conflict (email) do update set phone_e164 = excluded.phone_e164
    returning id
    """
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, (email, phone_e164, email_hash, phone_hash))
        return cur.fetchone()["id"]

def create_order(*, external_order_id: str, event_id: int, user_id: Optional[int],
                 total_value: float, currency: str, promoter_id_hint: Optional[int]=None) -> int:
    sql = """
    insert into ticket_order (external_order_id, event_id, user_id, promoter_id_hint, total_value, currency)
    values (%s,%s,%s,%s,%s,%s)
    on conflict (external_order_id) do update
    set event_id = excluded.event_id,
        user_id = coalesce(ticket_order.user_id, excluded.user_id),
        total_value = excluded.total_value,
        currency = excluded.currency
    returning id
    """
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, (external_order_id, event_id, user_id, promoter_id_hint, total_value, currency))
        return cur.fetchone()["id"]

def create_payment(*, order_id: int, stripe_payment_intent_id: Optional[str],
                   stripe_charge_id: Optional[str], stripe_customer_id: Optional[str],
                   stripe_account_id: Optional[str], card_fingerprint: Optional[str],
                   card_last4: Optional[str], cardholder_name_raw: Optional[str],
                   amount: float, currency: str) -> int:
    sql = """
    insert into payment (order_id, stripe_payment_intent_id, stripe_charge_id, stripe_customer_id,
                         stripe_account_id, card_fingerprint, card_last4, cardholder_name_raw,
                         amount, currency, cardholder_name_norm)
    values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, norm_name(%s))
    on conflict (stripe_payment_intent_id) do update set
      stripe_charge_id = coalesce(excluded.stripe_charge_id, payment.stripe_charge_id),
      amount = excluded.amount,
      currency = excluded.currency
    returning id
    """
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, (order_id, stripe_payment_intent_id, stripe_charge_id, stripe_customer_id,
                          stripe_account_id, card_fingerprint, card_last4, cardholder_name_raw,
                          amount, currency, cardholder_name_raw))
        return cur.fetchone()["id"]

# ------------- Attribution -------------
def set_attribution(*, order_id: int, event_id: int, promoter_id: Optional[int],
                    method: str, confidence: float, matched_on: Dict[str, Any]) -> int:
    sql = """
    insert into attribution (order_id, event_id, promoter_id, method, confidence, matched_on)
    values (%s,%s,%s,%s,%s,%s)
    on conflict (order_id) do update set
      promoter_id = excluded.promoter_id,
      method = excluded.method,
      confidence = excluded.confidence,
      matched_on = excluded.matched_on
    returning id
    """
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, (order_id, event_id, promoter_id, method, confidence, matched_on))
        return cur.fetchone()["id"]

# ------------- Errors / DLQ -------------
def log_dead_letter(kind: str, payload: Dict[str, Any], error: str, attempts: int) -> int:
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "insert into dead_letter(kind, payload, error, attempts) values (%s,%s,%s,%s) returning id",
            (kind, payload, error, attempts),
        )
        return cur.fetchone()["id"]

def log_webhook_error(path: str, headers: Dict[str, Any], body: Dict[str, Any], error: str) -> int:
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "insert into webhook_error_log(path, headers, body, error) values (%s,%s,%s,%s) returning id",
            (path, headers, body, error),
        )
        return cur.fetchone()["id"]