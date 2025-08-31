# routes/health.py
from __future__ import annotations
import os
import time
from typing import Dict, Any

from flask import Blueprint, jsonify
from db import get_conn

# If you added Redis for queue/rate-limits
try:
    from redis import Redis
    from config import REDIS_URL
    _redis = Redis.from_url(REDIS_URL)  # lazy connection; ping at runtime
except Exception:
    _redis = None  # Redis not configured

bp = Blueprint("health", __name__)

BUILD_SHA = os.getenv("GIT_SHA", "unknown")
BUILD_TIME = os.getenv("BUILD_TIME", "unknown")
START_TIME = time.time()

def _check_db() -> Dict[str, Any]:
    """
    Fast read-only DB checks:
      1) SELECT 1
      2) Ensure the ingest table exists (schema sanity)
    """
    ok = False
    schema_ok = False
    err = None
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("select 1 as ok")
            row = cur.fetchone()
            ok = bool(row and (row.get("ok", row[0]) == 1))

            # verify key table for readiness (adjust if you renamed)
            cur.execute("select to_regclass('public.events_ingest')")
            exists = cur.fetchone()
            schema_ok = bool(exists and (exists.get("to_regclass", exists[0]) is not None))
    except Exception as e:
        err = str(e)
    return {"ok": ok and schema_ok, "db_ping": ok, "schema_ok": schema_ok, "error": err}

def _check_redis() -> Dict[str, Any]:
    """
    Lightweight Redis ping (if configured). Safe to skip if not using Redis.
    """
    if _redis is None:
        return {"configured": False, "ok": True}
    try:
        pong = _redis.ping()
        return {"configured": True, "ok": bool(pong)}
    except Exception as e:
        return {"configured": True, "ok": False, "error": str(e)}

@bp.get("/healthz")
def healthz():
    """
    Liveness: keep this dirt-cheap. If the process can serve requests, return 200.
    Add uptime + build info for quick sanity checks.
    """
    return jsonify({
        "ok": True,
        "uptime_sec": round(time.time() - START_TIME, 2),
        "build": {"sha": BUILD_SHA, "time": BUILD_TIME},
    })

@bp.get("/readyz")
def readyz():
    """
    Readiness: verify external deps. Return 503 if anything critical is down.
    Add more checks as you add dependencies (e.g., object storage, third-party APIs).
    """
    db = _check_db()
    redis = _check_redis()

    all_ok = db.get("ok", False) and redis.get("ok", True)
    status = 200 if all_ok else 503

    return jsonify({
        "ok": all_ok,
        "deps": {
            "db": db,
            "redis": redis,
        },
        "build": {"sha": BUILD_SHA, "time": BUILD_TIME},
        "uptime_sec": round(time.time() - START_TIME, 2),
    }), status