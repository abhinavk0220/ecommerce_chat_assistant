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
from typing import Any

# Recent events kept in memory for the /admin/events endpoint (added later).
_RECENT: deque[dict[str, Any]] = deque(maxlen=200)
_LOCK = Lock()


def log_event(event: str, severity: str = "INFO", **fields: Any) -> dict[str, Any]:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "severity": severity,
        "event": event,
        **fields,
    }
    with _LOCK:
        _RECENT.append(record)
    print(json.dumps(record, default=str), file=sys.stdout, flush=True)
    return record


def recent_events(limit: int = 50) -> list[dict[str, Any]]:
    with _LOCK:
        return list(_RECENT)[-limit:]
