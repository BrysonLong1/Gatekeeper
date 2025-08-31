# services/dualwrite.py
from __future__ import annotations
import json, os, time, random
from typing import Dict, Any, List, Optional

try:
    # psycopg (v3)
    import psycopg
    from psycopg.rows import dict_row
except Exception:  # pragma: no cover
    psycopg = None  # you can inject a conn in tests

try:
    from opentelemetry import trace  # type: ignore
    tracer = trace.get_tracer("gatekeeper.dualwrite")
except Exception:  # pragma: no cover
    class _NoTracer:
        def start_as_current_span(self, *_a, **_k):
            from contextlib import contextmanager
            @contextmanager
            def cm(): yield
            return cm()
    tracer = _NoTracer()

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

from services import metrics  # use your existing metrics helpers

# ------------ Config ------------

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/app")
DUALWRITE_DEFAULT_SINKS = [s for s in os.getenv("DUALWRITE_SINKS", "http_partner").split(",") if s]

# HTTP sink config
HTTP_PARTNER_URL = os.getenv("HTTP_PARTNER_URL", "https://partner.example.com/intake")
HTTP_TIMEOUT_SECS = float(os.getenv("HTTP_TIMEOUT_SECS", "5"))
HTTP_IDEMPOTENCY_HEADER = os.getenv("HTTP_IDEMPOTENCY_HEADER", "Idempotency-Key")

# Retry/backoff
DUALWRITE_MAX_RETRIES = int(os.getenv("DUALWRITE_MAX_RETRIES", "8"))
DUALWRITE_BASE_BACKOFF = float(os.getenv("DUALWRITE_BASE_BACKOFF", "0.5"))  # seconds
DUALWRITE_BACKOFF_CAP = float(os.getenv("DUALWRITE_BACKOFF_CAP", "60"))     # seconds
OUTBOX_BATCH_SIZE = int(os.getenv("OUTBOX_BATCH_SIZE", "200"))

# ------------ Sink interface ------------

class RetryableError(Exception):
    pass

class FatalError(Exception):
    pass

class Sink:
    name: str
    def write(self, payload: Dict[str, Any], key: str, ctx: Dict[str, Any]) -> None:
        """On success return None. Raise RetryableError or FatalError on failure."""
        raise NotImplementedError

class HttpPartnerSink(Sink):
    name = "http_partner"
    def __init__(self, url: str = HTTP_PARTNER_URL, timeout: float = HTTP_TIMEOUT_SECS):
        if requests is None:
            raise FatalError("requests library not available")
        self.url = url
        self.timeout = timeout

    def write(self, payload: Dict[str, Any], key: str, ctx: Dict[str, Any]) -> None:
        headers = {
            "Content-Type": "application/json",
            HTTP_IDEMPOTENCY_HEADER: key,
        }
        # Optional: HMAC signing if you store a secret under ctx.get("partner_hmac")
        # if secret := ctx.get("partner_hmac"):
        #     headers["X-Signature"] = compute_hmac(secret, payload)

        try:
            resp = requests.post(self.url, data=json.dumps(payload), headers=headers, timeout=self.timeout)
        except requests.Timeout as e:
            raise RetryableError(f"timeout: {e}")
        except requests.RequestException as e:
            # network/dns/transient -> retry
            raise RetryableError(f"req_exc: {e}")

        # 2xx = success
        if 200 <= resp.status_code < 300:
            return
        # 429/5xx = retryable
        if resp.status_code in (429, 500, 502, 503, 504):
            raise RetryableError(f"http_{resp.status_code}: {resp.text[:200]}")
        # 4xx = usually fatal (bad schema, auth, etc.)
        raise FatalError(f"http_{resp.status_code}: {resp.text[:200]}")

SINKS: Dict[str, Sink] = {
    "http_partner": HttpPartnerSink(),
    # "warehouse": WarehouseSink(...),  # add your second sink when ready
}

# ------------ Public API ------------

def plan_sinks(meta: Dict[str, Any]) -> List[str]:
    """
    Decide which sinks to fan-out to for this event.
    Prefer partner-specific config; fallback to env default.
    """
    return meta.get("sinks") or DUALWRITE_DEFAULT_SINKS

