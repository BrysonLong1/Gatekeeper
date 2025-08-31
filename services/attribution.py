# attribution.py – Decides “who/what gets credit” (campaign, source, referrer, last-touch rules).
# attribution.py
from __future__ import annotations
from typing import Optional, Dict, Any
import logging

from db import get_conn

LOG = logging.getLogger("attribution")

def resolve_promoter(user_key: Optional[str]) -> Optional[int]:
    """
    Given a user_key (stripe_account_id, customer_id, cardholder, external_id, etc.),
    look up the associated promoter_id in DB.
    
    Returns promoter_id (int) if found, else None.
    """
    if not user_key:
        return None

    sql = """
        SELECT promoter_id
        FROM promoters
        WHERE user_key = %s
        LIMIT 1
    """
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, (user_key,))
        row = cur.fetchone()
        return row["promoter_id"] if row else None

def record_attribution(event_id: int, promoter_id: Optional[int], extra: Optional[Dict[str, Any]] = None) -> None:
    """
    Write attribution row to DB for later reporting / payouts.
    """
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO event_attribution(event_id, promoter_id, extra)
            VALUES (%s, %s, %s)
            """,
            (event_id, promoter_id, extra),
        )
    LOG.info("Attribution recorded: event=%s promoter=%s", event_id, promoter_id)

def attribute_event(event: Dict[str, Any], row_id: int) -> Optional[int]:
    """
    High-level: Given an event dict (already validated/deduped) and its DB row_id,
    resolve promoter attribution and persist it.

    Returns promoter_id or None.
    """
    user_key = event.get("user_key") or event.get("user_data", {}).get("external_id")
    promoter_id = resolve_promoter(user_key)
    record_attribution(row_id, promoter_id, extra={"user_key": user_key})
    return promoter_id