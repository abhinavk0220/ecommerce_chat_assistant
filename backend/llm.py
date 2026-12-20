"""
Model factory and resilient Gemini calls.

One place that builds the Gemini client and calls it. Model names and the
backend come from environment variables only:

    LLM_BACKEND            aistudio (default) | vertex
    GEMINI_MODEL           primary model id                     (required)
    GEMINI_FALLBACK_MODEL  used when the primary keeps failing  (optional)
    GEMINI_API_KEY         aistudio backend only
    GOOGLE_CLOUD_PROJECT   vertex backend only
    GOOGLE_CLOUD_LOCATION  vertex backend only, default "global"
    LLM_TIMEOUT_S          per-request timeout, default 30
    LLM_MAX_RETRIES        retries per model on transient errors, default 3

Call policy for generate():
  * 429 / 5xx: retry the same model with exponential backoff + jitter.
  * Client timeout: go straight to the fallback (retrying costs another full timeout).
  * Still failing, or 403 / 404 (model unavailable or bad id): try the fallback.
  * Any other error (400 bad request, 401 bad key): raise at once, because the
    fallback model would fail the same way.
  * All models failed: re-raise the last google.genai APIError so callers can
    turn it into a friendly message.
"""

from __future__ import annotations

import os
import random
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

from observability import log_event

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

RETRYABLE_CODES = {429, 500, 502, 503, 504}
FALLBACK_CODES = RETRYABLE_CODES | {403, 404}


class LLMConfigError(RuntimeError):
    """The LLM backend is not configured (missing key, model or project)."""


def llm_backend() -> str:
    return os.getenv("LLM_BACKEND", "aistudio").strip().lower()


def model_chain() -> list[str]:
    primary = os.getenv("GEMINI_MODEL", "").strip()
    fallback = os.getenv("GEMINI_FALLBACK_MODEL", "").strip()
    if not primary:
        raise LLMConfigError("GEMINI_MODEL is not set in the environment or .env.")
    return [primary] + ([fallback] if fallback and fallback != primary else [])


@lru_cache(maxsize=1)
def get_client() -> genai.Client:
    http_options = types.HttpOptions(timeout=int(float(os.getenv("LLM_TIMEOUT_S", "30")) * 1000))
    backend = llm_backend()

    if backend == "vertex":
        project = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
        if not project:
            raise LLMConfigError("GOOGLE_CLOUD_PROJECT is required when LLM_BACKEND=vertex.")
        # Auth: the Cloud Run service account, or `gcloud auth application-default login` locally.
        return genai.Client(
            vertexai=True,
            project=project,
            location=os.getenv("GOOGLE_CLOUD_LOCATION", "global"),
            http_options=http_options,
        )

    if backend == "aistudio":
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            raise LLMConfigError("GEMINI_API_KEY is not set in the environment or .env.")
        return genai.Client(api_key=api_key, http_options=http_options)

    raise LLMConfigError(f"Unknown LLM_BACKEND '{backend}'. Use 'aistudio' or 'vertex'.")


def _chat_model(model: str, temperature: float, max_retries: int):
    from langchain_google_genai import ChatGoogleGenerativeAI

    common = dict(model=model, temperature=temperature, max_retries=max_retries,
                  timeout=float(os.getenv("LLM_TIMEOUT_S", "30")))
    if llm_backend() == "vertex":
        project = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
        if not project:
            raise LLMConfigError("GOOGLE_CLOUD_PROJECT is required when LLM_BACKEND=vertex.")
        return ChatGoogleGenerativeAI(vertexai=True, project=project,
                                      location=os.getenv("GOOGLE_CLOUD_LOCATION", "global"), **common)
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise LLMConfigError("GEMINI_API_KEY is not set in the environment or .env.")
    return ChatGoogleGenerativeAI(google_api_key=api_key, **common)


def build_chat_model(tools: list | None = None, temperature: float = 0.2):
    """
    LangChain chat model for the LangGraph agents: primary with retries, then the
    fallback model. Same env vars and backend switch as generate().
    """
    models = model_chain()
    retries = int(os.getenv("LLM_MAX_RETRIES", "3"))
    runnables = []
    for index, name in enumerate(models):
        chat = _chat_model(name, temperature, max_retries=retries if index == 0 else 1)
        runnables.append(chat.bind_tools(tools) if tools else chat)
    primary, fallbacks = runnables[0], runnables[1:]
    return primary.with_fallbacks(fallbacks) if fallbacks else primary


def build_structured_model(schema, temperature: float = 0.0):
    """Chat model that returns an instance of the given Pydantic schema, with fallback."""
    models = model_chain()
    retries = int(os.getenv("LLM_MAX_RETRIES", "3"))
    runnables = [
        _chat_model(name, temperature, max_retries=retries if i == 0 else 1).with_structured_output(schema)
        for i, name in enumerate(models)
    ]
    return runnables[0].with_fallbacks(runnables[1:]) if len(runnables) > 1 else runnables[0]


def _backoff_seconds(attempt: int) -> float:
    # 1s, 2s, 4s ... capped at 8s, with jitter so retries do not synchronise.
    return min(8.0, 2.0 ** attempt) * random.uniform(0.5, 1.0)


def generate(
    contents: Any,
    config: types.GenerateContentConfig | None = None,
    *,
    purpose: str = "chat",
) -> types.GenerateContentResponse:
    """generate_content with retries and model fallback. `purpose` only labels log events."""
    client = get_client()
    max_retries = int(os.getenv("LLM_MAX_RETRIES", "3"))
    models = model_chain()
    last_exc: Exception | None = None

    for index, model in enumerate(models):
        for attempt in range(max_retries + 1):
            started = time.perf_counter()
            timed_out = False
            try:
                response = client.models.generate_content(model=model, contents=contents, config=config)
            except errors.APIError as exc:
                last_exc, code = exc, exc.code
            except httpx.TimeoutException as exc:
                last_exc, code, timed_out = exc, 504, True
            else:
                if index > 0:
                    log_event("llm_fallback_used", "WARNING", purpose=purpose, model=model,
                              primary=models[0])
                log_event("llm_call", purpose=purpose, model=model, attempt=attempt,
                          latency_ms=round((time.perf_counter() - started) * 1000))
                return response

            # A model that hung for the full timeout (client-side, or Gemini's own
            # DEADLINE_EXCEEDED) is overloaded: retrying costs another full timeout,
            # so go straight to the fallback instead.
            if getattr(last_exc, "status", None) == "DEADLINE_EXCEEDED":
                timed_out = True
            if code in RETRYABLE_CODES and attempt < max_retries and not timed_out:
                delay = _backoff_seconds(attempt)
                log_event("llm_retry", "WARNING", purpose=purpose, model=model, code=code,
                          attempt=attempt + 1, sleep_s=round(delay, 2))
                time.sleep(delay)
                continue

            log_event("llm_model_failed", "ERROR", purpose=purpose, model=model, code=code,
                      error=str(last_exc)[:200])
            if code not in FALLBACK_CODES:
                raise last_exc
            break  # move on to the fallback model

    assert last_exc is not None
    if isinstance(last_exc, errors.APIError):
        raise last_exc
    raise errors.ServerError(504, {"error": {"message": str(last_exc), "status": "DEADLINE_EXCEEDED"}})
