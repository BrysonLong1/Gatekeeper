# middleware.py
from __future__ import annotations
import time
import uuid
from typing import Callable
from flask import Flask, g, request

REQUEST_ID_HEADER = "X-Request-Id"
SERVER_HEADER = "Gatekeeper/1.0"

def install_middleware(app: Flask, *, add_server_header: bool = True) -> None:
    """
    Adds:
      - request id (X-Request-Id) generation/propagation
      - request duration measurement (ms) stored on g
      - common response headers
    """
    @app.before_request
    def _req_start():
        g.request_start = time.time()
        rid = request.headers.get(REQUEST_ID_HEADER) or str(uuid.uuid4())
        g.request_id = rid

    @app.after_request
    def _resp_headers(resp):
        # timing
        start = getattr(g, "request_start", None)
        if start is not None:
            dur_ms = int((time.time() - start) * 1000)
            resp.headers["X-Response-Time"] = str(dur_ms)
        # request id
        rid = getattr(g, "request_id", None)
        if rid:
            resp.headers[REQUEST_ID_HEADER] = rid
        # server header
        if add_server_header:
            resp.headers.setdefault("Server", SERVER_HEADER)
        # no caching for API
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

def request_context_fields() -> dict:
    """
    Helper for logging: include request id, path, method, ip.
    """
    try:
        return {
            "request_id": getattr(g, "request_id", None),
            "path": request.path,
            "method": request.method,
            "ip": request.remote_addr,
        }
    except Exception:
        return {}
