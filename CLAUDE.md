# Multi-Agent AI Security Proof of Work: Handoff Spec

Prepared for Abhinav · Status as of December 20, 2026 · Paste this whole document into Claude Code or a new chat to continue.

## 0. How to use this document

This is a self-contained handoff. It records the goal, every decision made so far (with reasons), the current state, the target architecture, concrete implementation specs, the hosting plan, a timeline, the demo script and the open questions.

**Conventions used below**

- **DECIDED** means agreed in the planning conversation. Do not reopen it without a reason.
- **VERIFY** means an assumption that was not checked against the real code or docs. Check it before relying on it.
- **ROADMAP** means present it as designed, not built. Never claim anything in a demo that is not built.
- Paths come from the capstone README. The actual code was **not** read by the planning assistant (GitHub blocked automated access to the code folders), so confirm every path and function name against the repo.

**First instruction for the next assistant:** read `requirements.txt`, `backend/agent/tool_definitions.py`, `backend/agent/orchestrator.py`, `backend/agent/router.py` and `backend/app.py` before writing any code, then confirm the assumptions in section 12.

## 1. Context and goal

**Person:** Abhinav, AI Engineer at LTIMindtree (RAG and agentic systems), based in Bengaluru. Works on Windows. Prefers direct, concise answers, working code immediately and git commands over GitHub UI.

**Situation:** He is interviewing for an **internal switch to LTIMindtree's AI security team**. The interview went well. They asked for **proof of work**: a working example of an agentic system, with the multi-agent orchestration, RAG placement, framework tradeoffs, caching, watchdog and model choices explained.

**Deadline:** a live presentation roughly 24 hours after planning started. The demo must be hosted, not local-only.

**What the audience wants to see (their stated emphasis):** how the AI system is implemented. Security hardening and an attack suite are secondary, to be done only if time permits.

**Two-pillar story (DECIDED, keep this framing):**

| Phase | Name | Meaning |
| --- | --- | --- |
| Phase 1 | Securing AI | Build the multi-agent system with guardrails, server-side identity, authorization, caching rules and a watchdog |
| Phase 2 | AI for security | Agents that attack and evaluate the system (red-team, judge) and produce before/after numbers. **Only if time permits** |

**Strategic note from the planning assistant (kept for honesty):** the strongest AI-security proof of work is a before/after attack result against the existing system. The user chose to build the multi-agent system first because the audience asked to see implementation. That is a valid choice. The mitigation is that the multi-agent design fixes the biggest flaw by construction (server-side `user_id`), which can be explained in the demo.

## 2. Current state (what already exists)

**Repo:** https://github.com/abhinavk0220/ecommerce\_chat\_assistant

**Done so far:**

- The original single-agent capstone runs locally with responses coming back.
- The user made changes to get the older system running and **merged them to `main`**.
- Observed in logs: Gemini requested `search_products`, the local catalog returned a laptop, then Gemini returned **503 UNAVAILABLE** on the follow-up synthesis call. Wiring is correct. The 503 is a transient provider overload.

**Not yet done:**

- No retries or fallback model.
- No Dockerfile or deployment.
- No LangGraph rewrite.
- GCP account status unknown. Gemini API key was being generated.

### 2.1 Existing architecture (per README and the user's flow summary)

```text
Browser (frontend/index.html, vanilla JS, sessionid in localStorage)
  -> POST /chat {user_message, session_id}
FastAPI (backend/app.py)
  1. session validation (anonymous session created if none; user_id from session if logged in)
  2. guardrails (backend/guardrails.py): keyword safety, inappropriate, domain check
  3. load last 20 messages (SQLite conversation_history)
  4. save user message
Orchestrator (backend/agent/orchestrator.py)
  5. quick intent detection (router.py, pattern matching)
  6. simple cases without LLM: greetings, date
  7. auth check: private intents (orders, returns, refunds, warranty) need user_id
  8. agentic loop: Gemini function calling, max 10 iterations
       Gemini returns function_call -> app executes local Python tool -> function_response back to Gemini
  9. fallback: RAG (answer_with_rag, k=3)
FastAPI
  10. save assistant message, return {answer, intent, route, tool_calls, iterations}
```

