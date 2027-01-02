"""Provider-agnostic realtime Live pipeline orchestration and worker contract.

Delegates provider-specific Pipecat Live service instantiation to the active
PluginHost RealtimeAdapter while keeping session bootstrapping, gain scaling,
backend consultation, and WebRTC transport lifecycle in core.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from pipecat.bus import BusJobRequestMessage
from pipecat.frames.frames import Frame, LLMRunFrame, OutputAudioRawFrame
from pipecat.pipeline.job_decorator import job
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.base_worker import BaseWorker
from pipecat.workers.runner import WorkerRunner

import vauxr.agents.registry as agent_registry
from vauxr.agents.conversation import bootstrap_conversation, consult_conversation
from vauxr.config import get_config
from vauxr.realtime.gain import apply_gain, db_to_linear
from vauxr.realtime.transport import use_receive_only_audio_clock
from vauxr.speech.store import get_store
from vauxr.speech.waking import VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE

DEFAULT_LIVE_SAMPLE_RATE = 24000

LIVE_INSTRUCTIONS = (
    "Handle casual voice conversation naturally. Consult the backend for personal memory, "
    "context you lack, deeper reasoning and all actions. Never claim an action succeeded without "
    "its backend result. Backend results are context for your spoken reply, not another voice. "
    "If interrupted, listen to the correction. An action may continue after speech stops. "
    "Do not repeat an action already completed."
)


class BackendWorker(BaseWorker):
    def __init__(self, live: Any) -> None:
        super().__init__()
        self.live = live
        self.consult_lock = asyncio.Lock()

    @job(name="run")
    async def consult(self, message: BusJobRequestMessage) -> None:
        if self.consult_lock.locked():
            # Do not queue a duplicate job that could claim a subsequent utterance.
            text, prefers_spoken = "A backend consultation is already in progress.", False
        else:
            async with self.consult_lock:
                text, prefers_spoken = await self._consult_latest()
        await self.send_job_update(
            message.job_id,
            {"text": text, "is_final": True, "prefers_spoken": prefers_spoken},
        )
        await self.send_job_response(message.job_id, {"text": text})

    async def _consult_latest(self) -> tuple[str, bool]:
        request = await self.live.claim_consultation()
        if request is None:
            return "No new complete utterance is available for backend consultation.", False
        result = await consult_conversation(self.live.request, request)
        text = str(result.get("text", ""))
        if result.get("yielded") is True and not text.strip():
            # Pipecat drops empty updates and speaks a no-answer fallback.
            return "I’ve started working on that in the background. I’ll report back.", True
        return text, True


class OutputGain(FrameProcessor):
    """Scale spoken PCM leaving the Live service so it matches Pipeline-mode loudness."""

    def __init__(self, gain_db: float) -> None:
        super().__init__()
        self.gain = db_to_linear(gain_db)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, OutputAudioRawFrame) and direction == FrameDirection.DOWNSTREAM:
            frame.audio = apply_gain(frame.audio, self.gain)
        await self.push_frame(frame, direction)


async def start_live(session: Any, connection: Any) -> None:
    active = agent_registry.get_for_device(session.device_id)
    if active is None or active.type != "openclaw":
        raise ValueError("Realtime requires a selected OpenClaw integration Agent")
    session._connection = connection
    if session.is_physical_live:
        if get_config().realtime.esp32_mode:
            from vauxr.realtime.transport import use_websocket_control

            use_websocket_control(connection)
    from vauxr.speech.catalog import resolve_adapter

    speech = get_store()
    gain_db = speech.realtime_output_gain_db(session.device_id)
    voice_cfg = speech.voice_settings(session.device_id)
    rt_id = voice_cfg.get("realtime_backend") or ""
    rt_backend = speech.backends.get(rt_id) if rt_id else None
    adapter_name = rt_backend.adapter if rt_backend is not None else ""
    resolved = resolve_adapter("realtime", adapter_name)
    if resolved is None and not adapter_name:
        from vauxr.plugins.host import get_default_host

        registry = get_default_host().registry_for("realtime")
        if registry:
            first_id = next(iter(registry))
            resolved = (first_id, registry[first_id])
    if resolved is None:
        raise ValueError("Realtime plugin is disabled or unavailable")
    _plugin_id, adapter = resolved
    session.agent_id = active.id
    live_kwargs: dict[str, Any] = {
        "session": session,
        "host": getattr(adapter, "_host", None),
        "voice_id": voice_cfg["realtime_voice"],
        "model": voice_cfg["realtime_model"],
        "instructions": "",
        "messages": (),
        "output_gain_db": gain_db,
    }
    try:
        sig = inspect.signature(adapter.create_pipecat_live_service)
        has_var_kw = any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
        )
        if "backend" in sig.parameters or has_var_kw:
            live_kwargs["backend"] = rt_backend
        if "share_human_identity" in sig.parameters or has_var_kw:
            live_kwargs["share_human_identity"] = bool(
                getattr(active, "share_human_identity_with_live", True)
            )
    except (TypeError, ValueError):
        pass
    llm = adapter.create_pipecat_live_service(**live_kwargs)
    # Bootstrap may create remote scope even when its reply fails or is invalid.
    # Give session teardown ownership before the first remote request.
    session._live_service = llm
    try:
        bootstrap = await bootstrap_conversation(llm.request)
    except asyncio.CancelledError:
        await session.close()
        raise
    if session._closed or (session._startup is not None and session._startup.closed):
        raise ValueError("Realtime startup cancelled during bootstrap")
    instructions = bootstrap.get("instructions", "")
    messages = bootstrap.get("messages", [])
    if not isinstance(instructions, str) or len(instructions) > 16000 or not isinstance(messages, list):
        raise ValueError("Invalid backend realtime context")
    if session.is_physical_live:
        # Pipecat interprets trailing developer history as a request to speak.
        # Retain backend context as instructions without replaying completed work.
        messages = list(messages)
        trailing = []
        while messages and messages[-1].get("role") == "developer":
            trailing.insert(0, {**messages.pop(), "role": "system"})
        messages = [*trailing, *messages]
    context = LLMContext(
        messages=[
            {"role": "system", "content": LIVE_INSTRUCTIONS + "\n" + instructions},
            *messages,
        ]
    )
    user, assistant = LLMContextAggregatorPair(context)
    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    audio_in_rate = int(getattr(llm, "audio_in_sample_rate", DEFAULT_LIVE_SAMPLE_RATE))
    audio_out_rate = int(getattr(llm, "audio_out_sample_rate", DEFAULT_LIVE_SAMPLE_RATE))
    use_receive_only_audio_clock(
        transport,
        connection,
        sample_rate=audio_in_rate,
        force=getattr(session, "_receive_only_followup", False),
    )
    if llm.device_activity:
        llm.device_activity.bind_output(transport.output())
        llm.device_activity.start()
    rtp_probes = None
    if llm.audio_diagnostics:
        from vauxr.realtime.rtp_diagnostics import install

        if session.is_physical_live:
            rtp_probes = install(connection)
            session._rtp_probes = rtp_probes
        llm.audio_diagnostics.bind_output(transport.output())
    session._context = context
    from vauxr.realtime.output_buffer import OutputJitterBuffer

    output_buffer = OutputJitterBuffer()
    gain = OutputGain(gain_db)
    session._task = PipelineWorker(
        Pipeline([transport.input(), user, llm, gain, output_buffer, transport.output(), assistant]),
        params=PipelineParams(
            audio_in_sample_rate=audio_in_rate,
            audio_out_sample_rate=audio_out_rate,
        ),
    )
    session._runner = WorkerRunner(handle_sigint=False)

    @transport.event_handler("on_client_connected")
    async def connected(_transport: Any, _connection: Any) -> None:
        if llm.audio_diagnostics:
            llm.audio_diagnostics.bind_track(transport.output()._client._audio_output_track)
        if llm.device_activity:
            llm.device_activity.bind_track(transport.output()._client._audio_output_track)
        session._pipeline_ready.set()
        await session._task.queue_frame(LLMRunFrame())

    @transport.event_handler("on_client_disconnected")
    async def disconnected(_transport: Any, _connection: Any) -> None:
        if not session._closed:
            session._schedule_close()

    @llm.event_handler("on_session_started")
    async def ready(_service: Any, _provider_session: Any) -> None:
        llm.provider_ready.set()
        if session._startup is not None:
            session._startup.ready()
        await session._send_control({"type": "realtime.ready"})

    @session._task.event_handler("on_pipeline_error")
    async def failed(_worker: Any, _frame: Any) -> None:
        frame_error = str(getattr(_frame, "error", "") or "")
        if frame_error == VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE:
            await session._send_control(
                {
                    "type": "error",
                    "code": "VOICE_ENGINE_WAKING_TIMEOUT",
                    "message": VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE,
                }
            )
        else:
            await session._send_control(
                {
                    "type": "error",
                    "code": "REALTIME_PROVIDER_ERROR",
                    "message": (
                        "Realtime failed. Check the realtime provider credentials, selected realtime "
                        "model access and Agent connection. Backend actions may continue; check their "
                        "status before retrying."
                    ),
                }
            )
        if not session._closed:
            session._schedule_close()

    async def run() -> None:
        try:
            await session._runner.add_workers(session._task)
            await session._runner.run()
        finally:
            if not session._closed:
                session._schedule_close()

    session._runner_task = asyncio.create_task(run())
    session._backstop_task = asyncio.create_task(session._safety_backstop())
    if llm.audio_diagnostics:
        from vauxr.realtime.rtp_diagnostics import monitor

        llm.audio_diagnostics.start()
        session._rtp_diag_task = asyncio.create_task(
            monitor(connection, session.device_id, rtp_probes or [])
        )
