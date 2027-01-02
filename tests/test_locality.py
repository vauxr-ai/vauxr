"""Unit tests for automatic Local vs Cloud endpoint classification."""

from __future__ import annotations

from pathlib import Path

import pytest

from vauxr.locality import classify_endpoint_locality
from vauxr.settings.providers import ProviderStore
from vauxr.speech.models import Backend
from vauxr.speech.store import SpeechStore


@pytest.mark.parametrize(
    "endpoint",
    [
        # Loopback
        "localhost",
        "LOCALHOST",
        "localhost:11434",
        "http://localhost:11434/v1",
        "http://sub.localhost:8080",
        "127.0.0.1",
        "http://127.0.0.1:8000/v1",
        "127.255.255.254",
        "::1",
        "http://[::1]:11434/api",
        "0.0.0.0",
        # RFC1918 private IPv4
        "10.0.0.1",
        "http://10.99.0.3:8080/v1",
        "172.16.0.1",
        "172.31.255.254",
        "192.168.1.50",
        "https://192.168.0.10:8443/v1",
        # Link-local IPv4 and IPv6
        "169.254.1.1",
        "fe80::1",
        "http://[fe80::1%eth0]:8080",
        # IPv6 ULA & IPv4-mapped local
        "fd12:3456:789a::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.5",
        # Tailscale CGNAT 100.64.0.0/10
        "100.64.0.1",
        "http://100.101.202.5:11434",
        "100.127.255.254",
        # Local domain suffixes
        "gpu.local",
        "http://ollama.local:11434",
        "whisper.lan",
        "tts.internal",
        "host.docker.internal",
        "my-box.local.",
        # Single-label Docker service hostnames
        "whisper",
        "kokoro",
        "ollama",
        "http://ollama:11434/v1",
        "parakeet",
    ],
)
def test_classify_local_endpoints(endpoint: str) -> None:
    assert classify_endpoint_locality(endpoint) == "local"


@pytest.mark.parametrize(
    "endpoint",
    [
        "api.openai.com",
        "https://api.openai.com/v1",
        "https://api.vauxr.ai/v1",
        "https://openrouter.ai/api/v1",
        "https://api.anthropic.com",
        "https://generativelanguage.googleapis.com",
        "8.8.8.8",
        "https://1.1.1.1/v1",
        "https://[2606:4700:4700::1111]/v1",
        "::ffff:8.8.8.8",
        # Boundaries just outside private / CGNAT ranges
        "100.63.255.255",
        "100.128.0.1",
        "172.15.255.255",
        "172.32.0.1",
        "192.169.0.1",
        "11.0.0.1",
    ],
)
def test_classify_cloud_endpoints(endpoint: str) -> None:
    assert classify_endpoint_locality(endpoint) == "cloud"


@pytest.mark.parametrize("endpoint", [None, "", "   ", "http://"])
def test_classify_empty_or_invalid_returns_none(endpoint: str | None) -> None:
    assert classify_endpoint_locality(endpoint) is None


def test_speech_store_view_exposes_locality_without_host(tmp_path: Path) -> None:
    backends = (
        Backend("whisper", "stt", "wyoming", "small", "whisper", 10300),
        Backend("openai-tts", "tts", "openai", "gpt-4o-mini-tts", "api.openai.com", 443, ("marin",)),
        Backend("lan-tts", "tts", "wyoming", "kokoro", "192.168.1.40", 10200, ("af_heart",)),
    )
    store = SpeechStore(tmp_path, backends)
    view = store.view()
    by_id = {b["id"]: b for b in view["backends"]}
    assert by_id["whisper"]["locality"] == "local"
    assert by_id["openai-tts"]["locality"] == "cloud"
    assert by_id["lan-tts"]["locality"] == "local"
    assert "host" not in by_id["whisper"]
    assert "port" not in by_id["whisper"]


def test_provider_store_view_exposes_locality(tmp_path: Path) -> None:
    store = ProviderStore(tmp_path)
    store.save(
        "local-ollama",
        {
            "name": "Local Ollama",
            "provider": "ollama",
            "endpoint": "http://localhost:11434",
            "model": "llama3.2",
            "auth": "none",
        },
    )
    store.save(
        "cloud-openai",
        {
            "name": "OpenAI",
            "provider": "openai",
            "endpoint": "https://api.openai.com",
            "model": "gpt-4o-mini",
            "auth": "environment",
        },
    )
    view = store.view()
    by_id = {p["id"]: p for p in view["profiles"]}
    assert by_id["local-ollama"]["locality"] == "local"
    assert by_id["cloud-openai"]["locality"] == "cloud"