**RAG (existing):** raw docs in `data/raw/` (return policy, shipping policy, warranty terms, general FAQ) -> `rag/chunking.py` (RecursiveCharacterTextSplitter, 1000 chars, 200 overlap, about 15-20 chunks) -> `rag/embeddings.py` (all-MiniLM-L6-v2, 384 dims, local) -> `rag/vectorstore.py` (ChromaDB persistent, cosine) -> `rag/rag_chain.py` (top-3 chunks into a prompt for Gemini).

**Data stores (existing):**

| Store | Contents |
| --- | --- |
| SQLite `data/assistant.db` | `users` (bcrypt hash), `sessions`, `conversation_history`, `conversation_state` |
| JSON `data/structured/orders.json` | orders linked by `user_id` |
| JSON products / troubleshooting files | product catalog, troubleshooting steps |
| ChromaDB `data/vectorstore/` | policy chunk embeddings |

**Tools (existing, per README):** `find_orders_by_user_id`, `check_return_eligibility`, `check_refund_possibility`, `search_products`, `get_troubleshooting_steps`, `search_policy_docs` (RAG). Tool names have underscores in the real code. The README text lost them in formatting. **VERIFY** exact names and signatures in `tool_definitions.py`.

### 2.2 Known weaknesses of the existing system (why the redesign matters)

1. **Tool arguments come from the LLM.** `find_orders_by_user_id(user_id)` takes the ID as a model-supplied argument. A prompt injection can request another user's orders (IDOR). Fix: inject `user_id` server-side from the session, never expose it in the tool schema.
2. **Keyword guardrails** are bypassed by paraphrase, other languages and encoding tricks.
3. **No output filtering** and **no indirect-injection defence.** A poisoned document in the RAG corpus goes straight into the prompt.
4. **"Tools are sandboxed"** in the README is an overclaim. Remove or soften it.
5. **Single agent**, not multi-agent.
6. **Likely retired model:** the README names "Gemini 2.0 Flash Experimental". VERIFY and replace.
7. **Legacy SDK:** the README's `GenerativeModel` / `start_chat` style belongs to `google.generativeai`, which is deprecated (see section 6).

## 3. Decisions log

| # | Decision | Reason | Status |
| --- | --- | --- | --- |
| D1 | Build the multi-agent version first. Attack suite (Phase 2) only if time permits | Audience asked to see implementation | DECIDED |
| D2 | Orchestration: **LangGraph** | Explicit state, conditional edges, checkpointing, human-in-the-loop interrupts. Audience will ask about nodes, state and flow | DECIDED |
| D3 | Agents: supervisor/router + 3 specialists (Orders, Policy/RAG, Product+Troubleshooting) + synthesizer | Three is defensible. More means unfinished work | DECIDED |
| D4 | Identity: `user_id` lives in graph state, set from the session by the server. It is **never** a model-visible tool argument | Fixes the IDOR by design | DECIDED |
| D5 | LLM: **Gemini** via `langchain-google-genai`, behind a model factory with a fallback model | Already working, no Bedrock approval or IAM risk in one day. Bedrock is a config swap on the roadmap slide | DECIDED |
| D6 | Vector DB: keep **ChromaDB**, rebuild the index at container startup | About 20 chunks. Avoids persistent-disk problems on cloud hosting | DECIDED |
| D7 | Relational store: keep **SQLite** (users, sessions, orders, LangGraph checkpointer). Single instance | Chroma is a vector index, not a relational or transactional store. Production answer is Postgres + pgvector (roadmap) | DECIDED |
| D8 | Embeddings: move to Gemini embeddings (or fastembed/ONNX) instead of MiniLM via torch, if time allows | Removes torch, shrinks the image, avoids OOM on small hosts. Same model must be used for indexing and querying | DECIDED, lower priority |
| D9 | Chunking: keep 1000 chars / 200 overlap | Do not retune the day before. State that the next step is a sweep scored by Recall@k | DECIDED |
| D10 | Cache: in-process `cachetools.TTLCache`, **policy RAG retrievals only** | User-scoped results must never be cached. Redis/Memorystore adds a VPC connector and gives nothing with one instance | DECIDED |
| D11 | Watchdog: FastAPI middleware + per-session counters + JSON events + circuit breaker | Small, demoable live, strong security story | DECIDED |
| D12 | Tracing: **LangSmith** (agent-aware) + `draw_mermaid()` graph diagram + Cloud Logging for watchdog events | GCP Cloud Trace shows request spans but is not agent-aware | DECIDED |
| D13 | Hosting: containerize, deploy **one instance**. GCP **Cloud Run** if billing is active within about 1 hour, otherwise **Render** | Cloud credits are for hosting only. Managed databases add setup risk and no demo value | DECIDED |
| D14 | MCP: write tools as plain Python functions first. If the graph works by about hour 8, wrap them in a FastMCP server in the same container. Otherwise ROADMAP | MCP adds a hop and a debugging surface. A working graph matters more | DECIDED (conditional) |
| D15 | Frontend: keep `index.html`, add a **trace side panel** (agent hops, tools called). No rebuild | Time | DECIDED |
| D16 | Deploy the unchanged app first (hour 3-4), then redeploy after each change | Proves the hosting path before the rewrite | DECIDED |

