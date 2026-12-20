import os
from pathlib import Path

from dotenv import load_dotenv
from google import genai

PROJECT_ROOT = Path(__file__).resolve().parents[1]
GEMINI_MODEL_NAME = "gemini-3.8-flash"


def get_llm(provider: str = "gemini") -> genai.Client:
    if provider != "gemini":
        raise ValueError(f"Provider '{provider}' not supported yet! Only 'gemini' available.")

    load_dotenv(PROJECT_ROOT / ".env")
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise ValueError("Missing GEMINI_API_KEY in the project-root .env file.")

    return genai.Client(api_key=api_key)

