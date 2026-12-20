r"""
Builds the LangGraph state machine and runs one chat turn through it.

START -> pre_router --(greeting/date/empty)--------------------------> output_guard -> END
                   \-> supervisor --orders--> auth_gate --anon--------> output_guard
                                 |                     \-> orders_agent <-> orders_agent_tools
                                 |--policy--> policy_agent <-> policy_agent_tools
                                 |--product-> product_agent <-> product_agent_tools
                                 \--clarify-> clarify --------------> output_guard
            every specialist --(no more tool calls / cap)--> synthesizer -> output_guard -> END
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from typing import Any

from google.genai import errors as genai_errors
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph

from graph import nodes
from graph.cards import build_cards
from graph.state import AgentState
from llm import LLMConfigError
from observability import log_event

SPECIALISTS = {"orders": "orders_agent", "policy": "policy_agent", "product": "product_agent"}


def build_graph():
    g = StateGraph(AgentState)
    g.add_node("pre_router", nodes.pre_router)
    g.add_node("supervisor", nodes.supervisor)
    g.add_node("auth_gate", nodes.auth_gate)
    g.add_node("clarify", nodes.clarify)
    for agent in SPECIALISTS.values():
        g.add_node(agent, nodes.make_agent(agent))
        g.add_node(f"{agent}_tools", nodes.make_tool_node(agent))
    g.add_node("synthesizer", nodes.synthesizer)
    g.add_node("output_guard", nodes.output_guard)

    g.add_edge(START, "pre_router")
    g.add_conditional_edges("pre_router", lambda s: "output_guard" if s.get("final_answer") else "supervisor",
                            ["output_guard", "supervisor"])
    g.add_conditional_edges(
        "supervisor",
        lambda s: {"orders": "auth_gate", "policy": "policy_agent", "product": "product_agent"}.get(
            s.get("intent"), "clarify"),
        ["auth_gate", "policy_agent", "product_agent", "clarify"])
    g.add_conditional_edges("auth_gate", lambda s: "output_guard" if s.get("final_answer") else "orders_agent",
                            ["output_guard", "orders_agent"])
    for agent in SPECIALISTS.values():
        g.add_conditional_edges(agent, nodes.after_agent, [f"{agent}_tools", "synthesizer"])
        g.add_edge(f"{agent}_tools", agent)
    g.add_edge("clarify", "output_guard")
    g.add_edge("synthesizer", "output_guard")
    g.add_edge("output_guard", END)
    return g.compile()


@lru_cache(maxsize=1)
def get_graph():
    return build_graph()


def mermaid() -> str:
    return get_graph().get_graph().draw_mermaid()


def _history_messages(history: list[dict[str, Any]], limit: int = 10) -> list:
    out = []
    for item in history[-limit:]:
        content = (item.get("content") or "").strip()
        if not content:
            continue
        if item.get("role") == "user":
            out.append(HumanMessage(content))
        elif item.get("role") == "assistant":
            out.append(AIMessage(content))
    # Gemini expects the conversation to open with a user turn.
    while out and not isinstance(out[0], HumanMessage):
        out.pop(0)
    return out


def run_graph(user_message: str, conversation_history: list[dict[str, Any]], user_id: str | None,
              session_id: str, today: str | None = None) -> dict[str, Any]:
    """One chat turn. Returns the same shape the /chat endpoint already uses, plus `trace`."""
    initial: AgentState = {
        "messages": _history_messages(conversation_history) + [HumanMessage(user_message)],
        "session_id": session_id,
        "user_id": user_id,          # from the server session, never from the model
        "today": today or date.today().isoformat(),
        "iterations": 0,
        "tool_results": [],
        "trace": [],
    }
    try:
        final = get_graph().invoke(initial, {"recursion_limit": 30})
    except (genai_errors.APIError, LLMConfigError, TimeoutError) as exc:
        log_event("graph_failed", "ERROR", session_id=session_id, error=str(exc)[:200])
        return {"answer": "Our AI service is busy right now. Please try again in a moment.",
                "intent": "error", "route": "error:llm_unavailable", "tool_calls": [], "iterations": 0,
                "router_info": {}, "trace": []}

    tokens = sum((m.usage_metadata or {}).get("total_tokens", 0)
                 for m in final.get("messages", []) if isinstance(m, AIMessage) and m.usage_metadata)
    return {
        "tokens": tokens,
        "answer": final.get("final_answer") or nodes.SAFE_FAILURE,
        "intent": final.get("intent") or "unknown",
        "route": final.get("route") or "graph",
        "tool_calls": [{"agent": r["agent"], "tool": r["tool"], "args": r["args"], "ok": r["ok"]}
                       for r in final.get("tool_results", [])],
        "iterations": final.get("iterations", 0),
        "router_info": {"reason": final.get("route_reason", "")},
        "trace": final.get("trace", []),
        "cards": build_cards(final.get("tool_results", [])),
    }
