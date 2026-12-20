"""Graph state: the single source of truth for one chat turn."""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    # Conversation (DB history + this turn) plus the active specialist's tool loop.
    messages: Annotated[list[AnyMessage], add_messages]

    # Set by the server from the session. Never read from, or written by, the model.
    session_id: str
    user_id: str | None
    today: str

    intent: str | None             # chitchat | orders | policy | product | clarify
    route_reason: str              # supervisor's one-line justification
    active_agent: str | None
    iterations: int                # model calls made by the active specialist
    loop_capped: bool

    tool_results: Annotated[list[dict[str, Any]], operator.add]
    trace: Annotated[list[dict[str, Any]], operator.add]   # feeds the UI trace panel

    final_answer: str | None
    route: str