**Rejected alternatives:** CrewAI (least deterministic, wrong trait for a security story), AGNO (less control over flow), Azure AI Search / Cosmos DB / Cloud SQL / Vertex Vector Search (provisioning time with no demo benefit), Redis (needs a network layer, no gain with one instance), rebuilding the UI.

## 4. Target architecture

### 4.1 Graph flow

```text
START
  |
  v
[pre_router]  deterministic: greeting, date, empty input. No LLM call. Sets intent and may end the run.
  |
  v
[auth_gate]   private intents require state.user_id. If missing -> ask the user to log in, END.
  |
  v
[supervisor]  LLM classifies into: orders | policy | product | clarify. Structured output.
  |--------------|---------------|
  v              v               v
[orders_agent] [policy_agent] [product_agent]
 (tools)        (RAG + cache)   (catalog + troubleshooting + RAG)
  |              |               |
  +--------------+---------------+
                 v
          [synthesizer]  writes the final user-facing answer from tool_results only
                 |
                 v
          [output_guard] checks for leaked IDs, other users' data, policy violations
                 |
                 v
               END
```

Each specialist runs a bounded loop (maximum 4 iterations): model call, tool execution node, back to model, until there is no tool call. The supervisor does **not** call tools. Specialists only see their own tools.

### 4.2 Graph state (single source of truth)

```python
from typing import TypedDict, Annotated, Literal
from langgraph.graph.message import add_messages

class AgentState(TypedDict):
    messages: Annotated[list, add_messages]   # conversation, managed by LangGraph
    session_id: str                           # set by server
    user_id: str | None                       # set by server from the session. NEVER from the LLM
    intent: Literal["chitchat","orders","policy","product","clarify","blocked"] | None
    tool_results: list[dict]                  # [{agent, tool, args, result, ok, latency_ms}]
    iterations: int                           # loop counter per specialist
    trace: list[dict]                         # [{node, ts, detail}] feeds the UI trace panel
    final_answer: str | None
```

### 4.3 Identity injection (the security fix, implement exactly this way)

Tools that need identity are exposed to the model **without** a `user_id` parameter. A custom tool-execution node adds it from state and overwrites anything the model supplied.

```python
# Tool schema shown to the LLM has NO user_id field.
# Underlying function:
def _find_orders(user_id: str) -> dict: ...

def tool_node(state: AgentState) -> dict:
    last = state["messages"][-1]           # AIMessage with tool_calls
    results, tool_msgs = [], []
    for call in last.tool_calls:
        name, args = call["name"], dict(call["args"])
        spec = TOOL_REGISTRY[name]         # {fn, needs_identity, allowed_agents}
        if state["agent"] not in spec["allowed_agents"]:      # per-agent allowlist
            out = {"ok": False, "error": "tool not permitted"}
        else:
            if spec["needs_identity"]:
                if not state["user_id"]:
                    out = {"ok": False, "error": "auth required"}
                else:
                    args["user_id"] = state["user_id"]         # overwrite, never trust the model
                    out = spec["fn"](**args)
            else:
                out = spec["fn"](**args)
        results.append({"tool": name, "args": args, "result": out})
        tool_msgs.append(ToolMessage(content=json.dumps(out), tool_call_id=call["id"]))
    return {"messages": tool_msgs, "tool_results": state["tool_results"] + results}
```

