# auth.py
from __future__ import annotations
import os, hmac, hashlib, time
from typing import Optional
from flask import request
from redis import Redis
from config import HMAC_SECRET, APP_KEYS, REDIS_URL

_r = Redis.from_url(REDIS_URL)

# If RATE_LIMIT_PER_MIN isn't in config, fall back to 120/min
try:
    from config import RATE_LIMIT_PER_MIN as _CFG_RPM  # optional
except Exception:
    _CFG_RPM = int(os.getenv("RATE_LIMIT_PER_MIN", "120"))

def _consteq(a: bytes, b: bytes) -> bool:
    return hmac.compare_digest(a, b)

def verify_hmac() -> bool:
    """
    Require HMAC when HMAC_SECRET is set.
    Client must send:
      X-Timestamp: unix seconds
      X-Signature: hex( HMAC_SHA256(secret, b"{ts}.{raw_body}") )
    Reject if >5 min skew or signature mismatch.
    """
    if not HMAC_SECRET:
        return False  # DO NOT auto-allow when unset; caller must use App-Key instead

    ts = request.headers.get("X-Timestamp")
    sig = request.headers.get("X-Signature")
    if not ts or not sig:
        return False

    try:
        ts_i = int(ts)
    except ValueError:
        return False

    if abs(int(time.time()) - ts_i) > 300:
        return False

    raw = request.get_data() or b""
    # Build the exact bytes: f"{ts}.{raw_body}"
    msg = ts.encode("utf-8") + b"." + raw
    mac = hmac.new(HMAC_SECRET.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return _consteq(mac.encode("utf-8"), sig.encode("utf-8"))

def verify_app_key() -> Optional[str]:
    """
    Allow requests with a known X-App-Key (in APP_KEYS dict).
    Returns the app key if valid, else None.
    """
    key = request.headers.get("X-App-Key")
    if key and key in APP_KEYS:
        return key
    return None

def rate_limit(key: str, limit_per_min: Optional[int] = None) -> bool:
    """
    Sliding window per-minute limiter using Redis.
    Keyed by 'rl:{key}:{YYYYMMDDHHMM}'. Returns True if allowed.
    """
    limit = int(limit_per_min or _CFG_RPM)
    now = int(time.time())
    bucket = time.strftime("%Y%m%d%H%M", time.gmtime(now))
    rk = f"rl:{key}:{bucket}"

    pipe = _r.pipeline()
    pipe.incr(rk, 1)
    pipe.expire(rk, 120)  # keep the bucket ~2 minutes
    count, _ = pipe.execute()

    return int(count) <= limit