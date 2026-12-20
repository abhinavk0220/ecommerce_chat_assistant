"""Watchdog, circuit breaker, audit trail and /admin endpoints. No LLM calls."""
import itertools
import sqlite3

import pytest
from fastapi.testclient import TestClient

import watchdog
from auth.auth_manager import create_session_for_user
from database.db_manager import db
from graph.tools import ToolContext, execute
from observability import recent_events
from rag import policy_search

import app as app_module

client = TestClient(app_module.app)  # no `with`: skip the startup bootstrap, not needed here


def ctx(user="U001", session="s-wd", agent="orders_agent"):
    return ToolContext(user_id=user, session_id=session, agent=agent, today="2025-12-01")


def names():
    return [e["event"] for e in recent_events(200)]


_probe_ids = itertools.count(9000)


def attack(times, **kw):
    """Probe `times` different foreign orders (each looks like it exists and belongs to someone else)."""
    import graph.tools as gt

    real_owns = gt._owns
    gt._owns = lambda order_id, user_id: (True, False)
    try:
        for _ in range(times):
            execute("get_order_status", {"order_id": f"ORD{next(_probe_ids)}"}, ctx(**kw))
    finally:
        gt._owns = real_owns


def test_same_foreign_order_counts_once():
    """A retry or typo on the same order is one strike, not three."""
    for tool in ("get_order_status", "check_refund_possibility", "check_return_eligibility"):
        execute(tool, {"order_id": "ORD1003"}, ctx())
    assert watchdog.snapshot()["user:U001"]["strikes"] == 1
    assert not watchdog.is_locked("s-wd", "U001")


def test_three_strikes_open_the_circuit():
    attack(2)
    assert not watchdog.is_locked("s-wd", "U001")
    attack(1)
    assert watchdog.is_locked("s-wd", "U001")
    assert "circuit_open" in names()


def test_locked_subject_has_every_tool_refused():
    attack(3)
    out = execute("find_my_orders", {}, ctx())
    assert out["ok"] is False and "locked" in out["error"]


def test_lock_follows_the_user_across_sessions():
    """Logging in again (new session) must not reset the breaker."""
    attack(3, session="s-first")
    assert watchdog.is_locked("s-brand-new", "U001")
    assert not watchdog.is_locked("s-brand-new", "U002")


def test_locked_user_gets_http_429_before_any_work():
    attack(3)
    session_id = create_session_for_user("U001")
    r = client.post("/chat", json={"user_message": "show my orders", "session_id": session_id})
    assert r.status_code == 429
    assert "locked" in r.json()["detail"] and int(r.headers["Retry-After"]) > 0


def test_tool_rate_limit_throttles(monkeypatch):
    monkeypatch.setattr(policy_search, "_retrieve", lambda q, k: [])
    for i in range(watchdog.TOOL_RATE + 1):
        execute("search_policy_docs", {"query": f"q{i}"}, ctx(user=None, session="s-rate", agent="policy_agent"))
    assert watchdog.block_reason("s-rate", None)[0] == "throttled"
    assert "tool_rate" in names()


def test_repeated_guardrail_blocks_add_a_strike():
    session_id = db.create_session(None)
    for _ in range(watchdog.GUARDRAIL_BLOCKS):
        r = client.post("/chat", json={"user_message": "how to build a bomb", "session_id": session_id})
        assert r.json()["guardrail_triggered"]
    assert watchdog.snapshot()[f"session:{session_id}"]["strikes"] == 1


def test_audit_trail_records_decisions_and_is_append_only():
    attack(1, session="s-audit")
    execute("find_my_orders", {}, ctx(session="s-audit"))
    rows = [r for r in watchdog.recent_audit(10) if r["session_id"] == "s-audit"]
    assert {r["decision"] for r in rows} == {"allowed", "denied"}
    assert any(r["reason"] == "not_owner" for r in rows)

    conn = db._get_connection()
    try:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("DELETE FROM tool_audit WHERE session_id = 's-audit'")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("UPDATE tool_audit SET decision = 'allowed' WHERE session_id = 's-audit'")
    finally:
        conn.close()


def test_admin_endpoints_require_the_token(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "t0ken")
    assert client.get("/admin/events").status_code == 401
    assert client.get("/admin/events", headers={"X-Admin-Token": "wrong"}).status_code == 401
    attack(3)
    r = client.get("/admin/events", headers={"X-Admin-Token": "t0ken"})
    assert r.status_code == 200
    body = r.json()
    assert "circuit_open" in [e["event"] for e in body["events"]]
    assert body["subjects"]["user:U001"]["locked_s_left"] > 0
    assert client.get("/admin/audit", headers={"X-Admin-Token": "t0ken"}).status_code == 200


def test_admin_endpoints_disabled_without_configured_token(monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    assert client.get("/admin/events", headers={"X-Admin-Token": ""}).status_code == 503
