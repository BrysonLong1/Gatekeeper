# worker.py
from __future__ import annotations
import time
import traceback
import logging
from typing import Any, Dict, Optional

from db import get_conn

# Outbound senders
from services.sender_meta import send_to_meta, MetaSenderError
# from services.sender_ga4 import send_to_ga4, GA4SenderError

# Optional: centralized retry policy (you already have services/retry.py)
try:
    from services.retry import retrying, RetryError
    USE_RETRY_HELPER = True
except Exception:
    retrying = None  # type: ignore
    RetryError = Exception  # type: ignore
    USE_RETRY_HELPER = False

LOG = logging.getLogger("worker")
MAX_ATTEMPTS = 5  # final cap (matches retry helper default)

def _to_dead_letter(kind: str, payload: Dict[str, Any], error: str, attempts: int, context: Optional[Dict[str, Any]] = None):
    data = dict(payload)
    if context:
        # attach minimal context for debugging (request_id, dedupe_key, row_id, etc.)
        data["_ctx"] = context
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "insert into dead_letter(kind, payload, error, attempts) values (%s,%s,%s,%s)",
            (kind, data, error, attempts),
        )

def _exp_backoff_sleep(attempt: int):
    """
    attempt: 1..N -> sleeps ~ [1, 2, 4, 8, 16] with +25% jitter
    """
    base = 2 ** (attempt - 1)
    jitter = 0.25 * base
    time.sleep(base + jitter)

def _send_meta(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Meta CAPI expects a list of events. Normalize here.
    Raise MetaSenderError on any failure (sender handles HTTP/API/transport).
    """
    events = payload if isinstance(payload, list) else [payload]
    return send_to_meta(events)

# def _send_ga4(payload: Dict[str, Any]) -> Dict[str, Any]:
#     return send_to_ga4(payload, debug=False)

def _send_once(destination: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    if destination == "meta":
        return _send_meta(payload)
    # elif destination == "ga4":
    #     return _send_ga4(payload)
    raise RuntimeError(f"unknown_destination:{destination}")

def dispatch_outbound(destination: str, payload: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    RQ job entrypoint.
    Tries up to MAX_ATTEMPTS with exponential backoff on known transient errors,
    and writes a row to dead_letter on final failure.

    Args:
      destination: 'meta' | 'ga4' | ...
      payload:     already-transformed payload for that destination
      context:     optional dict with request_id, dedupe_key, row_id, etc. (for DLQ/debug)

    Returns:
      {"ok": True, "destination": ..., "resp": ...}
      or {"ok": False, "error": "...", "attempts": N}
    """
    # Known “retryable” exceptions
    RETRYABLE = (MetaSenderError,)  # add GA4SenderError when enabled

    # Path A: use centralized retry helper if available
    if USE_RETRY_HELPER and retrying is not None:
        try:
            resp = retrying(
                lambda: _send_once(destination, payload),
                retry_on=RETRYABLE,
                max_attempts=MAX_ATTEMPTS,
                base_seconds=1.0,
                factor=2.0,
                jitter=0.25,
                max_seconds=16.0,
            )
            return {"ok": True, "destination": destination, "resp": resp}
        except RetryError as re:  # type: ignore
            err = f"retry_error:{re}"
            LOG.error("DLQ after retries (%s): %s", destination, err)
            _to_dead_letter(destination, payload, str(re), MAX_ATTEMPTS, context=context)
            return {"ok": False, "error": str(re), "attempts": MAX_ATTEMPTS}
        except Exception as e:
            LOG.exception("Unexpected failure in worker (no retry): %s", e)
            _to_dead_letter(destination, payload, traceback.format_exc(), MAX_ATTEMPTS, context=context)
            return {"ok": False, "error": str(e), "attempts": MAX_ATTEMPTS}

    # Path B: lightweight internal loop (if retry helper isn’t available)
    attempt = 1
    while attempt <= MAX_ATTEMPTS:
        try:
            resp = _send_once(destination, payload)
            return {"ok": True, "destination": destination, "resp": resp}
        except RETRYABLE as e:
            if attempt >= MAX_ATTEMPTS:
                break
            LOG.warning("Retryable outbound error (attempt %s/%s): %s", attempt, MAX_ATTEMPTS, e)
            _exp_backoff_sleep(attempt)
            attempt += 1
            continue
        except Exception as e:
            # Unknown/non-retryable → DLQ immediately
            LOG.exception("Non-retryable outbound error: %s", e)
            _to_dead_letter(destination, payload, traceback.format_exc(), attempt, context=context)
            return {"ok": False, "error": str(e), "attempts": attempt}

    # Exhausted retries
    _to_dead_letter(destination, payload, "max_attempts_exhausted", MAX_ATTEMPTS, context=context)
    return {"ok": False, "error": "max_attempts_exhausted", "attempts": MAX_ATTEMPTS}

