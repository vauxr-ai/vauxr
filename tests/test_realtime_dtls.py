"""Exercise ordinary DTLS handshakes through the real offer handler."""

import asyncio

import pytest

pytest.importorskip("pipecat")

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.rtcdtlstransport import RTCCertificate
from OpenSSL import SSL
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

from vauxr.auth.service import get_store
from vauxr.realtime.app import broaden_aiortc_dtls_ciphers
from vauxr.realtime.session import RealtimeManager, RealtimeSession


@pytest.mark.parametrize("kind", ["physical", "browser"])
async def test_dtls_cap_follows_enrollment_kind(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    # Pipecat's ESP32 SDP mode is independent of the authenticated peer kind.
    monkeypatch.setenv("REALTIME_ESP32", "0" if kind == "physical" else "1")
    monkeypatch.setenv("REALTIME_HOST", "127.0.0.1")
    monkeypatch.setattr(RTCCertificate, "_create_ssl_context", RTCCertificate._create_ssl_context)
    monkeypatch.setattr(
        RTCCertificate, "_vauxr_cipher_patched", getattr(RTCCertificate, "_vauxr_cipher_patched", False),
        raising=False,
    )
    broaden_aiortc_dtls_ciphers()
    original = SSL.Context.set_max_proto_version
    caps: list[int] = []

    def record_cap(context: SSL.Context, version: int) -> None:
        original(context, version)
        caps.append(version)

    monkeypatch.setattr(SSL.Context, "set_max_proto_version", record_cap)

    device_id = "dtls-test"
    monkeypatch.setitem(get_store().lifecycle, "bindings", {device_id: {"kind": kind}})
    manager = RealtimeManager()
    handler = manager._request_handler()
    handler.update_ice_servers([])
    client_hellos: list[bytes] = []
    peers: list[SmallWebRTCConnection] = []

    async def start_without_voice_services(
        session: RealtimeSession, connection: SmallWebRTCConnection,
    ) -> None:
        session._connection = connection
        peers.append(connection)
        ice = connection.pc.getTransceivers()[0].receiver.transport.transport
        send = ice._send

        async def observe_send(data: bytes) -> None:
            # Plaintext DTLS handshake record containing a ClientHello.
            if len(data) >= 25 and data[0] == 22 and data[13] == 1:
                client_hellos.append(data)
            await send(data)

        monkeypatch.setattr(ice, "_send", observe_send)

    monkeypatch.setattr(RealtimeSession, "start", start_without_voice_services)
    remote = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    # No candidate from the munge is usable unless the local peer actually
    # gathered on its advertised host. Preserve the full local answer here:
    # this test is for DTLS, not Pipecat's SDP host filtering.
    try:
        remote.addTransceiver("audio")
        async with asyncio.timeout(8):
            await remote.setLocalDescription(await remote.createOffer())
            manager.begin_preroll(device_id)
            answer = await manager.handle_offer(device_id, {
                "sdp": remote.localDescription.sdp,
                "type": "offer",
                "kind": "browser" if kind == "physical" else "physical",
            })
            assert answer is not None
            pc = peers[0].pc
            await remote.setRemoteDescription(RTCSessionDescription(pc.localDescription.sdp, "answer"))
            while pc.connectionState != "connected":
                assert pc.connectionState not in {"failed", "closed"}
                await asyncio.sleep(0.01)

        if kind == "physical":
            assert caps == [0xFEFD]
            assert client_hellos
            for hello in client_hellos:
                assert len(hello) < 512
                # Handshake offset is zero and fragment length equals message length.
                assert hello[19:22] == b"\0\0\0"
                assert hello[22:25] == hello[14:17]
            dtls = pc.getTransceivers()[0].receiver.transport
            assert dtls._ssl.get_protocol_version_name() == "DTLSv1.2"
        else:
            assert caps == []
    finally:
        async with asyncio.timeout(5):
            await remote.close()
            await manager.stop(device_id)
            await handler.close()
