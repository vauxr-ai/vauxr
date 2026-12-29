"""Per-device realtime settings: taper timers + VAD params + hello extras."""

from __future__ import annotations

import pytest

import vauxr.config as cfg_mod
from vauxr.auth.service import get_store as auth_store
from vauxr.config_files import ConfigError, write_json
from vauxr.devices.settings import (
    get_realtime_settings,
    get_realtime_vad,
    get_realtime_vad_barge_in,
    get_segmentation,
    get_taper,
    realtime_policy_extras,
)


def test_segmentation_defaults_preserved() -> None:
    seg = get_segmentation("dev-A")
    assert seg.idle is True
    assert seg.sentence is False
    assert seg.idle_pause_ms == 1000


def test_taper_defaults() -> None:
    taper = get_taper("dev-A")
    assert taper.standby_timeout_ms == 8000
    assert taper.disconnect_timeout_ms == 180000


def test_vad_defaults() -> None:
    vad = get_realtime_vad("dev-A")
    assert 0.0 < vad.confidence <= 1.0
    assert vad.start_secs > 0
    assert vad.stop_secs == 0.7
    assert vad.min_volume >= 0


def test_realtime_settings_bundle_is_consistent() -> None:
    rt = get_realtime_settings("dev-A")
    assert rt.segmentation == get_segmentation("dev-A")
    assert rt.taper == get_taper("dev-A")
    assert rt.vad == get_realtime_vad("dev-A")
    assert rt.vad_barge_in.stop_secs == 0.7


def test_realtime_policy_extras_shape() -> None:
    extras = realtime_policy_extras("dev-A")
    assert set(extras) == {"taper", "vad"}
    assert set(extras["taper"]) == {"standby_timeout_ms", "disconnect_timeout_ms"}
    assert set(extras["vad"]) == {"confidence", "start_secs", "stop_secs", "min_volume"}
    taper = get_taper("dev-A")
    assert extras["taper"]["standby_timeout_ms"] == taper.standby_timeout_ms
    assert extras["taper"]["disconnect_timeout_ms"] == taper.disconnect_timeout_ms
    assert extras["vad"]["stop_secs"] == 0.7


def test_settings_keyed_by_device_id() -> None:
    # Unified defaults across all devices regardless of device ID or kind.
    assert get_realtime_settings("anything") == get_realtime_settings("else")


def test_all_device_kinds_share_unified_vad_default(monkeypatch: pytest.MonkeyPatch) -> None:
    store = auth_store()
    monkeypatch.setitem(store.lifecycle.setdefault("bindings", {}), "browser-1", {"kind": "browser"})
    monkeypatch.setitem(store.lifecycle["bindings"], "physical-1", {"kind": "physical"})

    for device_id in ("browser-1", "physical-1"):
        assert get_realtime_vad(device_id).stop_secs == 0.7
        assert get_realtime_vad_barge_in(device_id).stop_secs == 0.7
        assert realtime_policy_extras(device_id)["vad"]["stop_secs"] == 0.7


def test_config_json_realtime_vad_and_taper_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    monkeypatch.setenv("VAUXR_CONFIG_DIR", str(tmp_path))
    write_json(tmp_path / "config.json", {
        "realtime": {
            "taper": {"standby_timeout_ms": 5000, "disconnect_timeout_ms": 90000},
            "vad": {
                "confidence": 0.7,
                "start_secs": 0.3,
                "stop_secs": 1.5,
                "min_volume": 0.15,
            },
            "vad_barge_in": {
                "confidence": 0.9,
                "start_secs": 0.5,
                "min_volume": 0.5,
            },
        },
    })
    cfg_mod.reset_config()
    try:
        store = auth_store()
        monkeypatch.setitem(store.lifecycle.setdefault("bindings", {}), "browser-ovr", {"kind": "browser"})
        monkeypatch.setitem(store.lifecycle["bindings"], "phys-ovr", {"kind": "physical"})

        taper = get_taper("phys-ovr")
        assert (taper.standby_timeout_ms, taper.disconnect_timeout_ms) == (5000, 90000)

        phys_vad = get_realtime_vad("phys-ovr")
        assert (phys_vad.confidence, phys_vad.start_secs, phys_vad.stop_secs, phys_vad.min_volume) == (
            0.7, 0.3, 1.5, 0.15,
        )
        assert get_realtime_vad_barge_in("phys-ovr").stop_secs == 1.5

        # Explicit realtime.vad.stop_secs in config.json overrides both physical and browser defaults.
        browser_vad = get_realtime_vad("browser-ovr")
        assert browser_vad.stop_secs == 1.5
        assert get_realtime_vad_barge_in("browser-ovr").stop_secs == 1.5
        assert realtime_policy_extras("browser-ovr")["vad"]["stop_secs"] == 1.5
        assert realtime_policy_extras("phys-ovr")["vad"]["stop_secs"] == 1.5
    finally:
        cfg_mod.reset_config()


def test_config_json_barge_in_explicit_stop_secs(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    monkeypatch.setenv("VAUXR_CONFIG_DIR", str(tmp_path))
    write_json(tmp_path / "config.json", {
        "realtime": {
            "vad_barge_in": {"stop_secs": 1.1},
        },
    })
    cfg_mod.reset_config()
    try:
        store = auth_store()
        monkeypatch.setitem(store.lifecycle.setdefault("bindings", {}), "browser-bi", {"kind": "browser"})
        assert get_realtime_vad("browser-bi").stop_secs == 0.7
        assert get_realtime_vad_barge_in("browser-bi").stop_secs == 1.1
        assert get_realtime_vad_barge_in("phys-bi").stop_secs == 1.1
    finally:
        cfg_mod.reset_config()


@pytest.mark.parametrize("realtime_payload", [
    {"taper": "not-an-object"},
    {"taper": {"standby_timeout_ms": 0}},
    {"taper": {"disconnect_timeout_ms": -100}},
    {"taper": {"standby_timeout_ms": True}},
    {"taper": {"unknown": 1}},
    {"vad": {"confidence": 0.0}},
    {"vad": {"confidence": 1.5}},
    {"vad": {"start_secs": 0}},
    {"vad": {"stop_secs": -0.5}},
    {"vad": {"browser_stop_secs": 0.7}},
    {"vad": {"min_volume": -0.1}},
    {"vad": {"min_volume": 1.1}},
    {"vad": {"stop_secs": "0.7"}},
    {"vad": {"extra": 1}},
    {"vad_barge_in": {"confidence": 0.0}},
    {"vad_barge_in": {"stop_secs": 0}},
    {"vad_barge_in": {"min_volume": 2.0}},
    {"vad_barge_in": {"unknown": 1}},
])
def test_config_json_realtime_tuning_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path, realtime_payload: dict[str, object],
) -> None:
    monkeypatch.setenv("VAUXR_CONFIG_DIR", str(tmp_path))
    write_json(tmp_path / "config.json", {"realtime": realtime_payload})
    cfg_mod.reset_config()
    try:
        with pytest.raises(ConfigError):
            cfg_mod.load_config()
    finally:
        cfg_mod.reset_config()
