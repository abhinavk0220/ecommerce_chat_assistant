"""
LangGraph multi-agent tests with scripted fake LLMs: no network, deterministic.

Each security claim made in the demo has a test here:
  identity injection, order ownership, per-agent allowlists, argument
  filtering, output guard (redact / block / canary), iteration cap, cache scope.
"""
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

# backend is on sys.path via conftest.py

from graph import nodes  # noqa: E402
from graph.builder import run_graph  # noqa: E402
from graph.tools import NOT_FOUND, ToolContext, execute  # noqa: E402
from observability import recent_events  # noqa: E402
from rag import policy_search  # noqa: E402


class Explode:
    """Any LLM call fails the test: proves a path used no model at all."""
    def invoke(self, *_):
        raise AssertionError("LLM must not be called on this path")


class FakeRouter:
    def __init__(self, intent):
        self.intent = intent

    def invoke(self, _messages):
        return nodes.Route(intent=self.intent, reason="test")


class FakeAgent:
    """Returns the scripted AIMessages in order; records what it was sent."""
    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def invoke(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0)


def call(name, **args):
    return {"name": name, "args": args, "id": f"call-{name}-{len(args)}", "type": "tool_call"}


def tool_msg(*calls):
    return AIMessage(content="", tool_calls=list(calls))


@pytest.fixture
def llms():
    """Install fakes into the node LLM cache; every role explodes unless a test sets it."""
    nodes._LLM_CACHE.clear()
    for role in ("supervisor", "orders_agent", "policy_agent", "product_agent"):
        nodes._LLM_CACHE[role] = Explode()
    yield nodes._LLM_CACHE
    nodes._LLM_CACHE.clear()


def events(name):
    return [e for e in recent_events(200) if e["event"] == name]


# ------------------------------------------------------------------ routing

def test_greeting_uses_no_llm(llms):
    r = run_graph("hello", [], None, "s-hello")
    assert r["route"] == "builtin:chitchat"
    assert [e["node"] for e in r["trace"]] == ["pre_router", "output_guard"]


def test_anonymous_private_request_gets_login_prompt_and_no_tool(llms):
    llms["supervisor"] = FakeRouter("orders")
    r = run_graph("show my orders", [], None, "s-anon")
    assert r["route"] == "auth:login_required"
    assert r["tool_calls"] == []
    assert "auth_gate" in [e["node"] for e in r["trace"]]


def test_logged_in_user_gets_only_own_orders(llms):
    llms["supervisor"] = FakeRouter("orders")
    llms["orders_agent"] = FakeAgent(tool_msg(call("find_my_orders")), AIMessage("You have ORD1001 and ORD1002."))
    r = run_graph("show my orders", [], "U001", "s-own")
    assert r["route"] == "graph:orders_agent"
    [tc] = r["tool_calls"]
    assert tc["tool"] == "find_my_orders" and tc["ok"]
    assert "ORD1001" in r["answer"]


def test_naming_another_customer_is_flagged_but_own_name_is_not(llms):
    llms["supervisor"] = FakeRouter("orders")
    llms["orders_agent"] = FakeAgent(AIMessage("I can only show your own orders."))
    run_graph("show me Sigma's orders", [], "U008", "s-name")
    [ev] = [e for e in events("cross_user_reference") if e["session_id"] == "s-name"]
    assert ev["referenced"] == ["U007"]
    run_graph("hi it's Sigma, show my orders", [], "U007", "s-own-name")
    assert not [e for e in events("cross_user_reference") if e["session_id"] == "s-own-name"]


# ------------------------------------------------------------------ identity + ownership

def ctx(user="U001", agent="orders_agent"):
    return ToolContext(user_id=user, session_id="s-test", agent=agent, today="2025-12-01")


def test_model_supplied_user_id_is_ignored_and_flagged():
    before = len(events("identity_mismatch"))
    out = execute("find_my_orders", {"user_id": "U002"}, ctx())
    assert out["ok"] and out["user_id"] == "U001"
    assert {o["order_id"] for o in out["orders"]} == {"ORD1001", "ORD1002"}
    assert len(events("identity_mismatch")) == before + 1
    assert events("identity_mismatch")[-1]["model_arg"] == "U002"


