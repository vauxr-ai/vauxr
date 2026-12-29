"""Track Live speech and RTP drain without treating silence packets as activity."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable
import numpy as np

from aiohttp import web

from vauxr.devices import registry
from vauxr.devices.settings import get_taper

log = logging.getLogger('vauxr.device_activity')


def audible(pcm: bytes) -> bool:
    samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32)
    return bool(samples.size and np.mean(samples * samples) > 100 ** 2)


class DeviceActivity:
    QUIET_GAP = 1.0
    WORK_LIMIT = 300.0
    START_LIMIT = 15.0

    def __init__(
        self, session: Any, *, clock: Callable[[], float] = time.monotonic,
        browser_socket: web.WebSocketResponse | None = None, await_followup: bool = False,
    ) -> None:
        self.session, self.clock = session, clock
        self.browser_socket = browser_socket
        # Media readiness alone must not open the mic on a cold follow-up.
        # Wait for play() to claim the peer and enter seeded processing.
        self.await_followup = await_followup
        self.state = 'startup'
        self.changed = clock()
        self.last_sent = self.last_output = self.last_input = float('-inf')
        self.user_speaking = self.processing = self.closed = self.ready = False
        self.delegations: set[str] = set()
        self.pending_writes = self.epoch = self.revision = 0
        self.task: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self._vad = self._resampler = None
        self.requested_follow_up: bool | None = None
        self.window_seconds = 0
        self.window_deadline: float | None = None

        self.followup_done: asyncio.Future[bool] | None = None
        self.followup_valid: Callable[[], bool] | None = None
        self.followup_audible = False
        self.listen_after_followup = False

    def begin_followup(self, valid: Callable[[], bool], *, follow_up: bool = False) -> asyncio.Future[bool]:
        self.await_followup = False
        self.listen_after_followup = follow_up
        self.followup_valid = valid
        self.followup_done = asyncio.get_running_loop().create_future()
        self.followup_audible = False
        self.requested_follow_up = None
        self.window_deadline = None
        self.user_speaking = False
        self.processing = True
        self._state('processing')
        return self.followup_done

    def end_followup(self) -> None:
        self._finish_followup(False)
        self.followup_done = None
        self.followup_valid = None

    def _finish_followup(self, played: bool) -> None:
        if self.followup_done is not None and not self.followup_done.done():
            self.followup_done.set_result(played)

    def owns(self) -> bool:
        if self.browser_socket is not None:
            entry = registry.get(self.session.device_id)
            if entry is None or entry.ws is not self.browser_socket or self.browser_socket.closed:
                return False
        return (not self.closed and not self.session._closed and
                not self.session._ended_notified and self.session._owns_control())

    def admitted(self) -> bool:
        startup = getattr(self.session, "_startup", None)
        return (not self.await_followup and self.owns()
                and (startup is None or (startup.complete and startup.provider_ready))
                and (not self.session._mic_paused or self.followup_done is not None)
                and (self.followup_valid is None or self.followup_valid()))

    def blocks_input(self) -> bool:
        # A physical server-seeded reply owns only the downlink. Keep Live
        # from hearing playback echo, without touching an active browser mic.
        done = self.followup_done
        return self.browser_socket is None and (
            self.await_followup or self.session._mic_paused
            or (done is not None and not (done.done() and done.result()))
        )

    def request_transition(self, follow_up: bool, seconds: int) -> None:
        if (self.browser_socket is not None or not self.admitted() or self.blocks_input()
                or type(follow_up) is not bool or type(seconds) is not int
                or (follow_up and not 1 <= seconds <= 8) or (not follow_up and seconds != 0)):
            raise ValueError("invalid or muted listening transition")
        self.requested_follow_up = follow_up
        self.window_seconds = seconds
        self.window_deadline = None
        if self.state == 'quiet':
            self._state('listening')
        if self.state == 'listening':
            self.last_sent = float('-inf')

    def start(self):
        self.task = asyncio.create_task(self._run())

    async def _run(self):
        # start_live precedes manager registration; do not exit during that gap.
        owned = False
        while not self.closed and not self.session._closed:
            if self.owns():
                owned = True
                await self.tick()
            elif owned:
                self.close()
                return
            await asyncio.sleep(.1)

    def _state(self, state):
        if self.state != state:
            self.state = state
            self.revision += 1
            self.changed = self.clock()
            self.last_sent = float('-inf')
            if state == 'quiet':
                registry.notify_state_change(self.session.device_id)

    async def input_audio(self, frame):
        # Browser Live already uses provider-owned turn detection. Do not add
        # a second VAD or change its input pipeline for unsolicited output.
        if self.browser_socket is not None or not self.admitted() or self.blocks_input():
            return
        if self._vad is None:
            from pipecat.audio.vad.silero import SileroVADAnalyzer
            from pipecat.audio.vad.vad_analyzer import VADParams
            from pipecat.audio.resamplers.soxr_resampler import SOXRAudioResampler
            self._vad = SileroVADAnalyzer(params=VADParams(confidence=.8, start_secs=.2, stop_secs=.5))
            self._vad.set_sample_rate(16000)
            self._resampler = SOXRAudioResampler()
        from pipecat.audio.vad.vad_analyzer import VADState
        epoch = self.epoch
        pcm = await self._resampler.resample(frame.audio, frame.sample_rate, 16000)
        state = await self._vad.analyze_audio(pcm)
        if epoch != self.epoch or not self.admitted() or self.blocks_input():
            return
        if state == VADState.SPEAKING:
            self.requested_follow_up = None
            self.window_deadline = None
            self.last_input = self.clock()
            if not self.user_speaking:
                self.user_speaking = True
                self.processing = False
                self._state('speech')
        elif state == VADState.QUIET and self.user_speaking:
            self.user_speaking = False
            if self.state != 'output':
                self.processing = True
                self._state('processing')

    async def transcript(self, role, delta):
        if not delta.strip() or not self.admitted():
            return
        if role == 'user':
            if self.blocks_input():
                return
            if self.browser_socket is not None:
                # GPT-Live handles barge-in itself; it need not emit an InterruptionFrame.
                self._finish_followup(False)
            self.requested_follow_up = None
            self.window_deadline = None
            self.last_input = self.clock()
            self.processing = True
            self._state('speech' if self.user_speaking else 'processing')
        else:
            self.last_output = self.clock()
            self.processing = False
            self._state('output')

    async def provider_audio(self, pcm):
        if self.admitted() and audible(pcm):
            self.processing = False
            self.last_output = self.clock()
            self._state('output')

    async def delegation(self, key, active):
        if not self.admitted():
            return
        if active:
            self.delegations.add(key)
            if self.state != 'output':
                self._state('processing')
        else:
            self.delegations.discard(key)
            if not self.delegations:
                self.processing = False

    async def tick(self):
        async with self.lock:
            if not self.admitted():
                return
            now = self.clock()
            if self.state == 'startup':
                if self.ready:
                    self._state('listening')
                elif self.browser_socket is None and now - self.changed >= self.START_LIMIT:
                    await self.stop()
                    return
            if self.state == 'speech' and now - self.last_input > self.QUIET_GAP:
                self.user_speaking = False
                self.processing = True
                self._state('processing')
            if self.state == 'output' and not self.pending_writes and now - self.last_output >= self.QUIET_GAP:
                self._state('speech' if self.user_speaking else
                            'processing' if self.delegations or self.processing else 'listening')
            if self.state == 'processing' and not self.processing and not self.delegations:
                self._state('listening')
            if self.browser_socket is not None:
                await self._tick_browser(now)
                return
            if self.state == 'quiet':
                return
            if self.state != 'listening' and now - self.changed >= self.WORK_LIMIT:
                await self.stop()
                return
            if self.state == 'listening' and not self.pending_writes and not self.delegations and not self.processing:
                if self.requested_follow_up is False:
                    await self.stop()
                    return
                if self.requested_follow_up is True:
                    if self.window_deadline is None:
                        self.window_deadline = now + self.window_seconds
                    elif now >= self.window_deadline:
                        await self.stop()
                        return
            enter_quiet = False
            completing_followup = self.followup_done is not None and self.state == 'listening'
            if completing_followup:
                if (self.followup_done.done() or not self.followup_audible or self.pending_writes
                        or self.processing or self.delegations):
                    return
                enter_quiet = not self.listen_after_followup or self.session._mic_paused
                message = {'type': 'audio.end', 'follow_up': not enter_quiet}
            elif self.state == 'listening':
                if self.last_sent != float('-inf'):
                    # Default silence expiry retains the peer for a warm wake.
                    # Explicit tool requests keep their existing stop semantics.
                    idle = get_taper(self.session.device_id).standby_timeout_ms / 1000
                    if (self.requested_follow_up is not None or self.pending_writes
                            or self.delegations or self.processing or now - self.last_sent < idle):
                        return
                    enter_quiet = True
                message = {'type': 'audio.end', 'follow_up': not enter_quiet}
            elif now - self.last_sent < 1:
                return
            elif self.state == 'output':
                message = {'type': 'audio.start', 'sample_rate': 24000}
            else:
                # Legacy transcript controls put firmware in PROCESSING, which
                # intentionally substitutes silence for microphone PCM. Live
                # must remain full-duplex during provider/backend work. The
                # speech/activity control holds its idle timer without muting TX.
                message = {'type': 'speech.start'}
            revision = self.revision
            first_notice = self.last_sent == float('-inf')
            try:
                sent = await asyncio.wait_for(self.session._send_control(message), 1)
            except (TimeoutError, ConnectionError):
                sent = False
            if not sent:
                await self.stop()
                return
            if revision == self.revision and self.admitted():
                self.last_sent = now
                self.session._touch_activity()
                if enter_quiet:
                    from vauxr.devices.registry import set_state

                    self._state('quiet')
                    set_state(self.session.device_id, 'idle')
                    log.info('physical_live device=%s state=quiet reason=%s',
                             self.session.device_id, 'followup_complete' if completing_followup else 'listen_timeout')
                elif completing_followup:
                    from vauxr.devices.registry import set_state

                    set_state(self.session.device_id, 'listening')
                if completing_followup:
                    self._finish_followup(True)
                if first_notice:
                    log.info('physical_live activity=%s control=%s', self.state, message['type'])

    async def _tick_browser(self, now: float) -> None:
        """Publish browser playback controls for the current native wake."""
        if self.followup_done is None:
            if self.state == 'listening' and not self.pending_writes and not self.delegations:
                entry = registry.get(self.session.device_id)
                if entry is not None and entry.state == 'listening':
                    idle = get_taper(self.session.device_id).standby_timeout_ms / 1000
                    # Preserve the warm peer without a firmware mic control.
                    if now - self.changed >= idle:
                        registry.set_state(self.session.device_id, 'idle')
            return
        if self.followup_done.done() or not self.followup_audible:
            return
        from vauxr.realtime.session import get_manager

        # Browser capture must not be armed by a late end from a different wake.
        wake = get_manager().followup_wakes.get(self.session.device_id)
        if wake is None or wake.ws is not self.browser_socket:
            return
        if self.state == 'output' and self.last_sent == float('-inf'):
            message = {'type': 'audio.start', 'sample_rate': 24000, 'request_id': wake.nonce}
        elif self.state == 'listening' and not self.pending_writes and not self.delegations:
            message = {'type': 'audio.end', 'follow_up': self.listen_after_followup, 'request_id': wake.nonce}
        else:
            return
        revision = self.revision
        try:
            sent = await asyncio.wait_for(self.session._send_control(message), 1)
        except (TimeoutError, ConnectionError):
            sent = False
        if not sent:
            self._finish_followup(False)
        elif revision == self.revision and self.admitted():
            self.last_sent = now
            if message['type'] == 'audio.end':
                self._finish_followup(True)

    def bind_output(self, output):
        write = output.write_audio_frame
        async def tracked(frame):
            epoch = self.epoch
            # Live can keep writing zero PCM after speech; forward it without holding the drain open.
            meaningful = self.admitted() and audible(frame.audio)
            if meaningful:
                self.pending_writes += 1
            try:
                return await write(frame)
            finally:
                if meaningful and epoch == self.epoch:
                    self.pending_writes -= 1
        output.write_audio_frame = tracked

    def bind_track(self, track):
        recv = track.recv
        async def consumed():
            epoch = self.epoch
            frame = await recv()
            if epoch == self.epoch and self.admitted() and audible(frame.to_ndarray().tobytes()):
                if self.followup_done is not None:
                    self.followup_audible = True
                self.last_output = self.clock()
                self.processing = False
                self._state('output')
            return frame
        track.recv = consumed

    async def interrupt(self):
        if not self.admitted():
            return
        self._finish_followup(False)
        self.epoch += 1
        self.pending_writes = 0
        self.processing = self.user_speaking = False
        self.last_output = float('-inf')
        self._state('listening')
        await self.tick()

    async def stop(self):
        if self.closed:
            return
        if self.browser_socket is not None:
            self.close()
            return
        owned = self.owns()
        if owned:
            try:
                await asyncio.wait_for(self.session._send_control({'type':'audio.end', 'follow_up':False}), 1)
            except (TimeoutError, ConnectionError):
                pass
        self.close()
        if owned:
            asyncio.create_task(self.session.close())

    def close(self):
        self._finish_followup(False)
        self.closed = True
        self.epoch += 1
        if self.task and self.task is not asyncio.current_task():
            self.task.cancel()
