# utils/transform.py
from __future__ import annotations
from typing import Any, Dict
from schemas import AppEvent, UserData, CustomData

def to_unified(source: str, raw: Dict[str, Any]) -> AppEvent:
    """
    Normalize incoming payloads from different sources into a unified AppEvent.
    Supported sources:
      - team_event_lock_ios / team_event_lock_android
      - meta (Meta CAPI webhook/test event)
      - ga4  (GA4 Measurement Protocol / webhook)
    """
    if source in ("team_event_lock_ios", "team_event_lock_android"):
        # TEL app already sends unified schema
        return AppEvent(**raw)

    elif source == "meta":
        # Normalize Meta CAPI-like payload
        return AppEvent(
            source="meta",
            event_name=raw.get("event_name", "Unknown"),
            event_time=int(raw.get("event_time")),
            event_id=raw.get("event_id"),
            user_data=UserData(
                external_id=raw.get("user_data", {}).get("external_id"),
                em=raw.get("user_data", {}).get("em"),
                ph=raw.get("user_data", {}).get("ph"),
                ip=raw.get("user_data", {}).get("client_ip_address"),
                ua=raw.get("user_data", {}).get("client_user_agent"),
            ),
            custom_data=CustomData(
                value=raw.get("custom_data", {}).get("value"),
                currency=raw.get("custom_data", {}).get("currency"),
                order_id=raw.get("custom_data", {}).get("order_id"),
                content_ids=raw.get("custom_data", {}).get("content_ids"),
                content_type=raw.get("custom_data", {}).get("content_type"),
            ),
        )

    elif source == "ga4":
        # Normalize GA4 Measurement Protocol payload
        events = raw.get("events", [])
        first_event = events[0] if events else {}
        return AppEvent(
            source="ga4",
            event_name=first_event.get("name", "Unknown"),
            event_time=int(raw.get("timestamp_micros", 0)) // 1_000_000,
            event_id=None,
            user_data=UserData(
                external_id=raw.get("user_id"),
                client_id=raw.get("client_id"),
            ),
            custom_data=CustomData(
                value=first_event.get("params", {}).get("value"),
                currency=first_event.get("params", {}).get("currency"),
                order_id=first_event.get("params", {}).get("transaction_id"),
                items=first_event.get("params", {}).get("items"),
            ),
        )

    else:
        # Default passthrough — assumes raw is already AppEvent-shaped
        return AppEvent(**raw)