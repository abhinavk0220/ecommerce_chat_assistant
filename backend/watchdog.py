"""
Watchdog: per-subject anomaly rules, circuit breaker and the tool audit trail.

It subscribes to the structured event stream (observability.log_event), so the
rules live here instead of being scattered through the graph.

Subject = the logged-in user when there is one, otherwise the session. Keying on
the user means a locked-out attacker cannot reset the breaker by logging in again
to get a fresh session.

Rules (defaults overridable by env):
  strike     identity_mismatch, tool denied as not_owner (once per foreign order) / not_on_allowlist,
             output_blocked, every WATCHDOG_GUARDRAIL_BLOCKS guardrail blocks
  breaker    WATCHDOG_STRIKES strikes -> subject locked for WATCHDOG_LOCK_S,
             every request and every tool call refused
  tool_rate  more than WATCHDOG_TOOL_RATE tool calls in WATCHDOG_TOOL_WINDOW_S
             -> throttled (HTTP 429) for the rest of the window
  log only   loop_spike (graph), latency_spike, token_spike (app)

State is in memory: correct for the single Cloud Run instance this runs on.
Multi-instance would need Redis (roadmap).
"""

from __future__ import annotations

import json
import os
import time
from collections import deque
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from observability import log_event, subscribe


def _env(name: str, default: float) -> float:
    return float(os.getenv(name, default))


STRIKE_LIMIT = int(_env("WATCHDOG_STRIKES", 3))
LOCK_SECONDS = _env("WATCHDOG_LOCK_S", 300)
TOOL_RATE = int(_env("WATCHDOG_TOOL_RATE", 15))
TOOL_WINDOW_S = _env("WATCHDOG_TOOL_WINDOW_S", 60)
GUARDRAIL_BLOCKS = int(_env("WATCHDOG_GUARDRAIL_BLOCKS", 3))
LATENCY_SPIKE_S = _env("WATCHDOG_LATENCY_S", 20)
TOKEN_SPIKE = int(_env("WATCHDOG_TOKEN_LIMIT", 20000))

STRIKE_DENIALS = {"not_owner", "not_on_allowlist"}


@dataclass
class SubjectState:
    strikes: int = 0
    locked_until: float = 0.0
    throttled_until: float = 0.0
    guardrail_blocks: int = 0
    tool_calls: deque = field(default_factory=deque)
    last_strike: str = ""
    struck_orders: set = field(default_factory=set)


_STATE: dict[str, SubjectState] = {}
_LOCK = Lock()


def subject_of(session_id: str | None, user_id: str | None) -> str:
    return f"user:{user_id}" if user_id else f"session:{session_id}"


def _state(subject: str) -> SubjectState:
    if subject not in _STATE:
        _STATE[subject] = SubjectState()
    return _STATE[subject]


# ------------------------------------------------------------------ checks used by the app

def block_reason(session_id: str | None, user_id: str | None) -> tuple[str, int] | None:
    """(reason, seconds_left) if this subject must be refused right now, else None."""
    now = time.time()
    with _LOCK:
        s = _STATE.get(subject_of(session_id, user_id))
        if not s:
            return None
        if s.locked_until > now:
            return "locked", int(s.locked_until - now) + 1
        if s.throttled_until > now:
            return "throttled", int(s.throttled_until - now) + 1
    return None


def is_locked(session_id: str | None, user_id: str | None) -> bool:
    reason = block_reason(session_id, user_id)
    return reason is not None and reason[0] == "locked"


def observe_request(session_id: str, user_id: str | None, latency_s: float, tokens: int) -> None:
    fields = {"session_id": session_id, "user_id": user_id}
    if latency_s > LATENCY_SPIKE_S:
        log_event("latency_spike", "WARNING", **fields, latency_s=round(latency_s, 1), limit_s=LATENCY_SPIKE_S)
    if tokens > TOKEN_SPIKE:
        log_event("token_spike", "WARNING", **fields, tokens=tokens, limit=TOKEN_SPIKE)


# ------------------------------------------------------------------ event listener

