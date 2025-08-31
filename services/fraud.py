# fraud.py make sure the same ip is not being used for multiple accounts
from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime, timezone, timedelta
import hashlib, json, re
import redis

# ---- Config ----
R = redis.Redis.from_url("redis://localhost:6379/0")

DISPOSABLE_DOMAINS = {
    "mailinator.com","tempmail.com","guerrillamail.com","10minutemail.com",
    "yopmail.com","trashmail.com"
}
# Windows
CLICK_VELOCITY = (60, 30)       # 30 clicks / 60s per ip|ua
RSVP_VELOCITY  = (600, 12)      # 12 RSVPs / 10m per ip|ua
PROMOTER_SINGLE_DEVICE_CAP = 5  # max RSVPs for same promoter from one device per day
DEVICE_PROMOTER_SPREAD_CAP = 3  # max distinct promoters per device per hour

SCORE_THRESHOLDS = {
    "ALLOW": 0,
    "NO_CREDIT": 30,
    "CHALLENGE": 60,
    "BLOCK": 90,
}

# ---- Types ----
@dataclass
class RuleHit:
    code: str
    severity: str     # "low"|"med"|"high"|"critical"
    detail: str
    score: int

@dataclass
class FraudVerdict:
    action: str       # "ALLOW"|"NO_CREDIT"|"CHALLENGE"|"BLOCK"
    score: int
    hits: List[RuleHit]
    eligible: bool    # should this count for leaderboards/payouts?

# ---- Helpers ----
def _device_key(e: Dict[str, Any]) -> str:
    # coarse fingerprint; customize if you store device_fp
    parts = [e.get("ip"), e.get("user_agent"), e.get("session_id")]
    s = json.dumps(parts, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(s.encode()).hexdigest()

def _count_incr(key: str, ttl: int) -> int:
    pipe = R.pipeline()
    pipe.incr(key, 1)
    pipe.expire(key, ttl)
    val, _ = pipe.execute()
    return int(val)

def _sadd(key: str, member: str, ttl: int) -> int:
    pipe = R.pipeline()
    pipe.sadd(key, member)
    pipe.expire(key, ttl)
    added, _ = pipe.execute()
    return int(added)

def _domain(email: str) -> Optional[str]:
    m = re.search(r"@([A-Za-z0-9.-]+)$", email or "")
    return m.group(1).lower() if m else None

def _score_to_action(score: int) -> str:
    if score >= SCORE_THRESHOLDS["BLOCK"]: return "BLOCK"
    if score >= SCORE_THRESHOLDS["CHALLENGE"]: return "CHALLENGE"
    if score >= SCORE_THRESHOLDS["NO_CREDIT"]: return "NO_CREDIT"
    return "ALLOW"

# ---- Core ----
def evaluate_fraud(e: Dict[str, Any]) -> FraudVerdict:
    """
    Input: normalized event dict (after validator + dedupe).
    Output: FraudVerdict with action + hits. You can branch on event_type.
    """
    hits: List[RuleHit] = []
    score = 0
    et = e.get("event_type")
    dev = _device_key(e)
    ipua = f"{e.get('ip')}|{e.get('user_agent')}"

    # 1) Velocity limits
    if et == "ticket_cta_click":
        window, limit = CLICK_VELOCITY
        c = _count_incr(f"v:click:{ipua}", window)
        if c > limit:
            hits.append(RuleHit("CLICK_VELOCITY", "med", f"{c}>{limit} in {window}s", 20))
            score += 20

    if et == "rsvp_submit":
        window, limit = RSVP_VELOCITY
        c = _count_incr(f"v:rsvp:{ipua}", window)
        if c > limit:
            hits.append(RuleHit("RSVP_VELOCITY", "high", f"{c}>{limit} in {window}s", 40))
            score += 40

        # 2) Disposable email domains / phone patterns
        contact = (e.get("contact") or {})
        email = (contact.get("email") or "").lower()
        dom = _domain(email) if email else None
        if dom in DISPOSABLE_DOMAINS:
            hits.append(RuleHit("DISPOSABLE_EMAIL", "med", dom or "", 25))
            score += 25
        phone = (contact.get("phone") or "")
        if re.fullmatch(r"0{7,}|\+?1?555\d{7}", phone or ""):
            hits.append(RuleHit("FAKE_PHONE", "low", phone, 10))
            score += 10

        # 3) Promoter clustering (gaming)
        pid = e.get("promoter_id")
        if pid:
            # RSVPs for same promoter from same device (per day)
            cap = PROMOTER_SINGLE_DEVICE_CAP
            n = _count_incr(f"p:dev:{dev}:pid:{pid}", 24*3600)
            if n > cap:
                hits.append(RuleHit("PROMOTER_SINGLE_DEVICE", "high",
                                    f"{n}>{cap} RSVPs for {pid} from one device/day", 35))
                score += 35

            # Distinct promoters from a single device (per hour)
            added = _sadd(f"p:dev:{dev}:promoters:1h", pid, 3600)
            # size() is expensive; approximate by keeping a counter when added==1
            cnt = _count_incr(f"p:dev:{dev}:promoter_spread:1h", 3600) if added else int(R.get(f"p:dev:{dev}:promoter_spread:1h") or 0)
            if cnt > DEVICE_PROMOTER_SPREAD_CAP:
                hits.append(RuleHit("DEVICE_PROMOTER_SPREAD", "high",
                                    f"{cnt}>{DEVICE_PROMOTER_SPREAD_CAP} promoters/hour", 35))
                score += 35

    # 4) Signature misuse escalations (validator should already check)
    if "promoter_id" in e and e.get("promoter_sig_invalid"):
        hits.append(RuleHit("BAD_PROMOTER_SIG", "critical", "tampered signature", 60))
        score += 60

    # 5) Botty UA/referrer heuristics (lightweight)
    ua = (e.get("user_agent") or "").lower()
    ref = (e.get("referrer") or "")
    if et == "ticket_cta_click" and ("headless" in ua or "puppeteer" in ua):
        hits.append(RuleHit("HEADLESS_UA", "med", ua[:60], 25))
        score += 25
    if et == "ticket_cta_click" and not ref:
        hits.append(RuleHit("NO_REFERRER", "low", "empty referrer", 5))
        score += 5

    action = _score_to_action(score)
    eligible = action == "ALLOW"
    # If NO_CREDIT or CHALLENGE: you can still store the event but exclude from payouts/leaderboard.
    return FraudVerdict(action=action, score=score, hits=hits, eligible=eligible)

# Convenience for HTTP handlers
def fraud_for_http(e: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    v = evaluate_fraud(e)
    body = {
        "action": v.action,
        "score": v.score,
        "eligible": v.eligible,
        "hits": [asdict(h) for h in v.hits],
    }
    return 200, body