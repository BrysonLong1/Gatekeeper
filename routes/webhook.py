# routes/webhooks.py
from __future__ import annotations
from typing import Any, Dict
from flask import Blueprint, request, jsonify

from auth import verify_hmac, verify_app_key, rate_limit
from utils.transform import to_unified
from utils.dedupe import check_then_insert_ingest
from models import log_webhook_error

# Prefer your service validator if available
try:
    from services.validator import validate_meta  # your custom validator
except Exception:
    validate_meta = None  # we'll rely on Pydantic model validation (schemas.AppEvent)

bp = Blueprint("webhooks", __name__)

def _detect_source(payload: Dict[str, Any]) -> str:
    """
    Determine event source. Priority:
      1) explicit header X-Source
      2) payload["source"]
      3) fallback to 'meta' if endpoint is /webhooks/meta
    """
    hdr = request.headers.get("X-Source")
    if hdr:
        return hdr
    if isinstance(payload, dict) and payload.get("source"):
        return str(payload["source"])
    # path-aware fallback
    if request.path.endswith("/meta"):
        return "meta"
    if request.path.endswith("/ga4"):
        return "ga4"
    return "team_event_lock_ios"

def _extract_user_key(user_data: Dict[str, Any]) -> str | None:
    """
    Promoter-friendly priority for dedupe/user_key:
    stripe_account_id > stripe_customer_id > cardholder_name > external_id/em/ph
    """
    return (
        user_data.get("stripe_account_id")
        or user_data.get("stripe_customer_id")
        or user_data.get("cardholder_name")
        or user_data.get("external_id")
        or user_data.get("em")
        or user_data.get("ph")
        or None
    )

def _auth_and_rate_limit() -> tuple[bool, tuple[Dict[str, Any], int] | None, str]:
    """
    Returns (ok, response, rl_key)
      - ok: True if authorized and under rate limit
      - response: (json_body, status_code) to return immediately if not ok
      - rl_key: rate-limit key used (for logs/metrics)
    """
    # Auth: require either App-Key or HMAC
    app_key = verify_app_key()
    if not app_key and not verify_hmac():
        return False, ({"error": "unauthorized"}, 401), "unauth"

    # Rate limit per app-key (preferred) or per-IP
    rl_key = f"app:{app_key}" if app_key else f"ip:{request.remote_addr or 'unknown'}"
    if not rate_limit(rl_key):
        return False, ({"error": "rate_limited"}, 429), rl_key

    return True, None, rl_key

def _handle_event(payload: Dict[str, Any]) -> tuple[Dict[str, Any], int]:
    """
    Core pipeline: normalize -> validate -> dedupe+persist -> enqueue (optional)
    """
    source = _detect_source(payload)

    # Normalize to unified AppEvent (Pydantic model)
    from schemas import AppEvent
    app_event = to_unified(source, payload)

    # Optional: run your custom business validator if present
    if validate_meta is not None:
        # Pass dict to your validator
        validate_meta(app_event.model_dump(mode="json"))

    # Build dedupe inputs
    user_key = _extract_user_key((app_event.user_data or {}).model_dump() if hasattr(app_event.user_data, "model_dump") else dict(app_event.user_data or {}))

    # Persist idempotently (events_ingest)
    dkey, inserted, row_id = check_then_insert_ingest(
        source=app_event.source,
        event_name=app_event.event_name,
        user_key=user_key,
        ts_epoch_seconds=app_event.event_time,
        event_id=app_event.event_id,
        extra=(app_event.custom_data.model_dump() if app_event.custom_data else None),
        payload=app_event.model_dump(mode="json"),
        table="events_ingest",  # change if you use a different table
    )

    if not inserted:
        return {"status": "duplicate", "dedupe_key": dkey}, 200

    # Optional: enqueue outbound to Meta/GA4 via worker (uncomment when ready)
    # from queue import enqueue_outbound
    # if source in ("team_event_lock_ios", "team_event_lock_android"):
    #     from services.transform import to_meta  # implement a to_meta(AppEvent) if you want
    #     enqueue_outbound("meta", to_meta(app_event))
    # elif source == "ga4":
    #     from services.transform import to_ga4
    #     enqueue_outbound("ga4", to_ga4(app_event))

    return {"status": "accepted", "id": row_id, "dedupe_key": dkey}, 202

def _safe_json():
    try:
        return request.get_json(force=True, silent=False)
    except Exception:
        # We still want to record the raw body in webhook_error_log
        return None

# ----- Endpoints -----

@bp.post("/webhooks/meta")
def webhooks_meta():
    ok, resp, rl_key = _auth_and_rate_limit()
    if not ok:
        return jsonify(resp[0]), resp[1]

    payload = _safe_json()
    if not isinstance(payload, dict):
        log_webhook_error(request.path, dict(request.headers), {"raw": request.get_data(as_text=True)}, "invalid_json")
        return jsonify({"error": "invalid_json"}), 400

    try:
        body, code = _handle_event(payload)
        return jsonify(body), code
    except Exception as e:
        # Log and return 400 to avoid retries storming
        log_webhook_error(request.path, dict(request.headers), payload, str(e))
        return jsonify({"error": "bad_request", "details": str(e)}), 400

@bp.post("/webhooks/ga4")
def webhooks_ga4():
    ok, resp, rl_key = _auth_and_rate_limit()
    if not ok:
        return jsonify(resp[0]), resp[1]

    payload = _safe_json()
    if not isinstance(payload, dict):
        log_webhook_error(request.path, dict(request.headers), {"raw": request.get_data(as_text=True)}, "invalid_json")
        return jsonify({"error": "invalid_json"}), 400

    try:
        # Force-source 'ga4' if caller didn't set it
        payload.setdefault("source", "ga4")
        body, code = _handle_event(payload)
        return jsonify(body), code
    except Exception as e:
        log_webhook_error(request.path, dict(request.headers), payload, str(e))
        return jsonify({"error": "bad_request", "details": str(e)}), 400