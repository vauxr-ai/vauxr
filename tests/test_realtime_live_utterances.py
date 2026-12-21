"""Consultation ownership across Live's quiet-gap transcript fragments."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat")
from vauxr.plugins.speech.openai.live import LiveService, OpenAILiveLLMService
from vauxr.realtime.live import BackendWorker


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


async def test_multiturn_delegation_survives_automatic_flush_delay(live, monkeypatch):
    # Speed up the background flush delay without bypassing _flush_later itself.
    real_sleep = asyncio.sleep
    monkeypatch.setattr("vauxr.plugins.speech.openai.live.asyncio.sleep", lambda _delay: real_sleep(0))

    calls: list[tuple[str, dict]] = []

    async def realtime_request(_agent, _device, _scope, operation, payload, timeout):
        calls.append((operation, payload))
        if operation == "consult":
            return {"text": f"handled: {payload['request']}"}
        return {}

    live.session._agent_server.realtime_request = AsyncMock(side_effect=realtime_request)
    worker = BackendWorker(live)
    monkeypatch.setattr(worker, "send_job_update", AsyncMock())
    monkeypatch.setattr(worker, "send_job_response", AsyncMock())

    # Turn 1: delegation arrives while the user turn is still open.
    await live._open_turn("user")
    turn1_consult = asyncio.create_task(worker.consult(SimpleNamespace(job_id="turn-1")))
    await real_sleep(0)
    await seal(live, "user", "Turn on the porch light.")
    await turn1_consult
    await live._open_turn("assistant")
    await seal(live, "assistant", "The porch light is on.")
    await live.flush_task

    # Turn 2: user finishes speaking and automatic flush runs BEFORE delegation arrives.
    await live._open_turn("user")
    await seal(live, "user", "Now dim the living room.")
    await live.flush_task
    await worker.consult(SimpleNamespace(job_id="turn-2"))

    # Duplicate delegation without a new user utterance must not re-send Turn 2.
    await worker.consult(SimpleNamespace(job_id="turn-2-dup"))
    assert worker.send_job_update.call_args.args == (
        "turn-2-dup",
        {
            "text": "No new complete utterance is available for backend consultation.",
            "is_final": True,
            "prefers_spoken": False,
        },
    )

    await live._open_turn("assistant")
    await seal(live, "assistant", "Dimmed the living room.")
    await live.flush_task

    # Turn 3: assistant speaks a brief acknowledgment and automatic flush runs
    # BEFORE delegation arrives.
    await live._open_turn("user")
    await seal(live, "user", "Check the thermostat.")
    await live._open_turn("assistant")
    await seal(live, "assistant", "Let me check that.")
    await live.flush_task
    await worker.consult(SimpleNamespace(job_id="turn-3"))
    await live._open_turn("assistant")
    await seal(live, "assistant", "It is set to 70 degrees.")
    await live.flush_task

    consults = [payload["request"] for op, payload in calls if op == "consult"]
    recorded = [[f["text"] for f in payload["fragments"]] for op, payload in calls if op == "record"]
    assert consults == [
        "Turn on the porch light.",
        "Now dim the living room.",
        "Check the thermostat.",
    ]
    assert recorded == [
        ["The porch light is on."],
        ["Dimmed the living room."],
        ["Let me check that.", "It is set to 70 degrees."],
    ]
    assert live.fragments == []


async def test_automatic_flush_records_superseded_casual_turns_and_preserves_latest_utterance(live, monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr("vauxr.plugins.speech.openai.live.asyncio.sleep", lambda _delay: real_sleep(0))

    # Casual Turn 1 (never delegated): stays buffered until superseded by Turn 2.
    await live._open_turn("user")
    await seal(live, "user", "Good morning.")
    await live._open_turn("assistant")
    await seal(live, "assistant", "Morning!")
    await live.flush_task
    live.session._agent_server.realtime_request.assert_not_awaited()

    # Turn 2 supersedes Turn 1; automatic flush records Turn 1 but keeps Turn 2 consultable.
    await live._open_turn("user")
    await seal(live, "user", "What is on my calendar?")
    await live.flush_task

    record_batches = [
        call.args[4]["fragments"]
        for call in live.session._agent_server.realtime_request.call_args_list
    ]
    assert [[f["text"] for f in batch] for batch in record_batches] == [["Good morning.", "Morning!"]]
    assert await live.claim_consultation() == "What is on my calendar?"
    assert await live.claim_consultation() is None

    # A final casual utterance with no delegation is still persisted on full flush.
    await live._open_turn("assistant")
    await seal(live, "assistant", "You have a meeting at two.")
    await live._open_turn("user")
    await seal(live, "user", "Thanks!")
    await live.flush_task
    await live.flush_transcript()
    record_batches = [
        call.args[4]["fragments"]
        for call in live.session._agent_server.realtime_request.call_args_list
    ]
    assert [[f["text"] for f in batch] for batch in record_batches] == [
        ["Good morning.", "Morning!"],
        ["You have a meeting at two."],
        ["Thanks!"],
    ]
    assert live.fragments == []
