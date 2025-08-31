#make sure the user has given consent for data processing
# consent.py
from __future__ import annotations
from typing import Any, Dict, List, Optional, Tuple, TypedDict
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import json
import logging
import os

from flask import Request  # only for type hints
from db import get_conn

# Optional cache (redis). If unavailable, we’ll noop cache.
try:
    from redis import Redis
    from config import REDIS_URL
    _redis: Optional[Redis] = Redis.from_url(REDIS_URL)
except Exception:
    _redis = None  # cache disabled

LOG = logging.getLogger("consent")

# -----------------------------------------------------------------------------
# REQUIRED DB OBJECTS (add to migrations/init_db.sql if you haven't already)
# -----------------------------------------------------------------------------
# create table if not exists user_consent (
#   id bigserial primary key,
#   user_key text unique,             -- stable key (stripe ids, external_id, hashed email/phone)
#   email_hash text,
#   phone_hash text,
#   status text not null,             -- 'granted' | 'denied'
#   purposes jsonb not null,          -- e.g. {"analytics": true, "ads": false, "attribution": true}
#   source text,                      -- 'web', 'ios', 'admin', 'gpc', etc.
#   effective_at timestamptz not null default now(),
#   expires_at timestamptz,
#   created_at timestamptz not null default now(),
#   updated_at timestamptz not null default now()
# );
# create unique index if not exists ux_user_consent_user_key on user_consent(user_key);
#
# create table if not exists consent_log (
#   id bigserial primary key,
#   user_key text,
#   action text not null,             -- 'grant' | 'revoke' | 'update' | 'auto_deny_gpc' | 'auto_deny_dnt'
#   purposes jsonb,
#   source text,
#   ip text,
#   ua text,
#   created_at timestamptz not null default now()
# );
# create index if not exists ix_consent_log_user_key on consent_log(user_key);

# -----------------------------------------------------------------------------
# Config
# -----------------------------------------------------------------------------
# Default purposes you care about. You can add/remove as needed.
DEFAULT_PURPOSES: List[str] = ["analytics", "ads", "attribution"]

# Global defaults (can be overridden via env):
CONSENT_DEFAULT = os.getenv("CONSENT_DEFAULT", "granted").lower()  # 'granted' or 'denied'
RESPECT_DNT = os.getenv("CONSENT_RESPECT_DNT", "true").lower() == "true"
RESPECT_GPC = os.getenv("CONSENT_RESPECT_GPC", "true").lower() == "true"

# Cache TTL (seconds) for consent lookups
CONSENT_CACHE_TTL = int(os.getenv("CONSENT_CACHE_TTL", "300"))

# -----------------------------------------------------------------------------
# Types
# -----------------------------------------------------------------------------
class ConsentMap(TypedDict, total=False):
    analytics: bool
    ads: bool
    attribution: bool

@dataclass
class ConsentDecision:
    allowed: bool                  # overall allow/deny for this event
    status: str                    # 'granted' | 'denied' | 'default_granted' | 'default_denied'
    purposes: ConsentMap           # granular purposes
    reason: str                    # explanation for logs
    matched_on: Dict[str, Any]     # which identifiers led to decision (user_key, email_hash, gpc, etc.)

# -----------------------------------------------------------------------------
# Helpers: request signals (GPC/DNT)
# -----------------------------------------------------------------------------
def _gpc_from_headers(headers: Dict[str, str]) -> bool:
    """
    Detect Global Privacy Control. Some clients send `Sec-GPC: 1`, some `GPC: 1`.
    """
    for k in ("Sec-GPC", "GPC", "Global-Privacy-Control"):
        v = headers.get(k) or headers.get(k.lower())
        if v and str(v).strip() == "1":
            return True
    return False

def _dnt_from_headers(headers: Dict[str, str]) -> bool:
    """
    DNT: 1 means "Do Not Track" (varying semantics; we honor if enabled).
    """
    v = headers.get("DNT") or headers.get("dnt")
    return bool(v and str(v).strip() == "1")

# -----------------------------------------------------------------------------
# Helpers: identity extraction
# -----------------------------------------------------------------------------
def _normalize_user_key(user_data: Dict[str, Any]) -> Optional[str]:
    """
    Priority order to produce a single stable key for consent lookup.
    """
    return (
        user_data.get("stripe_account_id")
        or user_data.get("stripe_customer_id")
        or user_data.get("external_id")
        or user_data.get("em")  # hashed email
        or user_data.get("ph")  # hashed phone
        or None
    )

