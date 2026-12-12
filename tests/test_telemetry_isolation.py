"""Ordinary test server startup must never queue or deliver telemetry."""

import pytest
from aiohttp.test_utils import TestServer

from vauxr.server import make_app
from vauxr.telemetry.http import KEY
from vauxr.telemetry.runtime import Telemetry


async def test_server_startup_does_not_queue_or_send_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    async def reject_network(_runtime: Telemetry, _raw: bytes) -> int:
        pytest.fail("Ordinary test server attempted telemetry delivery")

    monkeypatch.setattr(Telemetry, "_http_send", reject_network)
    async with TestServer(make_app()) as server:
        runtime = server.app[KEY]
        assert runtime.environment_disabled
        assert not runtime.enabled
        assert not (await runtime.view())["queued"]
        assert runtime.worker is None
        assert not await runtime.send_once()