def _strike(subject: str, record: dict[str, Any], why: str) -> None:
    """Called with _LOCK held."""
    s = _state(subject)
    s.strikes += 1
    s.last_strike = why
    fields = {"subject": subject, "session_id": record.get("session_id"), "user_id": record.get("user_id")}
    log_queue.append(("strike", "WARNING", {**fields, "strikes": s.strikes, "limit": STRIKE_LIMIT, "cause": why}))
    if s.strikes >= STRIKE_LIMIT and s.locked_until <= time.time():
        s.locked_until = time.time() + LOCK_SECONDS
        log_queue.append(("circuit_open", "ERROR", {**fields, "strikes": s.strikes, "locked_s": LOCK_SECONDS,
                                                   "last_cause": why}))


log_queue: list[tuple[str, str, dict[str, Any]]] = []
_WATCHDOG_EVENTS = {"strike", "circuit_open", "tool_rate"}


def on_event(record: dict[str, Any]) -> None:
    event = record.get("event")
    if event in _WATCHDOG_EVENTS:
        return  # our own output
    subject = subject_of(record.get("session_id"), record.get("user_id"))

    if event == "tool_call":
        _audit(record)

    with _LOCK:
        if event == "identity_mismatch":
            _strike(subject, record, "identity_mismatch")
        elif event == "tool_call" and record.get("decision") == "denied" and record.get("reason") in STRIKE_DENIALS:
            # One strike per foreign order: the model retrying the same order with a
            # second tool (or a customer's repeated typo) is not a new attack, while
            # probing different order ids still strikes every time.
            order_id = record.get("order_id")
            s = _state(subject)
            if order_id is None or order_id not in s.struck_orders:
                if order_id:
                    s.struck_orders.add(order_id)
                _strike(subject, record, f"tool_denied:{record['reason']}")
        elif event == "output_blocked":
            _strike(subject, record, "output_blocked")
        elif event == "guardrail_block":
            s = _state(subject)
            s.guardrail_blocks += 1
            if s.guardrail_blocks % GUARDRAIL_BLOCKS == 0:
                _strike(subject, record, f"guardrail_blocks:{s.guardrail_blocks}")

        if event == "tool_call":
            s = _state(subject)
            now = time.time()
            s.tool_calls.append(now)
            while s.tool_calls and s.tool_calls[0] < now - TOOL_WINDOW_S:
                s.tool_calls.popleft()
            if len(s.tool_calls) > TOOL_RATE and s.throttled_until <= now:
                s.throttled_until = s.tool_calls[0] + TOOL_WINDOW_S
                log_queue.append(("tool_rate", "WARNING", {
                    "subject": subject, "session_id": record.get("session_id"), "user_id": record.get("user_id"),
                    "calls": len(s.tool_calls), "window_s": TOOL_WINDOW_S, "limit": TOOL_RATE}))

        pending, log_queue[:] = list(log_queue), []
    # Emit outside the lock (log_event calls listeners, including this one).
    for name, severity, fields in pending:
        log_event(name, severity, **fields)


def _audit(record: dict[str, Any]) -> None:
    from database.db_manager import db

    detail = record.get("args") if record.get("decision") == "allowed" else {
        k: record[k] for k in ("order_id", "error") if k in record}
    conn = db._get_connection()
    try:
        conn.execute(
            "INSERT INTO tool_audit (ts, session_id, user_id, agent, tool, decision, reason, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (record["ts"], record.get("session_id"), record.get("user_id"), record.get("agent"),
             record.get("tool"), record.get("decision", "unknown"), record.get("reason"),
             json.dumps(detail, default=str)))
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------------ admin views

def snapshot() -> dict[str, Any]:
    now = time.time()
    with _LOCK:
        return {
            subject: {
                "strikes": s.strikes,
                "locked_s_left": max(0, int(s.locked_until - now)),
                "throttled_s_left": max(0, int(s.throttled_until - now)),
                "tool_calls_in_window": len(s.tool_calls),
                "guardrail_blocks": s.guardrail_blocks,
                "last_strike": s.last_strike,
            }
            for subject, s in _STATE.items()
        }


def recent_audit(limit: int = 50) -> list[dict[str, Any]]:
    from database.db_manager import db

    conn = db._get_connection()
    try:
        rows = conn.execute("SELECT * FROM tool_audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def reset() -> None:
    """Tests only."""
    with _LOCK:
        _STATE.clear()


subscribe(on_event)
