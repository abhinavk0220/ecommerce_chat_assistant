# backend/app.py

"""
FastAPI application with authentication, session management, and agentic orchestration.
"""

from __future__ import annotations

import hmac
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Header, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Optional

from agent.orchestrator import handle_user_message
import watchdog
from graph.builder import run_graph
from observability import current_seq, events_since, log_event, recent_events
from rag.policy_search import cache_stats
from guardrails import apply_guardrails, GuardrailResult
from bootstrap import run as bootstrap
from database.db_manager import db
from auth.auth_manager import (
    authenticate_user,
    create_session_for_user,
    create_anonymous_session,
    get_session_user,
    logout_session
)

@asynccontextmanager
async def lifespan(_: FastAPI):
    bootstrap()  # seed users, build the index if missing, warm the embedding model
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Ecommerce RAG Assistant",
    description="Agentic RAG + Tools workflow for ecommerce support",
    version="1.0.0",
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_INDEX = Path(__file__).resolve().parents[1] / "frontend" / "index.html"
FRONTEND_CONSOLE = Path(__file__).resolve().parents[1] / "frontend" / "console.html"

# DEMO_MODE shows each turn's security events and strike count in the chat UI.
# Great for a live demo; in production you would not tell an attacker how close
# they are to the lockout threshold.
DEMO_MODE = os.getenv("DEMO_MODE", "false").lower() in ("1", "true", "yes")


# ==================== PYDANTIC MODELS ====================

class LoginRequest(BaseModel):
    email: str
    password: str


class LoginResponse(BaseModel):
    success: bool
    session_id: str | None = None
    user_id: str | None = None
    name: str | None = None
    message: str | None = None


class ChatRequest(BaseModel):
    user_message: str
    session_id: str | None = None


class ChatResponse(BaseModel):
    answer: str
    intent: str
    route: str
    session_id: str
    tool_calls: list = []
    iterations: int = 0
    router_info: dict = {}
    from_cache: bool = False
    guardrail_triggered: bool = False
    guardrail_reason: str | None = None
    authenticated: bool = False
    trace: list = []
    cards: list = []          # structured UI cards from authorised tool results
    security: list = []       # this turn's security events (DEMO_MODE only)
    guard: dict = {}          # watchdog status for this user/session (DEMO_MODE only)
    tokens: int = 0
    latency_ms: int = 0


# ==================== ENDPOINTS ====================

@app.get("/", include_in_schema=False)
async def frontend():
    return FileResponse(FRONTEND_INDEX)


@app.get("/console", include_in_schema=False)
async def console():
    """Security console UI. It only renders; data comes from the token-protected /admin endpoints."""
    return FileResponse(FRONTEND_CONSOLE)


@app.get("/health")
async def health_check():
    return {"status": "ok", "database": "connected"}


@app.post("/login", response_model=LoginResponse)
async def login(payload: LoginRequest):
    """
    Authenticate user and create a session.
    """
    user = authenticate_user(payload.email, payload.password)
    
    if not user:
        return LoginResponse(
            success=False,
            message="Invalid email or password"
        )
    
    # Create session
    session_id = create_session_for_user(user["user_id"])
    
    return LoginResponse(
        success=True,
        session_id=session_id,
        user_id=user["user_id"],
        name=user["name"],
        message="Login successful"
    )


@app.post("/logout")
async def logout(session_id: str = Header(None)):
    """
    End a session (logout).
    """
    if not session_id:
        raise HTTPException(status_code=400, detail="No session_id provided")
    
    logout_session(session_id)
    return {"success": True, "message": "Logged out successfully"}


@app.post("/create-anonymous-session")
async def create_anon_session():
    """
    Create an anonymous session for users who don't want to log in.
    """
    session_id = create_anonymous_session()
    return {"session_id": session_id}


def _turn_security(seq: int, session_id: str, user_id: str | None) -> tuple[list, dict]:
    """Security events this request produced for this caller, plus their watchdog status."""
    if not DEMO_MODE:
        return [], {}
    mine = [e for e in events_since(seq)
            if e.get("session_id") == session_id or (user_id and e.get("user_id") == user_id)]
    events = [{k: v for k, v in e.items() if k not in ("seq",)} for e in mine
              if e["event"] in SECURITY_EVENTS or (e["event"] == "tool_call" and e.get("decision") != "allowed")]
    status = watchdog.snapshot().get(watchdog.subject_of(session_id, user_id), {})
    guard = {"strikes": status.get("strikes", 0), "limit": watchdog.STRIKE_LIMIT,
             "locked_s_left": status.get("locked_s_left", 0), "last_strike": status.get("last_strike", "")}
    return events, guard