def idempotency_key(event_id: str, sink: str) -> str:
    return f"{event_id}:{sink}"

def enqueue(event: Dict[str, Any], meta: Dict[str, Any], db_conn=None) -> int:
    """
    Create one outbox row per sink. Returns number enqueued (dedup safe).
    """
    sinks = plan_sinks(meta)
    event_id = event.get("id") or event.get("event_id")
    if not event_id:
        raise ValueError("event must include id or event_id")
    payload = json.dumps(event, separators=(",", ":"), ensure_ascii=False)

    created = 0
    with get_conn(db_conn) as conn, conn.cursor() as cur:
        for sink in sinks:
            key = idempotency_key(event_id, sink)
            cur.execute(
                """
                insert into outbox (event_id, sink, key, payload, status)
                values (%s, %s, %s, %s::jsonb, 'pending')
                on conflict (key) do nothing
                """,
                (event_id, sink, key, payload),
            )
            if cur.rowcount > 0:
                created += 1
                metrics.inc("dualwrite_outbox_enqueued_total", sink=sink)
    return created

# ------------ Worker helpers (used by workers/dualwrite_worker.py) ------------

def fetch_batch(db_conn=None, limit: int = OUTBOX_BATCH_SIZE):
    sql = """
    update outbox
       set status='delivering',
           updated_at=now()
     where id in (
        select id from outbox
         where status='pending'
           and next_attempt_at <= now()
         order by next_attempt_at, id
         limit %s
         for update skip locked
     )
    returning id, event_id, sink, key, payload, attempt
    """
    with get_conn(db_conn) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, (limit,))
            rows = cur.fetchall()
    return rows

def mark_success(row_id: int, db_conn=None):
    with get_conn(db_conn) as conn, conn.cursor() as cur:
        cur.execute("delete from outbox where id = %s", (row_id,))
    metrics.inc("dualwrite_success_total")

def mark_retry(row_id: int, attempt: int, err: str, db_conn=None):
    backoff = min(DUALWRITE_BACKOFF_CAP, DUALWRITE_BASE_BACKOFF * (2 ** attempt))
    # jitter 0.8..1.2
    backoff *= (0.8 + 0.4 * random.random())
    with get_conn(db_conn) as conn, conn.cursor() as cur:
        cur.execute(
            """
            update outbox
               set status='pending',
                   attempt=%s,
                   next_attempt_at=now() + (%s || ' seconds')::interval,
                   last_error=%s,
                   updated_at=now()
             where id=%s
            """,
            (attempt, backoff, err[:500], row_id),
        )
    metrics.inc("dualwrite_retry_total")

def move_to_dlq(row: Dict[str, Any], err: str, incident: Optional[str] = None, db_conn=None):
    with get_conn(db_conn) as conn, conn.cursor() as cur:
        cur.execute(
            """insert into outbox_dlq (event_id, sink, key, payload, attempts, error, incident)
               values (%s,%s,%s,%s::jsonb,%s,%s,%s)""",
            (row["event_id"], row["sink"], row["key"], row["payload"], row["attempt"] + 1, err[:1000], incident),
        )
        cur.execute("delete from outbox where id = %s", (row["id"],))
    metrics.inc("dualwrite_dead_letter_total", sink=row["sink"])

def deliver_row(row: Dict[str, Any], ctx: Dict[str, Any]) -> None:
    sink_name = row["sink"]
    sink = SINKS.get(sink_name)
    if sink is None:
        raise FatalError(f"unknown sink: {sink_name}")

    payload = row["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)

    with tracer.start_as_current_span("dualwrite.deliver") as span:
        try:
            if hasattr(span, "set_attribute"):
                span.set_attribute("sink", sink_name)
                span.set_attribute("attempt", row["attempt"] + 1)
                span.set_attribute("key", row["key"])
            sink.write(payload, row["key"], ctx)
        except RetryableError as e:
            raise
        except FatalError as e:
            raise
        except Exception as e:
            # unknown errors treated as retryable by default
            raise RetryableError(f"unexpected: {e}")

# ------------ DB util ------------

def get_conn(existing=None):
    if existing is not None:
        return existing
    if psycopg is None:
        raise RuntimeError("psycopg not installed; set up DB or pass a connection")
    return psycopg.connect(DATABASE_URL)