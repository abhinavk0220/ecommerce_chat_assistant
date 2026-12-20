"""
Structured event logging.

Every event is one JSON object per line on stdout. Cloud Run ships stdout to
Cloud Logging, which parses JSON lines and maps the "severity" field, so no
logging agent or client library is needed.
"""

from __future__ import annotations

import json
import sys
from collections import deque
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Callable

# Recent events kept in memory for the /admin/events endpoint (added later).
_RECENT: deque[dict[str, Any]] = deque(maxlen=200)
_LOCK = Lock()
_LISTENERS: list[Callable[[dict[str, Any]], None]] = []
_SEQ = 0


def subscribe(listener: Callable[[dict[str, Any]], None]) -> None:
    """Register a callback for every event (the watchdog uses this)."""
    if listener not in _LISTENERS:
        _LISTENERS.append(listener)


def log_event(event: str, severity: str = "INFO", **fields: Any) -> dict[str, Any]:
    global _SEQ
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "severity": severity,
        "event": event,
        **fields,
    }
    with _LOCK:
        _SEQ += 1
        record["seq"] = _SEQ
        _RECENT.append(record)
    print(json.dumps(record, default=str), file=sys.stdout, flush=True)
    for listener in list(_LISTENERS):
        try:
            listener(record)
        except Exception as exc:  # a broken listener must never break the request
            print(json.dumps({"severity": "ERROR", "event": "listener_failed", "error": str(exc)[:200]}),
                  file=sys.stdout, flush=True)
    return record


def current_seq() -> int:
    with _LOCK:
        return _SEQ


def events_since(seq: int) -> list[dict[str, Any]]:
    with _LOCK:
        return [e for e in _RECENT if e.get("seq", 0) > seq]


def recent_events(limit: int = 50) -> list[dict[str, Any]]:
    with _LOCK:
        return list(_RECENT)[-limit:]
