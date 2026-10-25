"""Provider adapters behind one interface. Local Ollama is the only provider that can be selected.

Selection happens on the server from settings (`NBA_AI_PROVIDER`): "ollama" or "off". There
is no automatic fallback from one provider to another: a provider that is off, misconfigured
or failing raises, and the calling operation shows its deterministic template instead.

No external or cloud model provider exists in this code base. Settings refuse any provider
other than "ollama" or "off" at load time (app/core/config.py), `get_provider` refuses
everything else again, and `assert_local_provider` refuses any provider object that is not
local before a request is built. Adding a hosted provider later is a reviewed code change,
not a setting.
"""

import json
import time
import urllib.request
from typing import Protocol
from urllib.parse import urlparse

from app.ai import netguard
from app.ai.contracts import GenerationRequest, GenerationResult
from app.core.config import Settings, get_settings

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class ProviderError(RuntimeError):
    """The provider could not produce an answer. The artifact falls back to its template."""


class ProviderNotConfigured(ProviderError):
    """The selected provider is off or incomplete. Never silently replaced by another."""


class DataPolicyError(ProviderError):
    """The request may not be sent to this provider (for example identifiable data to a cloud)."""


class ModelProvider(Protocol):
    name: str
    model: str
    is_local: bool

    def generate(self, request: GenerationRequest) -> GenerationResult: ...


def assert_local_provider(provider: ModelProvider) -> None:
    """Only a provider running on this machine may receive a request. There is no override."""
    if not getattr(provider, "is_local", False):
        raise DataPolicyError(f"provider {getattr(provider, 'name', '?')!r} is not local")


class OllamaProvider:
    """Local Ollama on this machine. Loopback only, no proxy, no cloud model tags."""

    name = "ollama"
    is_local = True

    def __init__(self, base_url: str, model: str, timeout: float) -> None:
        if urlparse(base_url).hostname not in LOOPBACK:
            raise ProviderNotConfigured(f"Ollama must run on this machine, not {base_url}")
        if not model or "cloud" in model.lower():
            raise ProviderNotConfigured(f"not a local Ollama model: {model!r}")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        # No proxy and no redirects (netguard): a request goes to this URL or nowhere.
        self._opener = netguard.opener()

    def _post(self, path: str, body: dict) -> dict:
        # Resolved on every request: "localhost" must still mean this machine, and the request
        # goes to the very address that was checked.
        target = netguard.assert_loopback(self.base_url)
        req = urllib.request.Request(
            target + path, json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        with self._opener.open(req, timeout=self.timeout) as response:
            return json.load(response)

    def digest(self) -> str | None:
        """The local model's content digest (first 12 characters), for the audit record."""
        try:
            target = netguard.assert_loopback(self.base_url)
            req = urllib.request.Request(target + "/api/tags")
            with self._opener.open(req, timeout=5) as response:
                tags = json.load(response)
        except Exception:  # noqa: BLE001 - the digest is informative only
            return None
        for m in tags.get("models", []):
            if m.get("name") == self.model or m.get("model") == self.model:
                return (m.get("digest") or "")[:12] or None
        return None

    def generate(self, request: GenerationRequest) -> GenerationResult:
        options: dict = {
            "temperature": request.temperature,
            "num_ctx": 8192,
            "num_predict": request.max_output_tokens,
        }
        if request.seed is not None:
            options["seed"] = request.seed
        body = {
            "model": self.model,
            "messages": [m.model_dump() for m in request.messages],
            "format": request.json_schema,
            "stream": False,
            "think": False,
            "options": options,
        }
        start = time.perf_counter()
        try:
            out = self._post("/api/chat", body)
        except Exception as exc:  # noqa: BLE001 - every runtime failure becomes a ProviderError
            raise ProviderError(f"ollama: {type(exc).__name__}") from exc
        return GenerationResult(
            text=out.get("message", {}).get("content", ""),
            provider=self.name,
            model=self.model,
            is_local=True,
            prompt_tokens=out.get("prompt_eval_count"),
            output_tokens=out.get("eval_count"),
            latency_ms=int((time.perf_counter() - start) * 1000),
        )


def get_provider(settings: Settings | None = None) -> ModelProvider:
    """The one provider the server is configured for. Raises if it is off or incomplete."""
    s = settings or get_settings()
    choice = s.ai_provider.strip().lower()
    if choice == "ollama":
        return OllamaProvider(s.ai_ollama_base_url, s.ai_ollama_model, s.ai_timeout_seconds)
    if choice == "cloud":
        raise ProviderNotConfigured(
            "cloud inference does not exist; use NBA_AI_PROVIDER=ollama or off"
        )
    if choice == "off":
        raise ProviderNotConfigured("AI generation is switched off (NBA_AI_PROVIDER=off)")
    raise ProviderNotConfigured(f"unknown AI provider: {s.ai_provider!r}")
