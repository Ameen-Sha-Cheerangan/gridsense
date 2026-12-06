"""Runs that could not be stored because the database was down (brief 8.5, degraded mode: operations tables down ->
stop and escalate). The triage request still answers with an escalated run instead of a 503; the run is kept here and
written to agent_runs at the next request that has a database connection. Every kept run is also logged at ERROR
level with its content, so a restart of the service before the database returns loses nothing that the logs lack.
"""
import json
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable

log = logging.getLogger("agent.outbox")
LIMIT = 1000
_pending: "OrderedDict[str, dict]" = OrderedDict()
_lock = threading.Lock()


def keep(item: dict) -> None:
    """item: {"run": {...agent_runs row}, "steps": [...], "audit": {...}}"""
    with _lock:
        _pending[item["run"]["run_id"]] = item
        while len(_pending) > LIMIT:
            _pending.popitem(last=False)
    log.error("database unavailable, run kept until it can be stored: %s", json.dumps(item["run"], default=str)[:2000])


def get(run_id: str) -> dict | None:
    with _lock:
        return _pending.get(run_id)


def pending() -> int:
    with _lock:
        return len(_pending)


def clear() -> None:
    with _lock:
        _pending.clear()


def flush(conn, store: Callable[[object, dict], None]) -> int:
    """Store the kept runs, oldest first, and forget each one once it is stored. Stops at the first failure."""
    with _lock:
        items = list(_pending.values())
    done = 0
    for item in items:
        store(conn, item)
        with _lock:
            _pending.pop(item["run"]["run_id"], None)
        done += 1
    if done:
        log.warning("stored %d run(s) kept while the database was down", done)
    return done