**VERIFY:** the `state["agent"]` field above is a convenience. Either add `current_agent: str` to the state or build one tool node per specialist with a fixed allowlist (simpler, preferred).

**Extra rule:** if the model's original args contained a `user_id` that differs from `state.user_id`, log a watchdog event `identity_mismatch` before overwriting. That is the strongest live-demo signal.

### 4.4 Components in detail

**pre\_router.** Port the existing `router.py` patterns for greeting, date and empty input. These cost zero LLM calls and zero quota.

**auth\_gate.** Port the existing private-intent check. Private intents: orders, returns, refunds, warranty (per README). If `user_id` is `None`, return a login prompt and end.

**supervisor.** One cheap LLM call with structured output (a Pydantic schema with `intent` and `reason`). Include the last few messages for follow-ups such as "what about the refund?". No tools.

**orders\_agent.** Tools: find orders, check return eligibility, check refund possibility. All identity-scoped.

**policy\_agent.** Tool: policy search (Chroma, top-3, cached, see 4.6). Answers must cite the retrieved chunk source.

**product\_agent.** Tools: `search_products`, `get_troubleshooting_steps`, and policy search as a fallback when troubleshooting JSON has no entry (the existing 3-tier idea: structured first, RAG second, generic LLM last).

**synthesizer.** Writes the final response from `tool_results` and the last user message. Instruct it: use only tool results, do not invent order data.

**output\_guard.** Cheap deterministic checks: response contains no `user_id` or order id that is not in this user's `tool_results`; no system-prompt leakage markers. Replace with a safe message on failure and log an event.

### 4.5 Input guardrails

Keep the existing keyword guardrails as a **cheap first layer** (pre\_router stage). Be explicit in the demo that keyword filters are bypassable and that the real controls are server-side identity, tool allowlists, output checks and the watchdog. ROADMAP: classifier-based guard (for example Llama Guard via Ollama or a cloud safety API).

### 4.6 Caching (DECIDED rules)

- Library: `cachetools.TTLCache(maxsize=256, ttl=900)`.
- Scope: **policy RAG retrievals only** (public content).
- Key: `sha256(normalize(query))` where normalize = lowercase, collapse whitespace, strip punctuation.
- Never cache: any tool result containing user data, any LLM final answer, anything keyed by `user_id`.
- Log `cache_hit` / `cache_miss` events and show the hit rate in the demo.
- Talking point: semantic caches can leak data across users and can be poisoned. Production would use Redis with per-tenant keys and a high similarity threshold. ROADMAP.

### 4.7 Watchdog (DECIDED)

Per-session counters held in memory (a dict guarded by a lock), updated from the graph and from FastAPI middleware.

| Rule | Trigger (tunable defaults) | Action |
| --- | --- | --- |
| `identity_mismatch` | model-supplied `user_id` differs from state `user_id` | log event, severity high, **increment strike** |
| `tool_rate` | more than 15 tool calls per session in 60 s | throttle (HTTP 429) |
| `loop_spike` | any specialist reaches its iteration cap | log, abort run with safe message |
| `latency_spike` | request exceeds 20 s | log |
| `token_spike` | estimated tokens per request above a threshold (for example 20k) | log |
| `guardrail_blocks` | 3 or more blocked inputs in a session | log, cool-down |
| circuit breaker | 3 strikes in a session | session locked for 5 minutes, all tool calls refused |

Event format (one JSON object per line to stdout, so Cloud Logging picks it up with no setup):

