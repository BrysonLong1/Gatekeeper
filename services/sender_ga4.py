# services/sender_ga4.py
from __future__ import annotations
from typing import Any, Dict
import json
import logging
import requests

_LOG = logging.getLogger("sender_ga4")

# Put these in config.py and import them here
try:
    from config import GA4_MEASUREMENT_ID, GA4_API_SECRET
except Exception:
    GA4_MEASUREMENT_ID, GA4_API_SECRET = "", ""

_COLLECT = "https://www.google-analytics.com/mp/collect"
_DEBUG   = "https://www.google-analytics.com/debug/mp/collect"

class GA4SenderError(RuntimeError):
    pass

def send_to_ga4(
    payload: Dict[str, Any],
    *,
    debug: bool = False,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """
    Send a single GA4 Measurement Protocol payload.
    `payload` should match your GA4Payload model (client_id or user_id required).
    """
    if not GA4_MEASUREMENT_ID or not GA4_API_SECRET:
        raise GA4SenderError("GA4_MEASUREMENT_ID or GA4_API_SECRET not configured")

    endpoint = _DEBUG if debug else _COLLECT
    params = {
        "measurement_id": GA4_MEASUREMENT_ID,
        "api_secret": GA4_API_SECRET,
    }

    try:
        resp = requests.post(endpoint, params=params, data=json.dumps(payload), headers={"Content-Type": "application/json"}, timeout=timeout)
    except requests.RequestException as e:
        _LOG.error("GA4 transport error: %s", e)
        raise GA4SenderError(f"transport_error: {e}") from e

    # GA4 collect returns 204 No Content on success (no body).
    # The debug endpoint returns 200 + JSON diagnostics.
    if debug:
        try:
            data = resp.json()
        except ValueError as e:
            _LOG.error("GA4 debug non-JSON (status %s): %s", resp.status_code, resp.text[:500])
            raise GA4SenderError(f"bad_response: status={resp.status_code}") from e

        # Debug response contains validationMessages if issues
        if not resp.ok:
            _LOG.error("GA4 debug HTTP %s: %s", resp.status_code, data)
            raise GA4SenderError(f"http_{resp.status_code}: {data}")
        return data

    # Non-debug path:
    if resp.status_code not in (200, 204):
        _LOG.error("GA4 HTTP %s: %s", resp.status_code, resp.text[:500])
        raise GA4SenderError(f"http_{resp.status_code}")
    return {"success": True, "status": resp.status_code}
