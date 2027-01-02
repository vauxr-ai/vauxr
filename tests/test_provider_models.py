"""Tests for decoupled providers with typed LLM/STT/TTS/Live models."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from vauxr.config import get_config
from vauxr.plugins.speech.openai.auth import speech_auth_headers
from vauxr.settings.http import discover_profile
from vauxr.settings.providers import ProviderStore, infer_model_kind, resolve_profile
from vauxr.speech.models import Backend
from vauxr.speech.store import SpeechStore


def test_infer_model_kind_from_metadata_and_id() -> None:
    assert infer_model_kind("gpt-4o-mini") == "llm"
    assert infer_model_kind("parakeet-tdt-0.6b-v3-gpu") == "stt"
    assert infer_model_kind("whisper-large-v3") == "stt"
    assert infer_model_kind("kokoro-82m") == "tts"
    assert infer_model_kind("gpt-4o-mini-tts") == "tts"
    assert infer_model_kind("gpt-4o-realtime-preview") == "live"
    assert infer_model_kind("custom-audio", {"kind": "stt"}) == "stt"
    assert infer_model_kind("custom-audio", {"kind": "realtime"}) == "live"
    assert infer_model_kind("custom-audio", {"capabilities": ["tts"]}) == "tts"


def test_decoupled_provider_without_dummy_model_and_multi_llm_resolution(tmp_path: Path) -> None:
    store = ProviderStore(tmp_path)
    view = store.save(
        "hush-speech",
        {
            "name": "Speech Engine",
            "provider": "openai-compatible",
            "endpoint": "https://api.vauxr.ai/v1",
            "auth": "inline",
            "credential": "hush-secret-key",
            "models": [
                {"id": "parakeet-tdt-0.6b-v3-gpu", "kind": "stt", "voices": []},
                {"id": "kokoro-82m", "kind": "tts", "voices": ["af_heart", "af_bella"]},
                {"id": "voxtral-realtime", "kind": "live", "voices": ["marin"]},
            ],
        },
    )
    saved = view["profiles"][0]
    assert "model" not in saved
    assert len(saved["models"]) == 3
    assert saved["locality"] == "cloud"
    persisted = json.loads((tmp_path / "provider-settings.json").read_text(encoding="utf-8"))
    assert "model" not in persisted["profiles"][0]

    store.save(
        "multi-llm",
        {
            "name": "Multi LLM",
            "provider": "openai",
            "endpoint": "https://api.openai.com",
            "auth": "inline",
            "credential": "oa-secret",
            "models": [
                {"id": "gpt-4o-mini", "kind": "llm", "voices": []},
                {"id": "gpt-4o", "kind": "llm", "voices": []},
            ],
        },
    )
    assert resolve_profile("multi-llm", tmp_path)["model"] == "gpt-4o-mini"
    assert resolve_profile("multi-llm:gpt-4o", tmp_path)["model"] == "gpt-4o"
    assert resolve_profile("multi-llm:gpt-4o", tmp_path)["api_key"] == "oa-secret"


def test_legacy_provider_settings_migrates_cleanly_on_read(tmp_path: Path) -> None:
    legacy = {
        "version": 1,
        "profiles": [
            {
                "id": "legacy-oa",
                "name": "Legacy OpenAI",
                "provider": "openai",
                "endpoint": "https://api.openai.com",
                "model": "gpt-4o-mini",
                "auth": "environment",
            },
        ],
        "speech_auth": {},
    }
    (tmp_path / "provider-settings.json").write_text(json.dumps(legacy), encoding="utf-8")
    store = ProviderStore(tmp_path)
    profiles = store.view()["profiles"]
    assert "model" not in profiles[0]
    assert profiles[0]["models"] == [{"id": "gpt-4o-mini", "kind": "llm", "voices": []}]
    assert resolve_profile("legacy-oa", tmp_path)["model"] == "gpt-4o-mini"


def test_provider_speech_models_project_into_speech_store_and_reuse_auth(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from vauxr.config import reset_config

    reset_config()
    assert Path(get_config().data_dir) == tmp_path
    ProviderStore(tmp_path).save(
        "speech-hub",
        {
            "name": "Speech Hub",
            "provider": "openai-compatible",
            "endpoint": "http://192.168.1.50:8080/v1",
            "auth": "inline",
            "credential": "hub-token-123",
            "models": [
                {"id": "parakeet-v3", "kind": "stt", "voices": []},
                {"id": "kokoro-82m", "kind": "tts", "voices": ["af_heart"]},
                {"id": "live-s2s", "kind": "live", "voices": ["cedar"]},
            ],
        },
    )
    base_backends = (
        Backend("whisper", "stt", "wyoming", "small", "whisper", 10300),
        Backend("piper", "tts", "wyoming", "amy", "piper", 10200, ("amy",)),
    )
    speech_store = SpeechStore(tmp_path, base_backends)
    view = speech_store.view()
    by_id = {b["id"]: b for b in view["backends"]}
    assert "speech-hub:parakeet-v3" in by_id
    assert by_id["speech-hub:parakeet-v3"]["kind"] == "stt"
    assert by_id["speech-hub:parakeet-v3"]["locality"] == "local"
    assert by_id["speech-hub:parakeet-v3"]["provider_name"] == "Speech Hub"
    assert by_id["speech-hub:kokoro-82m"]["kind"] == "tts"
    assert list(by_id["speech-hub:kokoro-82m"]["voices"]) == ["af_heart"]
    assert by_id["speech-hub:live-s2s"]["kind"] == "realtime"
    assert list(by_id["speech-hub:live-s2s"]["voices"]) == ["cedar"]

    tts_backend = speech_store.backends["speech-hub:kokoro-82m"]
    assert speech_auth_headers(tts_backend) == {"Authorization": "Bearer hub-token-123"}


async def test_discover_profile_returns_typed_models_with_voices(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from vauxr.config import reset_config

    reset_config()
    async def models_handler(request):
        return web.json_response(
            {
                "data": [
                    {"id": "parakeet-tdt-0.6b-v3-gpu", "capabilities": ["stt"]},
                    {"id": "kokoro-82m", "kind": "tts", "voices": ["af_heart", "af_bella"]},
                    {"id": "gpt-4o-mini"},
                ]
            }
        )

    app = web.Application()
    app.router.add_get("/v1/models", models_handler)
    async with TestServer(app) as upstream:
        base = str(upstream.make_url("")).rstrip("/")
        ProviderStore(tmp_path).save(
            "mixed",
            {
                "name": "Mixed Endpoint",
                "provider": "openai-compatible",
                "endpoint": base,
                "auth": "none",
                "models": [],
            },
        )
        result = await discover_profile("mixed")
        assert result["discovered"] == [
            {"id": "gpt-4o-mini", "kind": "llm", "voices": []},
            {"id": "parakeet-tdt-0.6b-v3-gpu", "kind": "stt", "voices": []},
            {"id": "kokoro-82m", "kind": "tts", "voices": ["af_heart", "af_bella"]},
        ]
