# Validates the user input
# validator.py
from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
import hmac, hashlib, re

# ---------- Config ----------
SUPPORTED_EVENT_TYPES = {"ticket_cta_click", "rsvp_submit", "posh_event_snapshot"}
ALLOWED_SNAPSHOT_HOSTS = {"posh.vip", "www.posh.vip"}
CLOCK_SKEW_FUTURE = timedelta(minutes=5)   # allow small clock drift
EARLIEST_TS = datetime(2015, 1, 1, tzinfo=timezone.utc)

# Set this from env/secret manager in your app:
PROMOTER_HMAC_SECRET = b"CHANGE_ME_SUPER_SECRET"

# ---------- Models ----------
@dataclass
class Violation:
    code: str
    field: Optional[str]
    severity: str  # "error" or "warn"
    message: str

@dataclass
class ValidationResult:
    status: str              # "RED" | "YELLOW" | "GREEN"
    eligible: bool           # only GREEN is True
    violations: List[Violation]
    normalized: Dict[str, Any]

# ---------- Helpers ----------
ISO8601_Z_RE = re.compile(r"Z$")

def _parse_iso8601(ts: str) -> Optional[datetime]:
    try:
        # accept trailing Z
        ts = ISO8601_Z_RE.sub("+00:00", ts)
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None

def _is_allowed_snapshot_url(url: str) -> bool:
    try:
        u = urlparse(url)
        host = u.hostname or ""
        return u.scheme in {"http", "https"} and any(
            host == h or host.endswith("." + h) for h in ALLOWED_SNAPSHOT_HOSTS
        )
    except Exception:
        return False

def _to_decimal(x: Any) -> Optional[Decimal]:
    if x is None:
        return None
    try:
        return Decimal(str(x))
    except (InvalidOperation, ValueError):
        return None

def _too_future(dt: datetime) -> bool:
    return dt > (datetime.now(timezone.utc) + CLOCK_SKEW_FUTURE)

def _too_old(dt: datetime) -> bool:
    return dt < EARLIEST_TS

def _verify_promoter_sig(e: Dict[str, Any], secret: bytes = PROMOTER_HMAC_SECRET) -> Tuple[bool, Optional[str]]:
    """Expect promoter_id, event_id, sig_exp (ISO8601), promoter_sig (hex)."""
    pid = e.get("promoter_id")
    eid = e.get("event_id")
    sig = e.get("promoter_sig")
    exp = e.get("sig_exp")
    if not pid or not eid or not sig or not exp:
        return False, "missing_fields"

    exp_dt = _parse_iso8601(exp)
    if not exp_dt:
        return False, "bad_exp"
    if exp_dt < datetime.now(timezone.utc):
        return False, "expired"

    # Canonical string to sign; keep this stable!
    msg = f"{pid}|{eid}|{exp}".encode("utf-8")
    good = hmac.new(secret, msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, str(sig)):
        return False, "mismatch"
    return True, None

def _require_fields(e: Dict[str, Any], fields: List[str]) -> List[str]:
    return [f for f in fields if f not in e]

def _add_err(vs: List[Violation], code: str, field: Optional[str], msg: str):
    vs.append(Violation(code, field, "error", msg))

def _add_warn(vs: List[Violation], code: str, field: Optional[str], msg: str):
    vs.append(Violation(code, field, "warn", msg))