def _user_hashes(user_data: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    return user_data.get("em"), user_data.get("ph")

# -----------------------------------------------------------------------------
# Cache
# -----------------------------------------------------------------------------
def _cache_get(user_key: str) -> Optional[Dict[str, Any]]:
    if not _redis:
        return None
    try:
        raw = _redis.get(f"consent:{user_key}")
        if not raw:
            return None
        return json.loads(raw)
    except Exception:
        return None

def _cache_set(user_key: str, doc: Dict[str, Any], ttl: int = CONSENT_CACHE_TTL) -> None:
    if not _redis:
        return
    try:
        _redis.setex(f"consent:{user_key}", ttl, json.dumps(doc))
    except Exception:
        pass

# -----------------------------------------------------------------------------
# DB access
# -----------------------------------------------------------------------------
def _get_user_consent_by_key(user_key: str) -> Optional[Dict[str, Any]]:
    # Cache first
    cached = _cache_get(user_key)
    if cached is not None:
        return cached

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            select user_key, status, purposes, source, effective_at, expires_at
            from user_consent
            where user_key = %s
            """,
            (user_key,),
        )
        row = cur.fetchone()
        if row:
            _cache_set(user_key, row)
        return row

def _upsert_user_consent(
    *,
    user_key: str,
    status: str,
    purposes: ConsentMap,
    source: str,
    expires_at: Optional[datetime] = None,
) -> None:
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            insert into user_consent (user_key, status, purposes, source, effective_at, expires_at)
            values (%s, %s, %s, %s, now(), %s)
            on conflict (user_key) do update
            set status = excluded.status,
                purposes = excluded.purposes,
                source = excluded.source,
                effective_at = now(),
                expires_at = excluded.expires_at,
                updated_at = now()
            """,
            (user_key, status, json.dumps(purposes), source, expires_at),
        )
    # Bust cache
    if _redis:
        try:
            _redis.delete(f"consent:{user_key}")
        except Exception:
            pass