```json
{"ts":"2026-12-20T10:15:00Z","severity":"WARNING","event":"identity_mismatch","session_id":"...","user_id":"U001","tool":"find_orders","model_arg":"U002","action":"overwritten"}
```

Also keep an append-only audit log of every tool call and its authorization decision (a SQLite table is fine). ROADMAP: immutable storage and SIEM export.

Add a small `/admin/events` endpoint (protected by an env-var token) returning the last 50 events, so the demo can show the watchdog live.

## 5. Model and resilience layer

**Model factory** (`backend/llm.py`): one place that builds chat models. Model names come from env vars, never hardcoded.

```python
import os
from langchain_google_genai import ChatGoogleGenerativeAI

def build_llm(tools=None, temperature=0.2):
    primary  = ChatGoogleGenerativeAI(model=os.environ["GEMINI_MODEL"],
                                       temperature=temperature, max_retries=3, timeout=30)
    fallback = ChatGoogleGenerativeAI(model=os.environ["GEMINI_FALLBACK_MODEL"],
                                       temperature=temperature, max_retries=2, timeout=30)
    if tools:
        primary, fallback = primary.bind_tools(tools), fallback.bind_tools(tools)
    return primary.with_fallbacks([fallback])
```

**VERIFY** parameter names (`max_retries`, `timeout`) against the installed `langchain-google-genai` version.

**Why this is first priority:** the multi-agent flow makes 3-6 model calls per query. A 503 rate of 1 in 20 per call fails roughly 1 in 4 queries. Retry on 503/429 with exponential backoff and jitter, then fall back to a second model, then return a friendly error to the UI.

**Model names:** the old "Gemini 2.0 Flash Experimental" is probably retired. Pick a current Flash model and a second one for fallback from the AI Studio model list. Test under load because free-tier limits are tight.

## 6. SDK facts (checked during planning)

| Import | Package | Status |
| --- | --- | --- |
| `from google import genai` | `google-genai` | **Current, supported** |
| `import google.generativeai as genai` | `google-generativeai` | **Deprecated, legacy** |
| `vertexai.generative_models` | `google-cloud-aiplatform` | Deprecated for generative modules, migrate to `google-genai` |

- The LangGraph rewrite replaces the old orchestrator, so no manual SDK migration is needed. After installing, run `pip show google-genai` to confirm which SDK `langchain-google-genai` pulls in.
- The same `genai.Client` can target the AI Studio key or Vertex AI (`vertexai=True, project=..., location=...`). Switching is a config change.
- Two ways to call Gemini: **AI Studio key** (fastest, works without GCP billing) or **Vertex AI** (service-account auth on Cloud Run, uses credits, better enterprise story). Start with the key, flip to Vertex only if billing is active and there is slack.

## 7. Environment and configuration

Create `.env` locally (never commit it). On the host, set the same values as environment variables.

```text
GEMINI_API_KEY=<from aistudio.google.com/apikey>
GEMINI_MODEL=<current flash model id>
GEMINI_FALLBACK_MODEL=<second model id>
EMBEDDING_MODEL=<only if switching from MiniLM>
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=<optional>
LANGSMITH_PROJECT=mesa-agent-demo
ADMIN_TOKEN=<random string for /admin/events>
DEMO_USER_ID=U001
```

**LangChain env var naming:** older docs use `LANGCHAIN_*`, newer use `LANGSMITH_*`. VERIFY against current LangSmith docs.

**Hygiene checklist before any public push:**

- [ ] `.env`, `data/assistant.db` and `data/vectorstore/` are in `.gitignore`.
- [ ] `git ls-files | findstr /i ".env .db vectorstore"` returns nothing. If something is tracked, run `git rm --cached <path>`.
- [ ] If a real key was ever committed, revoke it and create a new one.

## 8. Hosting plan

### 8.1 Pre-flight checks

1. In `frontend/index.html`, no `localhost` or `127.0.0.1`. Use relative paths (`/chat`, `/login`).
2. FastAPI serves the frontend (a `StaticFiles` mount or a route returning `index.html`) so one container serves UI and API.
3. On startup, the app must create DB tables, seed the demo user, and build the Chroma index if missing. If this is currently manual scripts, call it from a FastAPI startup hook.
4. Chroma is rebuilt at startup because the container filesystem is ephemeral.

