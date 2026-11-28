from unittest.mock import Mock
from types import SimpleNamespace

import pytest

from vauxr.realtime.rtp_diagnostics import install, snapshot


class Stats(dict):
    pass


class Receiver:
    track = SimpleNamespace(kind="audio")
    _RTCRtpReceiver__codecs = {
        111: SimpleNamespace(mimeType="audio/opus", clockRate=48000, channels=2),
    }
    transport = SimpleNamespace(_get_stats=lambda: Stats({
        "transport": SimpleNamespace(type="transport", bytesReceived=1234, dtlsState="connected")
    }))

    async def getStats(self):
        return Stats({"in": SimpleNamespace(type="inbound-rtp", ssrc=42, kind="audio",
                                             packetsReceived=7, packetsLost=1, jitter=0.25)})

    def getSynchronizationSources(self):
        return [SimpleNamespace(source=42)]


@pytest.mark.asyncio
async def test_snapshot_reports_only_receiver_metadata():
    connection = SimpleNamespace(pc=SimpleNamespace(getReceivers=lambda: [Receiver()]))
    row = await snapshot(connection)
    assert row == {
        "receivers": 1,
        "sources": [42],
        "codecs": [{"pt": 111, "mime": "audio/opus", "clock": 48000, "channels": 2}],
        "stats": [{"type": "inbound-rtp", "ssrc": 42, "kind": "audio",
                   "packetsReceived": 7, "packetsLost": 1, "jitter": 0.25}],
        "transports": [{"type": "transport", "bytesReceived": 1234, "dtlsState": "connected"}],
    }
    assert "payload" not in repr(row).lower()


def test_probe_forwards_jitter_arguments_and_preserves_return_value():
    frames = [SimpleNamespace(data=b"a"), SimpleNamespace(data=b"bc")]
    result = (False, frames)
    original_add = Mock(return_value=result)
    jitter = SimpleNamespace(add=original_add)
    receiver = SimpleNamespace(track=Mock(kind="audio"), _RTCRtpReceiver__jitter_buffer=jitter)
    connection = SimpleNamespace(pc=SimpleNamespace(getReceivers=lambda: [receiver]))
    probe, = install(connection)
    packet = SimpleNamespace(marker=False, payload_type=111, payload=b"", timestamp=0, sequence_number=1)

    assert jitter.add(packet, 42, arrival_time_ms=100) is result
    original_add.assert_called_once_with(packet, 42, arrival_time_ms=100)
    assert probe.counts["assembled_frames"] == 2
    assert probe.ranges["assembled_bytes"] == (1, 2)
