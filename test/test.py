"""Gemini smoke test through the model factory. Run from the repo root: python -m test.test"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from llm import generate, llm_backend, model_chain  # noqa: E402

print(f"backend={llm_backend()} models={model_chain()}")
response = generate("Hey! Gemini setup is working. Confirm in one sentence.", purpose="smoke_test")
print(response.text)