def _log_consent(
    *,
    user_key: Optional[str],
    action: str,
    purposes: Optional[ConsentMap],
    source: Optional[str],
    ip: Optional[str],
    ua: Optional[str],
) -> None:
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            insert into consent_log (user_key, action, purposes, source, ip, ua)
            values (%s, %s, %s, %s, %s, %s)
            """,
            (user_key, action, json.dumps(purposes) if purposes else None, source, ip, ua),
        )

# -----------------------------------------------------------------------------
# Public API
# -----------------------------------------------------------------------------
def allow_event(app_event: Any, req: Optional[Request]) -> ConsentDecision:
    """
    Decide if an incoming event is allowed to be processed for your purposes.
    - Honors stored user choice
    - Optionally respects GPC/DNT signals
    - Falls back to a default (CONSENT_DEFAULT)

    Returns ConsentDecision with granular purposes + reason.
    """
    # 1) pull identifiers
    ev = app_event
    src = getattr(ev, "source", None) or (isinstance(ev, dict) and ev.get("source")) or "unknown"
    user_data = None
    if hasattr(ev, "user_data") and ev.user_data is not None:
        # Pydantic model: use model_dump if available
        try:
            user_data = ev.user_data.model_dump()
        except Exception:
            user_data = dict(ev.user_data)
    elif isinstance(ev, dict):
        user_data = ev.get("user_data", {})
    else:
        user_data = {}

    user_key = _normalize_user_key(user_data or {})
    em_hash, ph_hash = _user_hashes(user_data or {})

    # 2) browser signals (from req if provided)
    headers = {}
    ip = ua = None
    if req is not None:
        try:
            headers = {k: v for k, v in req.headers.items()}
            ip = req.remote_addr
            ua = req.headers.get("User-Agent")
        except Exception:
            pass

    gpc = RESPECT_GPC and _gpc_from_headers(headers)
    dnt = RESPECT_DNT and _dnt_from_headers(headers)

    # 3) stored consent?
    stored = _get_user_consent_by_key(user_key) if user_key else None

    # 4) compose decision
    purposes: ConsentMap = {k: (CONSENT_DEFAULT == "granted") for k in DEFAULT_PURPOSES}
    status = f"default_{CONSENT_DEFAULT}"
    reason = "default"

    if stored:
        # apply stored purposes
        db_purposes = stored.get("purposes") or {}
        for p in DEFAULT_PURPOSES:
            if p in db_purposes:
                purposes[p] = bool(db_purposes[p])
        status = stored.get("status", CONSENT_DEFAULT)
        reason = "stored_consent"

        # honor expiry
        exp = stored.get("expires_at")
        if exp:
            try:
                # psycopg dict-row returns datetime already
                if isinstance(exp, str):
                    # fallback parse
                    exp_dt = datetime.fromisoformat(exp.replace("Z", "+00:00"))
                else:
                    exp_dt = exp
                if exp_dt and datetime.now(timezone.utc) > exp_dt:
                    status = f"expired_{status}"
                    reason = "expired_stored_consent"
            except Exception:
                pass

    # 5) GPC / DNT overrides (deny tracking if signaled)
    matched_on: Dict[str, Any] = {"user_key": user_key, "em": em_hash, "ph": ph_hash, "gpc": gpc, "dnt": dnt}
    if gpc:
        for p in purposes:
            purposes[p] = False
        status = "denied"
        reason = "gpc_signal"
        _log_consent(user_key=user_key, action="auto_deny_gpc", purposes=purposes, source=src, ip=ip, ua=ua)
        return ConsentDecision(allowed=False, status=status, purposes=purposes, reason=reason, matched_on=matched_on)

    if dnt:
        # You can choose to only disable "ads" here; we disable all to be strict.
        for p in purposes:
            purposes[p] = False
        status = "denied"
        reason = "dnt_signal"
        _log_consent(user_key=user_key, action="auto_deny_dnt", purposes=purposes, source=src, ip=ip, ua=ua)
        return ConsentDecision(allowed=False, status=status, purposes=purposes, reason=reason, matched_on=matched_on)

    # 6) Final allow/deny decision: allow if any relevant purpose you use is True.
    # For ingestion, you might only need 'attribution' and basic audit logging.
    allowed = any(purposes.get(p, False) for p in DEFAULT_PURPOSES)

    return ConsentDecision(
        allowed=allowed,
        status=status if stored else status,  # already computed
        purposes=purposes,
        reason=reason,
        matched_on=matched_on,
    )

def grant_consent(
    *,
    user_key: str,
    purposes: Optional[ConsentMap] = None,
    source: str = "user",
    ttl_days: Optional[int] = None,
    ip: Optional[str] = None,
    ua: Optional[str] = None,
) -> None:
    """
    Grant consent for selected purposes (or all defaults if None).
    """
    if purposes is None:
        purposes = {p: True for p in DEFAULT_PURPOSES}
    expires_at = (datetime.now(timezone.utc) + timedelta(days=ttl_days)) if ttl_days else None
    _upsert_user_consent(user_key=user_key, status="granted", purposes=purposes, source=source, expires_at=expires_at)
    _log_consent(user_key=user_key, action="grant", purposes=purposes, source=source, ip=ip, ua=ua)

def revoke_consent(
    *,
    user_key: str,
    purposes: Optional[ConsentMap] = None,
    source: str = "user",
    ip: Optional[str] = None,
    ua: Optional[str] = None,
) -> None:
    """
    Revoke consent (set purposes false). If purposes is None, revoke all.
    """
    if purposes is None:
        purposes = {p: False for p in DEFAULT_PURPOSES}
    _upsert_user_consent(user_key=user_key, status="denied", purposes=purposes, source=source)
    _log_consent(user_key=user_key, action="revoke", purposes=purposes, source=source, ip=ip, ua=ua)

def update_consent(
    *,
    user_key: str,
    purposes: ConsentMap,
    source: str = "user",
    ip: Optional[str] = None,
    ua: Optional[str] = None,
) -> None:
    """
    Update specific purposes (merge behavior: overwrite supplied keys).
    Status is set to 'granted' if any True, else 'denied'.
    """
    status = "granted" if any(purposes.values()) else "denied"
    _upsert_user_consent(user_key=user_key, status=status, purposes=purposes, source=source)
    _log_consent(user_key=user_key, action="update", purposes=purposes, source=source, ip=ip, ua=ua)
