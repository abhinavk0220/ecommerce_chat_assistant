# One container serves the UI, the API, the agents, RAG (Chroma + MiniLM) and SQLite.
# Gemini is the only external dependency.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/app/.hf-cache \
    PORT=8080

WORKDIR /app

# CPU-only torch first, so sentence-transformers does not pull the multi-GB CUDA build.
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY backend ./backend
COPY frontend ./frontend
COPY data/raw ./data/raw
COPY data/structured ./data/structured

# Bake runtime prerequisites into the image: seed the demo users, build the
# Chroma index and download the embedding model. No LLM call, no secrets needed.
WORKDIR /app/backend
RUN python bootstrap.py

# Run as an unprivileged user; it only needs to write SQLite under /app/data.
RUN useradd --create-home --uid 10001 app && chown -R app:app /app
USER app

# The embedding model is already in the image; never reach out to the HF hub at runtime.
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1

EXPOSE 8080
CMD exec uvicorn app:app --host 0.0.0.0 --port ${PORT} --workers 1
