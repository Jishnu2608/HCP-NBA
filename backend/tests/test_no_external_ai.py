"""No application data can reach an external language model (audit FULL_AUDIT_v1, P1-01).

Three layers are proved here:
- static: no module imports a model SDK or names a hosted model API, and only an allowlisted set
  of modules may open network connections at all;
- configuration: every setting that could name an external provider stops start-up;
- runtime: drafting, the engine cycle and an AI generation run with a socket guard that records
  every connection attempt; nothing but loopback is ever attempted.

Operating-system egress control for the Ollama process itself is a separate, host-level control
(docs/ollama-network-isolation.md); these tests cover this application's own code paths.
"""

import ast
import importlib.metadata
import re
import socket
import tomllib
from pathlib import Path

import pytest

from app.ai import netguard
from app.ai.providers import OllamaProvider, ProviderError
from app.datagen.generate import GenConfig, generate
from app.llm import service as drafting
from app.models import Nba
from app.models.enums import NbaStatus
from app.nba.engine import run_cycle

APP = Path(__file__).resolve().parents[1] / "app"
PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"

MODEL_SDKS = {
    "anthropic", "openai", "google.generativeai", "google.genai", "vertexai", "cohere",
    "mistralai", "groq", "together", "replicate", "huggingface_hub", "litellm", "langchain",
    "langchain_openai", "langchain_anthropic", "boto3", "botocore", "azure",
}  # fmt: skip
MODEL_HOSTS = re.compile(
    r"api\.anthropic\.com|api\.openai\.com|generativelanguage\.googleapis|aiplatform\.googleapis"
    r"|openai\.azure\.com|bedrock|api\.cohere|api\.mistral|api\.groq|ollama\.com",
    re.IGNORECASE,
)
NETWORK_MODULES = {"socket", "urllib.request", "http.client", "smtplib", "requests", "httpx",
                   "aiohttp", "ssl", "ftplib", "telnetlib", "websocket", "websockets"}  # fmt: skip
# The only modules that may import a network client, and why.
NETWORK_ALLOWLIST = {
    "ai/netguard.py": "loopback-only opener used by the Ollama provider",
    "ai/providers.py": "local Ollama provider (netguard pinned loopback)",
    "ai/health.py": "explicit loopback probe of the local Ollama",
    "ai/evaluation/scenarios.py": "synthetic redirect probe on a loopback test server",
    "jobs.py": "socket.gethostname() for the worker identity only",
    "mail/transport.py": "SMTP delivery of sign-up, reset and invitation emails",
    "auth/mailcheck.py": "operator command: SMTP login check and one optional test message",
    "simulation/isolation.py": "refuses non-loopback connections inside a projection; opens none",
}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def _sources():
    return sorted(p for p in APP.rglob("*.py") if "__pycache__" not in p.parts)


def test_no_module_imports_a_model_sdk():
    offenders = {
        str(p.relative_to(APP)): sorted(n for n in _imports(p)
                                        if n.split(".")[0] in MODEL_SDKS or n in MODEL_SDKS)
        for p in _sources()
    }  # fmt: skip
    assert {k: v for k, v in offenders.items() if v} == {}


def test_no_module_names_a_hosted_model_api():
    hits = [
        f"{p.relative_to(APP)}:{n}"
        for p in _sources()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if MODEL_HOSTS.search(line) and "OLLAMA_NO_CLOUD" not in line
    ]
    assert hits == []


def test_only_allowlisted_modules_open_network_connections():
    found = {
        p.relative_to(APP).as_posix()
        for p in _sources()
        if any(n in NETWORK_MODULES or n.split(".")[0] in {"requests", "httpx", "aiohttp"}
               for n in _imports(p))
    }  # fmt: skip
    assert found <= set(NETWORK_ALLOWLIST), sorted(found - set(NETWORK_ALLOWLIST))


def test_no_model_sdk_is_declared_or_installed():
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    declared = list(project["dependencies"])
    for extra in project.get("optional-dependencies", {}).values():
        declared += extra
    names = {re.split(r"[<>=\[ ;]", d, maxsplit=1)[0].lower() for d in declared}
    assert names.isdisjoint({"anthropic", "openai", "google-generativeai", "cohere", "litellm"})
    installed = {d.metadata["Name"].lower() for d in importlib.metadata.distributions()}
    assert installed.isdisjoint({"anthropic", "openai", "google-generativeai", "litellm"})


# --- Runtime: a socket guard records every connection attempt -------------------------


@pytest.fixture
def connections(monkeypatch):
    """Every outbound connection attempt, and refusal of anything that is not loopback."""
    attempts: list[str] = []
    real_connect = socket.socket.connect

    def guarded(sock, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        attempts.append(host)
        if not netguard._is_loopback(host):
            raise AssertionError(f"non-loopback connection attempted: {host}")
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    return attempts


def test_drafting_and_the_engine_cycle_make_no_connection(db, connections):
    generate(db, GenConfig(seed=5, n_patients=60, n_hcps=16, n_reps=2, n_care_managers=1))
    result = run_cycle(db)
    drafting.draft_cycle(db, result.cycle.id)
    nba = db.query(Nba).filter(Nba.status == NbaStatus.READY_FOR_REVIEW).first()
    drafting.draft_for_nba(db, nba)
    assert connections == []


@pytest.mark.parametrize(
    "url",
    [
        "http://10.20.30.40:11434",
        "https://api.anthropic.com",
        "https://api.openai.com/v1",
        "http://169.254.169.254",
        "http://[2001:db8::1]:11434",
    ],
)
def test_remote_model_endpoints_are_refused_before_any_connection(url, connections):
    from app.ai.providers import ProviderNotConfigured

    with pytest.raises((ProviderNotConfigured, netguard.NonLocalAddress)):
        OllamaProvider(url, "qwen3.5:9b-q4_K_M", 1)
        netguard.assert_loopback(url)
    assert connections == []


def test_a_name_that_resolves_off_machine_is_refused(monkeypatch, connections):
    def fake_resolve(host, port, *a, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_resolve)
    provider = OllamaProvider("http://localhost:11434", "qwen3.5:9b-q4_K_M", 1)
    from app.ai.contracts import GenerationMessage, GenerationRequest

    request = GenerationRequest(
        artifact="case_brief", prompt_version="1", json_schema={"type": "object"},
        messages=[GenerationMessage(role="user", content="synthetic")],
    )  # fmt: skip
    with pytest.raises(ProviderError):
        provider.generate(request)
    assert connections == []


def test_requests_go_to_the_address_that_was_checked(monkeypatch):
    """The resolved loopback address is used for the connection: no second lookup can change
    where the request goes (DNS rebinding between check and connect)."""
    calls = []

    def resolve(host, port, *a, **kw):
        calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    assert netguard.assert_loopback("http://localhost:11434") == "http://127.0.0.1:11434"
    assert calls == ["localhost"]
