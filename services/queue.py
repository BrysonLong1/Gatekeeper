# queue.py
from __future__ import annotations
from typing import Any, Dict
from rq import Queue
from redis import Redis
from config import REDIS_URL

# Connection & queue
_redis = Redis.from_url(REDIS_URL)
OUTBOUND_QUEUE_NAME = "outbound"
q = Queue(OUTBOUND_QUEUE_NAME, connection=_redis)

def enqueue_outbound(
    destination: str,
    payload: Dict[str, Any],
    *,
    job_timeout: str = "60s",
    result_ttl: int = 3600,
    failure_ttl: int = 7 * 86400,
) -> str:
    """
    Enqueue an outbound send job.
    Args:
      destination: 'meta' | 'ga4' | ...
      payload: normalized payload for that destination
    Returns:
      RQ job id
    """
    from worker import dispatch_outbound  # lazy import

    job = q.enqueue(
        dispatch_outbound,
        destination,
        payload,
        job_timeout=job_timeout,
        result_ttl=result_ttl,
        failure_ttl=failure_ttl,
    )
    return job.id