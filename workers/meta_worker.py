# services/sender_meta.py
from __future__ import annotations
from typing import Any, Dict, List, Optional, Union
import json
import logging
import requests

from config import META_TOKEN, META_PIXEL_ID

# Optional: set via env; fall back to a recent, stable default
try:
    from config import META_API_VERSION  # e.g., "v20.0"
except Exception:
    META_API_VERSION = "v20.0"

_LOG = logging.getLogger("sender_meta")

_META_ENDPOINT = f"https://graph.facebook.com/{META_API_VERSION}/{META_PIXEL_ID}/events"

class MetaSenderError(RuntimeError):
    pass

def _headers() -> Dict[str, str]:
    return {
        "Content-Type": "application/json",
    }

def _redact(s: str) -> str:
    return s[:4] + "…" if s and len(s) > 8 else "****"

def _request_payload(
    events: List[Dict[str, Any]],
    *,
    test_event_code: Optional[str] = None,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {"data": events}
    if test_event_code:
        body["test_event_code"] = test_event_code
    return body

def send_to_meta(
    events: Union[List[Dict[str, Any]], Dict[str, Any]],
    *,
    test_event_code: Optional[str] = None,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """
    Send one or more Meta CAPI events.
    `events` may be:
      - a list of Meta event dicts, or
      - a single Meta event dict (will be wrapped in a list).

    Raises MetaSenderError on transport/API errors.
    Returns parsed JSON from Meta.
    """
    if not META_PIXEL_ID or not META_TOKEN:
        # Make this a hard fail in worker so you notice missing config
        raise MetaSenderError("META_PIXEL_ID or META_TOKEN not configured")

    if isinstance(events, dict):
        events = [events]

    if not events:
        return {"success": True, "message": "no_events"}

    body = _request_payload(events, test_event_code=test_event_code)
    params = {"access_token": META_TOKEN}

    try:
        resp = requests.post(
            _META_ENDPOINT,
            params=params,
            headers=_headers(),
            data=json.dumps(body),
            timeout=timeout,
        )
    except requests.RequestException as e:
        _LOG.error("Meta CAPI transport error: %s", e)
        raise MetaSenderError(f"transport_error: {e}") from e

    # Meta returns 200 even for partial errors; inspect body
    try:
        data = resp.json()
    except ValueError as e:
        _LOG.error("Meta CAPI non-JSON response (status %s): %s", resp.status_code, resp.text[:500])
        raise MetaSenderError(f"bad_response: status={resp.status_code}") from e

    if not resp.ok:
        _LOG.error("Meta CAPI HTTP %s: %s", resp.status_code, data)
        raise MetaSenderError(f"http_{resp.status_code}: {data}")

    # Meta success shape often includes { "events_received": N, "messages": [], "fbtrace_id": "…" }
    # Partial errors may appear under "error" or inside "messages"
    if "error" in data:
        _LOG.error("Meta CAPI API error: %s", data["error"])
        raise MetaSenderError(f"api_error: {data['error']}")

    return data