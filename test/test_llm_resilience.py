"""Unit tests for backend/llm.py retry + fallback policy. No network calls."""
import sys
from pathlib import Path

import pytest
from google.genai import errors

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import llm  # noqa: E402


class FakeModels:
    def __init__(self, script):
        # script: {model_name: [exception_or_response, ...]} consumed in order
        self.script = {m: list(v) for m, v in script.items()}
        self.calls = []

    def generate_content(self, model, contents, config=None):
        self.calls.append(model)
        outcome = self.script[model].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeClient:
    def __init__(self, script):
        self.models = FakeModels(script)


def api_error(code):
    cls = errors.ServerError if code >= 500 else errors.ClientError
    return cls(code, {"error": {"code": code, "message": f"fake {code}", "status": "X"}})


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "primary")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "fallback")
    monkeypatch.setenv("LLM_MAX_RETRIES", "2")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)

    def install(script):
        client = FakeClient(script)
        monkeypatch.setattr(llm, "get_client", lambda: client)
        return client.models

    return install


def test_transient_503_is_retried_on_same_model(setup):
    models = setup({"primary": [api_error(503), "ok"], "fallback": []})
    assert llm.generate("hi") == "ok"
    assert models.calls == ["primary", "primary"]


def test_persistent_503_falls_back(setup):
    models = setup({"primary": [api_error(503)] * 3, "fallback": ["ok-fallback"]})
    assert llm.generate("hi") == "ok-fallback"
    assert models.calls == ["primary"] * 3 + ["fallback"]


def test_bad_model_id_404_falls_back_without_retry(setup):
    models = setup({"primary": [api_error(404)], "fallback": ["ok-fallback"]})
    assert llm.generate("hi") == "ok-fallback"
    assert models.calls == ["primary", "fallback"]


def test_timeout_falls_back_without_retry(setup):
    import httpx

    models = setup({"primary": [httpx.ReadTimeout("slow")], "fallback": ["ok-fallback"]})
    assert llm.generate("hi") == "ok-fallback"
    assert models.calls == ["primary", "fallback"]


def test_400_bad_request_fails_fast(setup):
    models = setup({"primary": [api_error(400)], "fallback": ["never"]})
    with pytest.raises(errors.ClientError):
        llm.generate("hi")
    assert models.calls == ["primary"]


def test_all_models_down_raises_api_error(setup):
    setup({"primary": [api_error(503)] * 3, "fallback": [api_error(503)] * 3})
    with pytest.raises(errors.APIError) as exc:
        llm.generate("hi")
    assert exc.value.code == 503


def test_model_names_come_from_env(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    with pytest.raises(llm.LLMConfigError):
        llm.model_chain()
