# routes/intake.py
from __future__ import annotations
from flask import Blueprint, request, jsonify
from db import get_conn
from auth import verify_hmac, verify_app_key, rate_limit

# --- Prefer your existing services if they exist ---
try:
    from services.validator import validate_meta  # expected to return dict or model
except Exception:
    # Minimal fallback validator (Pydantic-less) for MVP
    def validate_meta(payload: dict):
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        if not payload.get("event_name"):
            raise ValueError("event_name is required")
        if not payload.get("event_time"):
            raise ValueError("event_time is required (unix seconds)")
        payload.setdefault("user_data", {})
        return payload

try:
    from utilis.dedupe import build_key as dedupe_key
except Exception:
    # Minimal fallback dedupe: sha256(source|event_name|user_key|ts)
    import hashlib
    def dedupe_key(source: str, event_name: str, user_key: str | None, ts) -> str:
        base = f"{source}|{event_name}|{user_key or ''}|{ts}"
        return hashlib.sha256(base.encode("utf-8")).hexdigest()

bp = Blueprint("intake", __name__)

def _extract_user_key(user_data: dict) -> str | None:
    """
    Promoter-matching friendly priority:
    1) stripe_account_id
    2) stripe_customer_id
    3) cardholder_name
    4) external_id / em / ph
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

@bp.post("/webhooks/meta")
def meta_webhook():
    """
    Accepts a unified event payload, validates, computes a dedupe key,
    idempotently inserts into `events`, returns accepted/duplicate.
    """

    # ---- AUTH (App-Key OR HMAC) ----
    app_key = verify_app_key()
    if not app_key and not verify_hmac():
        return jsonify({"error": "unauthorized"}), 401

    # ---- RATE LIMIT (per app-key, else per IP) ----
    rl_key = f"app:{app_key}" if app_key else f"ip:{request.remote_addr or 'unknown'}"
    if not rate_limit(rl_key):
        return jsonify({"error": "rate_limited"}), 429

    # ---- Parse JSON AFTER auth passes ----
    payload = request.get_json(force=True, silent=True) or {}

    # 1) validate
    try:
        ev = validate_meta(payload)
    except Exception as e:
        return jsonify({"error": "validation_failed", "details": str(e)}), 400

    # ev may be a dict or a model; normalize access
    event_name = ev["event_name"] if isinstance(ev, dict) else getattr(ev, "event_name")
    event_time = ev["event_time"] if isinstance(ev, dict) else getattr(ev, "event_time")
    user_data  = ev.get("user_data", {}) if isinstance(ev, dict) else getattr(ev, "user_data", {}) or {}
    source     = (ev.get("source") if isinstance(ev, dict) else getattr(ev, "source", None)) or "meta"

    # 2) dedupe key using promoter-friendly user key
    user_key = _extract_user_key(user_data)
    dkey = dedupe_key(source=source, event_name=event_name, user_key=user_key, ts=event_time)

    # 3) idempotent insert
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO events (source, event_name, user_key, ts_utc, dedupe_key, payload)
            VALUES (%s, %s, %s, to_timestamp(%s), %s, %s)
            ON CONFLICT (dedupe_key) DO NOTHING
            RETURNING id
            """,
            (source, event_name, user_key, event_time, dkey, payload),
        )
        row = cur.fetchone()

    if not row:
        # already seen
        return jsonify({"status": "duplicate", "dedupe_key": dkey}), 200

    # (Optional) enqueue to worker for outbound:
    # from queue import enqueue_outbound
    # enqueue_outbound("meta", payload)

    return jsonify({"status": "accepted", "id": row["id"], "dedupe_key": dkey}), 202