# ---------- Validators ----------
def validate_event(e: Dict[str, Any]) -> ValidationResult:
    """
    Traffic-light validator:
      - RED: reject (hard errors)
      - YELLOW: accept but ineligible (missing optional)
      - GREEN: fully valid and eligible
    Returns normalized payload with parsed/cleaned fields.
    """
    violations: List[Violation] = []
    normalized: Dict[str, Any] = {}

    # 0) Basic schema presence
    missing = _require_fields(e, ["schema_version", "event_type", "occurred_at", "event_id", "source"])
    if missing:
        for f in missing:
            _add_err(violations, "MISSING_REQUIRED", f, "Required field is missing")
        return ValidationResult("RED", False, violations, normalized)

    # 1) Common fields & types
    if e["event_type"] not in SUPPORTED_EVENT_TYPES:
        _add_err(violations, "BAD_EVENT_TYPE", "event_type", f"Unsupported event_type: {e['event_type']}")
        return ValidationResult("RED", False, violations, normalized)

    occ = _parse_iso8601(str(e["occurred_at"]))
    if not occ:
        _add_err(violations, "BAD_TIMESTAMP", "occurred_at", "Invalid ISO8601 timestamp")
        return ValidationResult("RED", False, violations, normalized)

    if _too_future(occ):
        _add_err(violations, "TS_IN_FUTURE", "occurred_at", "Timestamp too far in the future")
        return ValidationResult("RED", False, violations, normalized)

    if _too_old(occ):
        _add_warn(violations, "TS_VERY_OLD", "occurred_at", "Very old timestamp")

    normalized.update({
        "schema_version": int(e["schema_version"]),
        "event_type": e["event_type"],
        "occurred_at": occ.isoformat(),
        "event_id": str(e["event_id"]),
        "source": str(e["source"]),
    })

    # 2) Event-specific requireds + business checks
    et = e["event_type"]

    if et == "ticket_cta_click":
        need = _require_fields(e, ["session_id", "page_url"])
        if need:
            for f in need:
                _add_err(violations, "MISSING_REQUIRED", f, "Required field is missing")
            return ValidationResult("RED", False, violations, normalized)

        normalized["session_id"] = str(e["session_id"])
        normalized["page_url"] = str(e["page_url"])

        # promoter HMAC if present
        if "promoter_id" in e:
            ok, why = _verify_promoter_sig(e)
            if not ok:
                _add_err(violations, "BAD_PROMOTER_SIG", "promoter_sig", f"Invalid promoter signature ({why})")
                return ValidationResult("RED", False, violations, normalized)
            normalized["promoter_id"] = str(e["promoter_id"])
            normalized["sig_exp"] = str(e["sig_exp"])
            normalized["promoter_sig"] = str(e["promoter_sig"])

        # Optional context
        for opt in ("referrer", "user_agent"):
            if opt in e:
                normalized[opt] = str(e[opt])
        if "utm" in e and isinstance(e["utm"], dict):
            normalized["utm"] = {k: str(v) for k, v in e["utm"].items()}
        else:
            _add_warn(violations, "MISSING_OPTIONAL", "utm", "UTM object missing or not a dict")

    elif et == "rsvp_submit":
        need = _require_fields(e, ["session_id", "contact"])
        if need:
            for f in need:
                _add_err(violations, "MISSING_REQUIRED", f, "Required field is missing")
            return ValidationResult("RED", False, violations, normalized)

        normalized["session_id"] = str(e["session_id"])
        contact = e["contact"]
        if not isinstance(contact, dict) or not (contact.get("email") or contact.get("phone")):
            _add_err(violations, "BAD_CONTACT", "contact", "Must include email or phone")
            return ValidationResult("RED", False, violations, normalized)
        normalized["contact"] = {"email": contact.get("email"), "phone": contact.get("phone")}

        # Optional: promoter signature on RSVP
        if "promoter_id" in e:
            ok, why = _verify_promoter_sig(e)
            if not ok:
                _add_warn(violations, "BAD_PROMOTER_SIG", "promoter_sig", f"Invalid promoter signature ({why})")
            else:
                normalized["promoter_id"] = str(e["promoter_id"])
                normalized["sig_exp"] = str(e["sig_exp"])
                normalized["promoter_sig"] = str(e["promoter_sig"])

    elif et == "posh_event_snapshot":
        need = _require_fields(e, ["posh_url", "status", "tiers"])
        if need:
            for f in need:
                _add_err(violations, "MISSING_REQUIRED", f, "Required field is missing")
            return ValidationResult("RED", False, violations, normalized)

        posh_url = str(e["posh_url"])
        if not _is_allowed_snapshot_url(posh_url):
            _add_err(violations, "BAD_DOMAIN", "posh_url", "Snapshot URL not on allow-list")
            return ValidationResult("RED", False, violations, normalized)

        status = str(e["status"]).lower()
        if status not in {"draft", "published", "sold_out", "closed"}:
            _add_err(violations, "BAD_STATUS", "status", f"Unsupported status: {status}")
            return ValidationResult("RED", False, violations, normalized)

        tiers = e["tiers"]
        if not isinstance(tiers, list) or not tiers:
            _add_err(violations, "BAD_TIERS", "tiers", "tiers must be a non-empty list")
            return ValidationResult("RED", False, violations, normalized)

        norm_tiers = []
        for i, t in enumerate(tiers):
            if not isinstance(t, dict):
                _add_err(violations, "BAD_TIER_ITEM", f"tiers[{i}]", "tier must be an object")
                continue
            name = str(t.get("name", "")).strip()
            price = _to_decimal(t.get("price"))
            fee = _to_decimal(t.get("fee", 0))
            sold_out = bool(t.get("sold_out", False))
            if not name:
                _add_err(violations, "TIER_NAME_REQUIRED", f"tiers[{i}].name", "name required")
            if price is None or price < 0:
                _add_err(violations, "TIER_PRICE_INVALID", f"tiers[{i}].price", "price must be >= 0")
            if fee is None or fee < 0:
                _add_err(violations, "TIER_FEE_INVALID", f"tiers[{i}].fee", "fee must be >= 0")
            if price is not None and fee is not None and fee > price:
                _add_warn(violations, "FEE_GT_PRICE", f"tiers[{i}].fee", "fee greater than price")
            norm_tiers.append({
                "name": name,
                "price": str(price) if price is not None else None,
                "fee": str(fee) if fee is not None else None,
                "sold_out": sold_out
            })
        if any(v.severity == "error" and v.code.startswith("TIER_") for v in violations):
            return ValidationResult("RED", False, violations, normalized)

        normalized.update({"posh_url": posh_url, "status": status, "tiers": norm_tiers})

    # 3) Final classification
    has_error = any(v.severity == "error" for v in violations)
    if has_error:
        return ValidationResult("RED", False, violations, normalized)

    # If we have warnings → YELLOW (ingest but ineligible). No warnings → GREEN.
    has_warn = any(v.severity == "warn" for v in violations)
    if has_warn:
        return ValidationResult("YELLOW", False, violations, normalized)

    return ValidationResult("GREEN", True, violations, normalized)

