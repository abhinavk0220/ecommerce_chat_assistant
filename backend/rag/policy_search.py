"""
Retrieval-only policy search with a TTL cache.

The agent tool returns the retrieved chunks with their sources; the policy
agent writes the answer and cites them. No LLM call happens inside the tool.

Cache rules (deliberately narrow):
  * only public policy retrievals are cached, never user-scoped tool results
    and never final LLM answers;
  * the key is sha256 of the normalised query, with no user or session in it,
    because the cached content is identical for every user;
  * in-process TTLCache: correct only because the service runs one instance.
    Multi-instance would need Redis with per-tenant keys (roadmap).
"""

from __future__ import annotations

import hashlib
import re
import string
from pathlib import Path
from threading import Lock
from typing import Any

from cachetools import TTLCache

from observability import log_event

_CACHE: TTLCache = TTLCache(maxsize=256, ttl=900)
_LOCK = Lock()
_STATS = {"hits": 0, "misses": 0}
_PUNCT = str.maketrans("", "", string.punctuation)


def normalize_query(query: str) -> str:
    return re.sub(r"\s+", " ", query.lower().translate(_PUNCT)).strip()


def cache_key(query: str, k: int) -> str:
    return hashlib.sha256(f"{k}|{normalize_query(query)}".encode()).hexdigest()


def _retrieve(query: str, k: int) -> list[dict[str, Any]]:
    from rag.rag_chain import dedupe_docs
    from rag.vectorstore import get_vectorstore

    docs = dedupe_docs(get_vectorstore().as_retriever(search_kwargs={"k": k}).invoke(query))
    return [
        {
            "doc": i,
            "source": Path(str(d.metadata.get("source", "unknown"))).name,
            "text": d.page_content,
        }
        for i, d in enumerate(docs, start=1)
    ]


def search_policy(query: str, k: int = 3) -> dict[str, Any]:
    key = cache_key(query, k)
    with _LOCK:
        cached = _CACHE.get(key)
    if cached is not None:
        _STATS["hits"] += 1
        log_event("cache_hit", cache="policy_retrieval", key=key[:12], hit_rate=hit_rate())
        return {**cached, "cached": True}

    _STATS["misses"] += 1
    result = {"ok": True, "query": query, "chunks": _retrieve(query, k)}
    with _LOCK:
        _CACHE[key] = result
    log_event("cache_miss", cache="policy_retrieval", key=key[:12], hit_rate=hit_rate())
    return {**result, "cached": False}


def hit_rate() -> float:
    total = _STATS["hits"] + _STATS["misses"]
    return round(_STATS["hits"] / total, 3) if total else 0.0


def cache_stats() -> dict[str, Any]:
    return {**_STATS, "size": len(_CACHE), "hit_rate": hit_rate()}