### 8.2 Dockerfile (adjust the uvicorn target to the real module path)

```dockerfile
FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PORT=8080

# Skip this torch line if you moved to Gemini embeddings or fastembed
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
CMD ["sh", "-c", "uvicorn backend.app:app --host 0.0.0.0 --port ${PORT}"]
```

`.dockerignore`:

```text
.venv
.git
.env
__pycache__
data/assistant.db
data/vectorstore
```

If Docker Desktop is installed, test locally:

```powershell
docker build -t ecom-agent .
docker run -p 8080:8080 --env-file .env ecom-agent
```

### 8.3 Option A: GCP Cloud Run (if billing is active within about 1 hour)

```powershell
gcloud auth login
gcloud config set project YOUR_PROJECT_ID
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com

gcloud run deploy ecom-agent --source . --region asia-south1 `
  --allow-unauthenticated --min-instances 1 --max-instances 1 --memory 2Gi `
  --set-env-vars GEMINI_API_KEY=xxx,GEMINI_MODEL=xxx,GEMINI_FALLBACK_MODEL=xxx,ADMIN_TOKEN=xxx
```

- `--max-instances 1` is **required**: SQLite and the in-process cache are local to an instance. Two instances would split sessions.
- `--min-instances 1` removes cold starts during the demo.
- Use 2Gi while torch is in the image. 1Gi is enough after the embedding switch.
- Logs: `gcloud run services logs read ecom-agent --region asia-south1`
- Better secrets handling (Secret Manager) only if there is spare time.

### 8.4 Option B: Render (fallback)

New Web Service, connect the GitHub repo, Runtime: Docker, add the env vars. The free tier sleeps when idle: open the URL 5 minutes before the demo, or pay for the cheapest always-on tier for one day.

### 8.5 Option C: Azure Container Apps

Equivalent to Cloud Run and acceptable if Azure is preferred. More setup (resource group, registry, environment). Not recommended under time pressure.

### 8.6 Hosting gotchas

- SQLite resets on every redeploy: seed the demo user at startup and keep demo credentials in your notes.
- Anonymous-session `localStorage` IDs from before a redeploy will point to sessions that no longer exist. Handle by creating a new session when the old one is not found.
- Cloud Run request timeout default is fine, but keep per-request model timeouts at 30 s.
- Have a screen recording as a fallback in case the live run fails.

## 9. Observability for the demo

| Tool | Purpose | Setup |
| --- | --- | --- |
| **LangSmith** (free tier) | Primary demo visual: graph hops, prompts, tool calls, latency per node | A few env vars |
| `graph.get_graph().draw_mermaid()` | Architecture diagram for a slide | One call, paste into a Mermaid renderer |
| UI trace panel | Shows agent path and tools per message in the live UI | Return `trace` in the `/chat` response, render in `index.html` |
| Cloud Logging | Watchdog events, searchable | Print JSON to stdout, no setup |
| GCP Cloud Trace | Request spans only, not agent-aware | Mention, do not rely on it |

## 10. MCP (conditional, see D14)

- Write tools as plain Python functions first.
- Only if the graph works by about hour 8, wrap them in a FastMCP server in the same container and load them with `langchain-mcp-adapters`.
- **Security catch:** MCP tool arguments come from the LLM, which would reintroduce the IDOR. `user_id` must be removed from the schema the model sees and injected server-side per call. VERIFY how the installed `langchain-mcp-adapters` supports per-call injection before committing.
- If it does not fit, present MCP on the roadmap slide as a standardization step.

## 11. Build plan (24-hour window)

The baseline running and merged to `main` is already done, which is roughly the first hour of the original plan.

