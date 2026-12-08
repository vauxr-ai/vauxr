"""Each test gets a writable, isolated persistent configuration directory."""

import os

import pytest

from vauxr import config
from vauxr.agents import registry
from vauxr.auth import service as auth
from vauxr.speech import store as speech


def pytest_configure() -> None:
    # Disable before collection so even import-time setup and child processes inherit it.
    os.environ["VAUXR_TELEMETRY_ENABLED"] = "false"


@pytest.fixture(autouse=True)
def isolated_data_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VAUXR_CONFIG_DIR", str(tmp_path / "config"))
    config.reset_config()
    registry._reset_for_tests()
    auth._store = None
    speech._store = None
    yield
    config.reset_config()
    registry._reset_for_tests()
    auth._store = None
    speech._store = None
