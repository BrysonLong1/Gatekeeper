# services/retry.py
from __future__ import annotations
import random
import time
from typing import Callable, Iterable, Type, Tuple

class RetryError(RuntimeError):
    def __init__(self, last_exc: BaseException, attempts: int):
        super().__init__(f"Operation failed after {attempts} attempts: {last_exc}")
        self.last_exc = last_exc
        self.attempts = attempts

def exp_backoff_delays(
    *,
    base_seconds: float = 1.0,
    factor: float = 2.0,
    jitter: float = 0.25,
    max_seconds: float = 32.0,
    max_attempts: int = 5,
) -> Iterable[float]:
    """
    Yield sleep durations with exponential growth and jitter.
    attempt: 1..max_attempts (no sleep before the first try; sleep before retries).
    """
    delay = base_seconds
    for _ in range(1, max_attempts):
        # jitter ∈ [-jitter*delay, +jitter*delay]
        j = (random.random() * 2 - 1) * (jitter * delay)
        yield max(0.0, min(delay + j, max_seconds))
        delay = min(delay * factor, max_seconds)

def retrying(
    fn: Callable,
    *,
    retry_on: Tuple[Type[BaseException], ...],
    max_attempts: int = 5,
    base_seconds: float = 1.0,
    factor: float = 2.0,
    jitter: float = 0.25,
    max_seconds: float = 32.0,
):
    """
    Call `fn()` with exponential backoff on exceptions in `retry_on`.
    Returns fn()'s result or raises RetryError after max attempts.
    """
    try:
        return fn()
    except retry_on as first_exc:
        last_exc: BaseException = first_exc
        attempts = 1
        for sleep_s in exp_backoff_delays(
            base_seconds=base_seconds,
            factor=factor,
            jitter=jitter,
            max_seconds=max_seconds,
            max_attempts=max_attempts,
        ):
            attempts += 1
            time.sleep(sleep_s)
            try:
                return fn()
            except retry_on as e:
                last_exc = e
                continue
        raise RetryError(last_exc, attempts)