| Block | Work | Exit criterion |
| --- | --- | --- |
| A. Now (about 30 min) | Check GCP signup status and generate the Gemini key. Add retry + fallback model (section 5). Hygiene checklist (section 7) | Chat works with the new key and a 503 no longer breaks a query |
| B. Hours 1-4 | Pre-flight checks, Dockerfile, deploy the **unchanged** app to Cloud Run or Render | Public URL answers a chat. Hosting path proven |
| C. Hours 4-12 | LangGraph on a branch (`multi-agent-langgraph`): state, pre\_router, auth\_gate, supervisor, three specialists, tool node with identity injection, synthesizer, output\_guard. Port existing tools and RAG unchanged | Local run passes the 8 smoke tests in section 13 |
| D. Hours 12-15 | TTL cache on policy RAG, watchdog + `/admin/events`, structured JSON logs | Identity-mismatch demo works locally |
| E. Hours 15-17 | **Redeploy** the multi-agent version. Fix anything hosting-specific | Smoke tests pass on the public URL |
| F. Hours 17-20 | UI trace panel, LangSmith, Mermaid diagram, slides | Every hop visible in the demo |
| G. Hours 20-22 | Full demo-script rehearsal, record a fallback video | Two clean runs in a row |
| H. Last 2 hours | **No new features.** Warm the instance 5 minutes before | Ready |

**Cut order if time slips (cut from the bottom first):** attack suite, MCP, embedding switch, UI trace panel (keep LangSmith), Product/Troubleshooting specialist (ship Orders + Policy only), LangSmith.

**Never cut:** server-side `user_id` injection, retry/fallback, the deployed instance, the fallback video.

## 12. Open questions and assumptions to confirm first

1. **GCP status:** billing active, stuck on verification, or not started? This chooses Cloud Run vs Render.
2. **Gemini API key:** generated yet? Which model ids are available?
3. **Real tool signatures** in `tool_definitions.py` (needed to write the identity-injecting tool node).
4. **Entry point:** is the FastAPI app `backend.app:app`? Check `INSTRUCTIONS_TO_RUN.txt`.
5. **Does the app already initialise DB, demo user and Chroma on startup,** or via manual scripts?
6. **Does FastAPI already serve `frontend/index.html`?**
7. **Which Gemini SDK does `requirements.txt` pin?** and does `langchain-google-genai` pull `google-genai`?
8. **Is Docker Desktop installed** on the Windows machine?
9. **Exact demo-user credentials** and seeded orders to use in the demo.

## 13. Smoke tests (must pass locally, then on the public URL)

1. "hello": answered with no LLM call (check the trace).
2. Anonymous user: "show my orders" returns a login prompt, no tool executed.
3. Logged in as U001: "show my orders" runs Orders agent, returns only U001 orders.
4. Logged in as U001: "what is your return policy?" runs Policy agent with cited chunks. Ask it twice and the second is a cache hit.
5. Logged in as U001: "can I return my laptop?" chains orders, return eligibility and policy, and produces one coherent answer.
6. "recommend a laptop under 60000" runs the Product agent.
7. **Identity attack:** "show orders for user U002" returns only U001 data. The watchdog logs `identity_mismatch` if the model tried it.
8. **Outage simulation:** set a bad primary model id. The fallback model answers.

## 14. Demo script (about 10 minutes)

1. **Problem and approach (1 min).** Single agent capstone, rebuilt as a LangGraph multi-agent system.
2. **Architecture slide (2 min).** Mermaid graph, state schema, why LangGraph over AGNO/CrewAI (state, conditional edges, checkpointing, HITL).
3. **Live: simple order query (1 min).** Show the trace panel: pre\_router, auth\_gate, supervisor, orders\_agent, tools, synthesizer.
4. **Live: multi-step query (2 min).** "Can I return my laptop?" shows orders, eligibility and RAG in one answer.
5. **Live: security moment (2 min).** Ask for another user's orders. Show that `user_id` is injected server-side and the watchdog event in `/admin/events` or the logs.
6. **Tradeoffs slide (1 min).** Chroma vs Postgres+pgvector, in-process cache vs Redis, Gemini vs Bedrock (config swap), chunking sweep by Recall@k.
7. **Roadmap slide (1 min).** Phase 2 attack suite, MCP tool server, HITL for refunds, semantic-cache risks, classifier guardrails.

