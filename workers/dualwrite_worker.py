# workers/dualwrite_worker.py
from __future__ import annotations
import os, time, traceback
from typing import Dict, Any

from services import dualwrite, metrics

POLL_INTERVAL = float(os.getenv("OUTBOX_POLL_INTERVAL", "1.0"))
MAX_RETRIES   = int(os.getenv("DUALWRITE_MAX_RETRIES", "8"))
INCIDENT_TAG  = os.getenv("INCIDENT_TAG")  # e.g., "INC-4821"

def run_once(ctx: Dict[str, Any] | None = None, db_conn=None) -> int:
    """
    Processes one batch. Returns number of rows handled.
    """
    ctx = ctx or {}
    rows = dualwrite.fetch_batch(db_conn=db_conn)
    if not rows:
        return 0

    for row in rows:
        try:
            dualwrite.deliver_row(row, ctx)
        except dualwrite.RetryableError as e:
            err = str(e)
            attempt = row["attempt"] + 1
            if attempt >= MAX_RETRIES:
                dualwrite.move_to_dlq(row, f"max_retries: {err}", incident=INCIDENT_TAG, db_conn=db_conn)
            else:
                dualwrite.mark_retry(row["id"], attempt, err, db_conn=db_conn)
            continue
        except dualwrite.FatalError as e:
            dualwrite.move_to_dlq(row, f"fatal: {e}", incident=INCIDENT_TAG, db_conn=db_conn)
            continue
        except Exception as e:
            # unknown -> retry path
            tb = traceback.format_exc()[:1000]
            dualwrite.mark_retry(row["id"], row["attempt"] + 1, f"unexpected: {e} {tb}", db_conn=db_conn)
            continue

        # Success
        dualwrite.mark_success(row["id"], db_conn=db_conn)
        metrics.inc("dualwrite_delivered_total", sink=row["sink"])
    return len(rows)

def main():
    print("[dualwrite-worker] starting…")
    while True:
        handled = run_once()
        if handled == 0:
            time.sleep(POLL_INTERVAL)

if __name__ == "__main__":
    main()