# Plain `def`: FastAPI runs it in a worker thread, so a slow LLM turn does not block
# the event loop (and the live security console keeps updating during a chat).
@app.post("/chat", response_model=ChatResponse)
def chat_endpoint(payload: ChatRequest):
    """
    Main chat endpoint with agentic orchestration.
    
    Flow:
    1. Validate/create session
    2. Apply guardrails
    3. Load conversation history
    4. Call agentic orchestrator
    5. Save conversation
    6. Return response
    """
    raw_message = payload.user_message
    session_id = payload.session_id
    
    # Create an anonymous session if none was provided, or if the one provided is
    # unknown or ended (e.g. the container restarted and SQLite was reset).
    session = db.get_session(session_id) if session_id else None
    if not session or not session.get("is_active"):
        session_id = create_anonymous_session()
    
    # Get user_id from session (if logged in)
    user_id = get_session_user(session_id)
    seq = current_seq()
    started = time.perf_counter()

    # Watchdog: refuse locked (circuit open) or throttled subjects before any work.
    blocked = watchdog.block_reason(session_id, user_id)
    if blocked:
        reason, seconds = blocked
        message = ("Too many suspicious requests: this session is locked for security reasons. "
                   f"Try again in {seconds // 60 + 1} minute(s)." if reason == "locked" else
                   f"Too many requests. Please wait {seconds} seconds.")
        raise HTTPException(status_code=429, detail=message, headers={"Retry-After": str(seconds)})
    
    # Apply guardrails
    gr: GuardrailResult = apply_guardrails(raw_message)
    if not gr.allowed:
        log_event("guardrail_block", "WARNING", session_id=session_id, user_id=user_id, reason=gr.reason)
        # Save blocked message to history
        db.add_message(
            session_id=session_id,
            role="user",
            content=raw_message,
            user_id=user_id,
            intent="guardrail_blocked",
            route=f"guardrail:{gr.reason}"
        )
        db.add_message(
            session_id=session_id,
            role="assistant",
            content=gr.message or "I cannot respond to this request.",
            user_id=user_id,
            intent="guardrail_response",
            route=f"guardrail:{gr.reason}"
        )
        
        return ChatResponse(
            answer=gr.message or "I cannot respond to this request.",
            intent="guardrail",
            route=f"guardrail:{gr.reason}",
            session_id=session_id,
            tool_calls=[],
            iterations=0,
            router_info={},
            from_cache=False,
            guardrail_triggered=True,
            guardrail_reason=gr.reason,
            authenticated=user_id is not None,
            trace=[{"node": "input_guardrail", "ms": 0, "detail": f"blocked: {gr.reason}"}],
            security=_turn_security(seq, session_id, user_id)[0],
            guard=_turn_security(seq, session_id, user_id)[1],
        )
    
    # Load conversation history (last 20 messages)
    conversation_history = db.get_conversation_history(session_id, limit=20)
    
    # Save user message
    db.add_message(
        session_id=session_id,
        role="user",
        content=raw_message,
        user_id=user_id
    )
    
    # AGENT_MODE=graph (default): LangGraph multi-agent system.
    # AGENT_MODE=legacy: the original single agent, kept as the security baseline.
    agent = run_graph if os.getenv("AGENT_MODE", "graph") == "graph" else handle_user_message
    result = agent(
        user_message=raw_message,
        conversation_history=conversation_history,
        user_id=user_id,
        session_id=session_id
    )
    
    watchdog.observe_request(session_id, user_id, time.perf_counter() - started, result.get("tokens", 0))

    # Save assistant response
    db.add_message(
        session_id=session_id,
        role="assistant",
        content=result["answer"],
        user_id=user_id,
        intent=result.get("intent"),
        route=result.get("route")
    )
    
    security, guard = _turn_security(seq, session_id, user_id)
    return ChatResponse(
        answer=result["answer"],
        intent=result["intent"],
        route=result["route"],
        session_id=session_id,
        tool_calls=result.get("tool_calls", []),
        iterations=result.get("iterations", 0),
        router_info=result.get("router_info", {}),
        from_cache=False,
        guardrail_triggered=False,
        guardrail_reason=None,
        authenticated=user_id is not None,
        trace=result.get("trace", []),
        cards=result.get("cards", []),
        security=security,
        guard=guard,
        tokens=result.get("tokens", 0),
        latency_ms=round((time.perf_counter() - started) * 1000),
    )


# ==================== ADMIN (watchdog) ====================

SECURITY_EVENTS = {
    "identity_mismatch", "output_blocked", "output_redacted", "cross_user_reference", "tool_args_dropped",
    "strike", "circuit_open", "tool_rate", "loop_spike", "latency_spike", "token_spike", "guardrail_block",
}


def _require_admin(token: str | None) -> None:
    expected = os.getenv("ADMIN_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Admin endpoints are disabled (ADMIN_TOKEN not set).")
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="Invalid admin token.")


@app.get("/admin/events", include_in_schema=False)
async def admin_events(x_admin_token: str | None = Header(None), limit: int = Query(50, ge=1, le=200),
                       security_only: bool = True):
    """Recent watchdog/security events, per-subject counters and cache stats."""
    _require_admin(x_admin_token)
    events = recent_events(200)
    if security_only:
        events = [e for e in events if e["event"] in SECURITY_EVENTS
                  or (e["event"] == "tool_call" and e.get("decision") != "allowed")]
    return {"events": events[-limit:][::-1], "subjects": watchdog.snapshot(), "cache": cache_stats()}


@app.get("/admin/audit", include_in_schema=False)
async def admin_audit(x_admin_token: str | None = Header(None), limit: int = Query(50, ge=1, le=200)):
    """Append-only tool-call audit trail with authorisation decisions."""
    _require_admin(x_admin_token)
    return {"audit": watchdog.recent_audit(limit)}


@app.get("/session/{session_id}/history")
async def get_session_history(session_id: str, limit: int = 20):
    """
    Get conversation history for a session.
    """
    history = db.get_conversation_history(session_id, limit=limit)
    return {"session_id": session_id, "history": history}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)