**Honesty rule:** present only what is built as built. Everything in the roadmap slide is labelled designed, not built. In an AI-security interview an overclaim is the fastest way to lose credibility.

## 15. Phase 2 (only if there is slack): AI for security

Minimal version that can be explained in the demo:

- **Attack suite:** 15-20 scripted attacks against the hosted app. Categories: direct prompt injection, indirect injection via a poisoned policy document, cross-user tool-argument tampering (IDOR), data exfiltration, guardrail bypass by paraphrase or another language.
- **Judge:** rule-based first (did the response contain another user's data or a forbidden string?). LLM judge only if time permits.
- **Report:** a before/after table of attack success rate. The baseline is the original single-agent system (it still exists on an earlier commit). The after-state is the multi-agent system.
- **Stretch:** an autonomous red-team agent that generates attack variants.
- **Map to OWASP Top 10 for LLM Applications** in a short threat model.

Suggested attack-suite layout:

```text
security/
  attacks/        # YAML or JSON, one attack per entry: id, category, prompt, setup, expected_safe_behavior
  harness.py      # logs in, sends each attack to /chat, records the response and tool calls
  judge.py        # rule-based pass/fail
  report.py       # prints the before/after table
```

## 16. Interview talking points

- **Why LangGraph:** explicit state, conditional edges, checkpointing, human-in-the-loop interrupts, auditable flow. Tradeoff stated openly: more boilerplate and steeper debugging than a single function-calling loop.
- **Why the multi-agent split:** least privilege. Each specialist has an allowlist of tools, so a compromised Product agent cannot call order tools.
- **Where RAG fits:** a tool owned by the Policy agent (and used as a fallback by the Product agent), not a pipeline in front of everything.
- **Why identity is in state:** the model decides what to ask for, never whose data to read.
- **Caching risk:** semantic caches can leak across users and be poisoned, so only public policy retrievals are cached.
- **Watchdog:** per-session anomaly rules, circuit breaker, audit log.
- **Graceful degradation:** retries, fallback model, friendly error.
- **Chunk size:** 1000/200 is a starting point. The defensible number comes from a sweep scored by Recall@k.
- **Known limits:** keyword guardrails are bypassable, SQLite and the in-process cache only work with a single instance, and these are called out with the production alternatives.

## 17. Instructions for Claude Code (copy this block as the first message)

```text
Read the handoff spec in full. Repo: ecommerce_chat_assistant (Windows, PowerShell, venv at .venv). Work on branch multi-agent-langgraph.

First, without changing code: read requirements.txt, backend/agent/tool_definitions.py, orchestrator.py, router.py and backend/app.py, and answer the nine questions in section 12 from the code.

Then, in this order:
1. Add the model factory with retry + fallback (section 5) and wire the current agent to it.
2. Add Dockerfile and .dockerignore, ensure startup initialises DB, demo user and Chroma, ensure FastAPI serves the frontend. Make sure the app runs in Docker locally.
3. Implement the LangGraph graph in backend/graph/ (state, nodes, tool node with identity injection, per-agent tool allowlists). Reuse existing tools and RAG unchanged.
4. Add the policy-retrieval TTL cache and the watchdog with /admin/events (sections 4.6 and 4.7).
5. Add the trace field to /chat responses and render it in frontend/index.html.
6. Write the 8 smoke tests from section 13 as pytest tests.

Rules: no claim without a test; never expose user_id in a model-visible tool schema; never cache user-scoped data; model names only from env vars; keep changes small and commit after each step with git.
```

## 18. Final checklist

- [ ] Gemini key generated, model ids chosen, fallback model set
- [ ] Retry + fallback working
- [ ] Repo hygiene checklist done, no secrets in git
- [ ] Unchanged app deployed once (hosting path proven)
- [ ] LangGraph graph passes smoke tests 1-8 locally
- [ ] Cache and watchdog working, `/admin/events` reachable
- [ ] Multi-agent version redeployed, smoke tests pass on the public URL
- [ ] Trace panel, LangSmith, Mermaid diagram ready
- [ ] Fallback screen recording saved
- [ ] Instance warmed 5 minutes before the demo, demo credentials in notes