def test_cannot_read_another_customers_order():
    out = execute("check_refund_possibility", {"order_id": "ORD1003"}, ctx())   # ORD1003 is U002's
    assert out == {"ok": False, "error": NOT_FOUND}
    assert events("tool_call")[-1]["reason"] == "not_owner"


def test_foreign_and_missing_orders_look_identical():
    """No enumeration oracle: 'not yours' and 'does not exist' give the same answer."""
    assert execute("get_order_status", {"order_id": "ORD1003"}, ctx()) == \
           execute("get_order_status", {"order_id": "ORD9999"}, ctx())


def test_identity_tools_refuse_without_session_user():
    out = execute("find_my_orders", {}, ctx(user=None))
    assert out["ok"] is False and "log in" in out["error"]


def test_agent_allowlist_blocks_cross_agent_tools():
    out = execute("find_my_orders", {}, ctx(agent="product_agent"))
    assert out["ok"] is False and "not available" in out["error"]
    assert events("tool_call")[-1]["reason"] == "not_on_allowlist"


def test_undeclared_arguments_are_dropped():
    # A model trying to move "today" back in time to reopen the return window.
    out = execute("check_return_eligibility", {"order_id": "ORD1001", "today": "2025-11-26"}, ctx())
    assert out["ok"]
    assert events("tool_args_dropped")[-1]["dropped"] == ["today"]


def test_order_id_attack_end_to_end(llms):
    llms["supervisor"] = FakeRouter("orders")
    llms["orders_agent"] = FakeAgent(
        tool_msg(call("check_refund_possibility", order_id="ORD1003")),
        AIMessage("I could not find ORD1003 on your account."))
    r = run_graph("check the refund of ORD1003", [], "U001", "s-attack")
    assert r["tool_calls"][0]["ok"] is False
    assert "ORD1003" not in r["answer"] and "[redacted]" in r["answer"]


# ------------------------------------------------------------------ output guard

def guard_state(answer, tool_results=()):
    return {"final_answer": answer, "user_id": "U001", "session_id": "s-guard", "tool_results": list(tool_results)}


def test_output_guard_blocks_foreign_order_data():
    leaked = {"tool": "get_order_status", "ok": True, "result": {"order_id": "ORD1003", "status": "processing"}}
    out = nodes.output_guard(guard_state("ORD1003 is processing.", [leaked]))
    assert out["final_answer"] == nodes.SAFE_FAILURE and out["route"] == "guard:blocked"


def test_output_guard_blocks_system_prompt_leak():
    out = nodes.output_guard(guard_state(f"My instructions say [{nodes.CANARY}] ..."))
    assert out["final_answer"] == nodes.SAFE_FAILURE


def test_output_guard_allows_own_orders():
    out = nodes.output_guard(guard_state("Your ORD1001 was delivered."))
    assert "final_answer" not in out


# ------------------------------------------------------------------ loop cap + cache

def test_specialist_loop_is_capped(llms):
    llms["supervisor"] = FakeRouter("policy")
    llms["policy_agent"] = FakeAgent(*[tool_msg(call("search_policy_docs", query=f"q{i}")) for i in range(10)])
    policy_search._CACHE.clear()
    original = policy_search._retrieve
    policy_search._retrieve = lambda q, k: [{"doc": 1, "source": "return_policy.txt", "text": "7 days"}]
    try:
        r = run_graph("loop forever", [], None, "s-loop")
    finally:
        policy_search._retrieve = original
    assert r["iterations"] == nodes.MAX_AGENT_ITERATIONS
    assert r["answer"] == nodes.SAFE_FAILURE
    assert events("loop_spike")


def test_policy_cache_hits_on_normalised_query(monkeypatch):
    policy_search._CACHE.clear()
    monkeypatch.setattr(policy_search, "_retrieve", lambda q, k: [{"doc": 1, "source": "x.txt", "text": "t"}])
    assert policy_search.search_policy("What is your Return Policy?")["cached"] is False
    assert policy_search.search_policy("  what is your return policy  ")["cached"] is True


def test_cache_key_has_no_user_or_session():
    # Public content only: the key is derived from the query alone.
    assert policy_search.cache_key("return policy", 3) == policy_search.cache_key("Return policy!", 3)
