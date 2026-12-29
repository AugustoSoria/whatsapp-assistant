"""
Usage limits per IP and per session, in memory (sliding window).

In memory is enough because the server runs as a single process (the worker assumes it too). Several
processes or replicas would need a shared store such as Redis.
"""

import math
import threading
import time
from collections import deque

from fastapi import HTTPException, Request

from app.config import get_settings


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_seconds: float, now: float | None = None) -> float | None:
        """Records a use. None if allowed; otherwise the seconds to wait (and the attempt does not count)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - window_seconds:
                hits.popleft()
            if len(hits) >= limit:
                return hits[0] + window_seconds - now
            hits.append(now)
            if len(self._hits) > 10_000:  # forget keys that went quiet, so memory does not grow forever
                for stale in [k for k, h in self._hits.items() if not h or h[-1] <= now - 3600]:
                    del self._hits[stale]
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def client_ip(request: Request) -> str:
    """
    The visitor's IP. With CLIENT_IP_HEADER set (for example CloudFront-Viewer-Address), it is read from that
    header, which is only safe if the server cannot be reached without going through that proxy.
    """
    header = get_settings().client_ip_header
    if header and (value := request.headers.get(header)):
        value = value.split(",")[0].strip()
        if value.startswith("["):  # "[IPv6]:port"
            return value[1:].split("]", 1)[0]
        if value.count(":") == 1:  # "IPv4:port"
            return value.rsplit(":", 1)[0]
        return value  # IPv4, or IPv6 without a port
    return request.client.host if request.client else "unknown"


def enforce(key: str, limit: int, window_seconds: int) -> None:
    if limit <= 0:
        return
    wait = limiter.hit(key, limit, window_seconds)
    if wait is not None:
        minutes = math.ceil(wait / 60)
        when = "in a minute" if minutes <= 1 else f"in {minutes} minutes"
        raise HTTPException(
            status_code=429,
            detail=f"You reached this demo's usage limit. Please try again {when}.",
            headers={"Retry-After": str(int(wait) + 1)},
        )