# ---------- Convenience API ----------
def validate_for_http(e: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Example wrapper for a web endpoint (FastAPI/Flask style)."""
    res = validate_event(e)
    body = {
        "status": res.status,
        "eligible": res.eligible,
        "violations": [asdict(v) for v in res.violations],
        "normalized": res.normalized,
    }
    if res.status == "RED":
        # 422 Unprocessable Entity is a good fit for validation failures
        return 422, {"error": "validation_failed", **body}
    elif res.status == "YELLOW":
        return 200, {"warning": "partial", **body}
    else:
        return 200, body

# ---------- Quick smoke test ----------
if __name__ == "__main__":
    example = {
        "schema_version": 2,
        "event_type": "ticket_cta_click",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "event_id": "evt_whiteout_2025_09_05",
        "source": "site",
        "session_id": "s_123",
        "page_url": "https://fxbgsummers.com/whiteout",
        # promoter signature example (fill correctly to get GREEN)
        # "promoter_id": "pro_celine",
        # "sig_exp": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        # "promoter_sig": hmac.new(PROMOTER_HMAC_SECRET, f"pro_celine|evt_whiteout_2025_09_05|{(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}".encode(), hashlib.sha256).hexdigest(),
        "utm": {"source":"ig","campaign":"whiteout"}
    }
    code, out = validate_for_http(example)
    print(code, out)