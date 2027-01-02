import json
from pathlib import Path

import pytest

from vauxr.config import get_config
from vauxr.speech.catalog import load_backends
from vauxr.speech.store import SpeechStore


def test_modes_preserve_independent_selections_and_restart(tmp_path: Path) -> None:
    store = SpeechStore(tmp_path, load_backends(get_config()))
    assert store.voice_settings()["mode"] == "pipeline"
    pipeline = store.resolve()
    store.update({"mode": "realtime", "realtime_voice": "cedar"}, "browser")
    store.update({"mode": "standard"}, "browser")
    assert store.resolve("browser") == pipeline
    store = SpeechStore(tmp_path, load_backends(get_config()))
    assert store.voice_settings("browser") == {"mode": "pipeline", "realtime_backend": "openai-live", "realtime_model": "gpt-live-1", "realtime_voice": "cedar", "realtime_share_human_identity": True}
    store.update({"mode": "live"}, "browser")
    assert store.voice_settings("browser")["realtime_voice"] == "cedar"
    assert store.voice_settings("other")["mode"] == "pipeline"
    for patch in ({"mode": "invalid"}, {"realtime_voice": "invalid"}, {"realtime_model": "other-model"}):
        with pytest.raises(ValueError):
            store.update(patch)

@pytest.mark.parametrize("name, canonical, legacy", [
    ("standard", "pipeline", "standard"), ("pipeline", "pipeline", "standard"),
    ("realtime", "live", "realtime"), ("live", "live", "realtime"),
])
def test_speech_file_mode_compatibility(tmp_path: Path, name: str, canonical: str, legacy: str) -> None:
    backends = load_backends(get_config())
    store = SpeechStore(tmp_path, backends)
    data = json.loads(store.path.read_text())
    data["devices"]["browser"] = {"mode": name}
    store.path.write_text(json.dumps(data))
    store = SpeechStore(tmp_path, backends)
    assert store.voice_settings("browser")["mode"] == canonical
    store.update({"mode": canonical}, "browser")
    assert json.loads(store.path.read_text())["devices"]["browser"]["mode"] == legacy
    assert store.view("browser")["voice"]["mode"] == canonical
