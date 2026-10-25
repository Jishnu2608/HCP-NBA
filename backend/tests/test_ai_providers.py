"""Provider channel for the shared AI layer: local Ollama only, never a cloud, never silent."""

import socket

import pytest
from pydantic import ValidationError

from app.ai import providers
from app.ai.contracts import GenerationMessage, GenerationRequest
from app.ai.providers import (
    DataPolicyError,
    OllamaProvider,
    ProviderError,
    ProviderNotConfigured,
    assert_local_provider,
    get_provider,
)
from app.core.config import Settings


def _settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


def _request(identifiable: bool = False) -> GenerationRequest:
    return GenerationRequest(
        artifact="case_brief",
        prompt_version="4",
        messages=[GenerationMessage(role="user", content="hello")],
        json_schema={"type": "object"},
        contains_identifiable_data=identifiable,
    )


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def test_default_is_the_local_ollama_model():
    provider = get_provider(_settings())
    assert isinstance(provider, OllamaProvider)
    assert provider.is_local and provider.base_url == "http://127.0.0.1:11434"
    assert provider.model == "qwen3.5:9b-q4_K_M"


@pytest.mark.parametrize(
    ("url", "model"),
    [
        ("https://ollama.com", "qwen3.5:9b-q4_K_M"),
        ("http://10.0.0.5:11434", "qwen3.5:9b-q4_K_M"),
        ("http://127.0.0.1:11434", "gemma4:31b-cloud"),
        ("http://127.0.0.1:11434", ""),
    ],
)
def test_ollama_refuses_remote_hosts_and_cloud_tags(url, model):
    with pytest.raises(ProviderNotConfigured):
        get_provider(_settings(ai_ollama_base_url=url, ai_ollama_model=model))


def test_off_and_unknown_providers_raise_instead_of_falling_back():
    with pytest.raises(ProviderNotConfigured):
        get_provider(_settings(ai_provider="off"))
    # A settings object altered after loading (never valid at load) is refused again here.
    for choice in ("openai", "", "cloud", "anthropic"):
        with pytest.raises(ProviderNotConfigured):
            get_provider(_settings().model_copy(update={"ai_provider": choice}))


@pytest.mark.parametrize("choice", ["cloud", "openai", "anthropic", "gemini", "azure_openai", ""])
def test_settings_refuse_every_provider_but_local_ollama(choice):
    with pytest.raises(ValidationError, match="ollama"):
        _settings(ai_provider=choice)


@pytest.mark.parametrize(
    "overrides",
    [
        {"ai_cloud_vendor": "anthropic"},
        {"ai_cloud_model": "claude"},
        {"ai_cloud_base_url": "https://api.anthropic.com"},
        {"ai_cloud_api_key_env": "ANTHROPIC_API_KEY"},
        {"allow_external_identifiable_data": True},
    ],
)
def test_any_cloud_setting_stops_start_up(overrides, monkeypatch, no_network):
    monkeypatch.setenv("NBA_TEST_CLOUD_KEY", "placeholder-not-a-real-key")
    with pytest.raises(ValidationError, match="external model providers are not supported"):
        _settings(**overrides)


def test_no_cloud_provider_class_exists():
    assert not hasattr(providers, "CloudProvider")
    assert not hasattr(providers, "check_data_policy")


def test_only_local_provider_objects_may_receive_a_request():
    local = OllamaProvider("http://127.0.0.1:11434", "qwen3.5:9b-q4_K_M", 5)
    assert_local_provider(local)

    class Remote:
        name, model, is_local = "remote", "m", False

    for obj in (Remote(), object()):
        with pytest.raises(DataPolicyError):
            assert_local_provider(obj)


def test_ollama_request_carries_the_schema_and_returns_untrusted_text(monkeypatch):
    provider = OllamaProvider("http://127.0.0.1:11434", "qwen3.5:9b-q4_K_M", 5)
    sent = {}

    def fake_post(path, body):
        sent.update(path=path, body=body)
        return {"message": {"content": '{"ok": true}'}, "prompt_eval_count": 3, "eval_count": 4}

    monkeypatch.setattr(provider, "_post", fake_post)
    result = provider.generate(_request())
    assert sent["path"] == "/api/chat"
    assert sent["body"]["format"] == {"type": "object"}
    assert sent["body"]["think"] is False and sent["body"]["stream"] is False
    assert result.text == '{"ok": true}' and result.is_local and result.output_tokens == 4


def test_ollama_failure_is_a_provider_error_not_a_crash(monkeypatch):
    provider = OllamaProvider("http://127.0.0.1:11434", "qwen3.5:9b-q4_K_M", 5)

    def broken(path, body):
        raise OSError("connection refused")

    monkeypatch.setattr(provider, "_post", broken)
    with pytest.raises(ProviderError):
        provider.generate(_request())
