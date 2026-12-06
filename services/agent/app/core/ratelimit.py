"""Per-user rate limits on triage and approve (decision record 0015).

A sliding window: one user may make at most `per_minute` calls of one kind in any 60 seconds. The user is the verified
token's `sub`, so a second login does not start a new count (the gateway could only count raw tokens: it does not
verify them, decision record 0002). The counts live in this process's memory: the stack runs one agent process, and a
restart starts every count from zero. A call over the limit is refused with 429 and Retry-After, and is not counted.
"""
import math
import threading
import time
from collections import deque
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from app.core.security import require_role

WINDOW_S = 60.0


class RateLimiter:
    def __init__(self, per_minute: int, clock=time.monotonic):
        self.limit, self._clock = per_minute, clock
        self._calls: dict[str, deque] = {}
        self._lock = threading.Lock()

    def hit(self, user: str) -> float:
        """Count one call for `user`. Returns 0 when it is allowed, else the seconds until the next one is."""
        now = self._clock()
        with self._lock:
            calls = self._calls.setdefault(user, deque())
            while calls and now - calls[0] >= WINDOW_S:
                calls.popleft()
            if len(calls) >= self.limit:
                return WINDOW_S - (now - calls[0])
            calls.append(now)
            return 0.0


def limited(action: str, *roles: str):
    """A route dependency: the role is checked first (401 and 403 are not counted), then one call is counted."""

    def check(request: Request, user: Annotated[dict, Depends(require_role(*roles))]) -> dict:
        limiter: RateLimiter = request.app.state.limits[action]
        wait = limiter.hit(user["username"])
        if wait:
            retry = max(1, math.ceil(wait))
            raise HTTPException(429, f"rate limit: at most {limiter.limit} {action} calls a minute per user; "
                                     f"retry in {retry} s", headers={"Retry-After": str(retry)})
        return user

    return check
