"""Consultation ownership across Live's quiet-gap transcript fragments."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat")
from vauxr.realtime.live import BackendWorker, LiveService, OpenAILiveLLMService


@pytest.fixture
async def live(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    # Only bypass the Pipecat pipeline frames. Vauxr's real turn callbacks
    # still assign IDs, seal fragments, schedule record, and arbitrate claims.
    monkeypatch.setattr(OpenAILiveLLMService, "_open_turn", AsyncMock())
    monkeypatch.setattr(OpenAILiveLLMService, "_end_turn", AsyncMock())
    session = SimpleNamespace(
        _agent_server=SimpleNamespace(realtime_request=AsyncMock(return_value={})),
        _send_control=AsyncMock(return_value=True),
        close=AsyncMock(),
        device_id="browser",
        is_physical_live=False,
    )
    service = LiveService(session, "selected", {"realtime_model": "gpt-live-1", "realtime_voice": "cedar"})
    yield service
    await service.transcript_relay.close(drain=True)


async def seal(live, role, text):
    turn = live._user_turn if role == "user" else live._assistant_turn
    turn.open, turn.text = True, text
    await live._end_turn(role)


async def test_consult_owns_whole_latest_utterance_and_preserves_record_order(live, monkeypatch):
    async def no_auto_flush():
        pass

    monkeypatch.setattr(live, "_flush_later", no_auto_flush)
    await live._open_turn("user")
    await seal(live, "user", "Good morning.")
    await live._open_turn("assistant")
    await seal(live, "assistant", "Morning!")
    await live._open_turn("user")
    await seal(live, "user", "Check the lamp")
    await live._open_turn("user")
    claim = asyncio.create_task(live.claim_consultation())
    await asyncio.sleep(0)
    assert not claim.done()
    await live._open_turn("assistant")
    await seal(live, "user", " in the kitchen. ")
    await seal(live, "assistant", "Let me check.")
    assert await claim == "Check the lamp in the kitchen."
    assert await live.claim_consultation() is None
    await live.flush_transcript()

    record_batches = [call.args[4]["fragments"]
                      for call in live.session._agent_server.realtime_request.call_args_list]
    assert [[fragment["text"] for fragment in batch] for batch in record_batches] == [
        ["Good morning.", "Morning!"],
        ["Let me check."],
    ]
    assert live.fragments == []


async def test_automatic_record_waits_for_started_continuation(live, monkeypatch):
    delayed_flush = live._flush_later
    entered = asyncio.Event()

    async def after_delay():
        entered.set()
        await delayed_flush()

    monkeypatch.setattr(live, "_flush_later", after_delay)
    await live._open_turn("user")
    await seal(live, "user", "Check the lamp")
    await live._open_turn("user")
    await entered.wait()
    try:
        await asyncio.sleep(0.55)  # Cross the 500 ms record grace period.
        live.session._agent_server.realtime_request.assert_not_awaited()
        await seal(live, "user", "in the kitchen.")
        assert await live.claim_consultation() == "Check the lamp in the kitchen."
        await live.flush_task
        live.session._agent_server.realtime_request.assert_not_awaited()
    finally:
        live.flush_task.cancel()
        await asyncio.gather(live.flush_task, return_exceptions=True)


@pytest.mark.parametrize(("text", "expected"), [
    ("   ", "I’ve started working on that in the background. I’ll report back."),
    ("The kitchen lamp is on.", "The kitchen lamp is on."),
])
async def test_consult_update_speaks_handoff_only_without_final_text(live, monkeypatch, text, expected):
    monkeypatch.setattr(live, "claim_consultation", AsyncMock(return_value="Check the kitchen lamp."))
    monkeypatch.setattr(live, "request", AsyncMock(return_value={"yielded": True, "text": text}))
    worker = BackendWorker(live)
    monkeypatch.setattr(worker, "send_job_update", AsyncMock())
    monkeypatch.setattr(worker, "send_job_response", AsyncMock())
    await worker.consult(SimpleNamespace(job_id="one"))
    worker.send_job_update.assert_awaited_once_with(
        "one", {"text": expected, "is_final": True, "prefers_spoken": True},
    )
    worker.send_job_response.assert_awaited_once_with("one", {"text": expected})
