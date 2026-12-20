"""
Idempotent setup: demo users in SQLite and the Chroma policy index.

Runs in two places:
  * the Docker build (`python bootstrap.py`), so the image ships with the
    index, the seeded DB and the embedding model already downloaded;
  * FastAPI startup, where it is a no-op if the build already did the work
    (and does the work for a fresh local checkout).
"""

from __future__ import annotations

import time

from database.db_manager import db
from database.seed_data import DUMMY_USERS, seed_users
from observability import log_event
from rag.vectorstore import VECTORSTORE_DIR


def ensure_users() -> None:
    missing = [u["email"] for u in DUMMY_USERS if not db.get_user_by_email(u["email"])]
    if missing:
        seed_users()
        log_event("bootstrap_users_seeded", count=len(missing))


def ensure_index() -> None:
    if (VECTORSTORE_DIR / "chroma.sqlite3").exists():
        return
    from rag.chunking import load_raw_documents, split_documents
    from rag.vectorstore import build_vectorstore_from_chunks

    started = time.perf_counter()
    chunks = split_documents(load_raw_documents(), chunk_size=1000, chunk_overlap=200)
    vectordb = build_vectorstore_from_chunks(chunks)
    log_event("bootstrap_index_built", chunks=len(chunks),
              embeddings=vectordb._collection.count(),
              seconds=round(time.perf_counter() - started, 1))


def warm_up() -> None:
    """Load the embedding model and open the index once, so the first query is not slow."""
    from rag.vectorstore import get_vectorstore

    get_vectorstore()


def run() -> None:
    ensure_users()
    ensure_index()
    warm_up()


if __name__ == "__main__":
    run()
