import { ref, observable } from "./observable.js";
import { createLivePreroll, type MicTelemetry } from "./livePreroll.js";
import { observePlayback } from "./realtimeDiagnostics.js";

export type Control = { type: string; startup_id?: unknown; code?: string; message?: string; status?: string; reason?: string; retry_after?: number; role?: string; text?: string; turn_id?: string; final?: boolean;
  request_id?: unknown; path?: unknown; expect_user?: unknown; follow_up?: unknown; command?: string; params?: { volume?: number }; human?: unknown; active_humans?: unknown; realtime?: { offer_url?: unknown; taper?: { disconnect_timeout_ms?: unknown }; vad?: { stop_secs?: unknown } } };
export type Wake = { id: string; path: "cold" | "warm"; ready: boolean; ended?: boolean; deviceId: string; token: string; offerUrl?: string };
type TranscriptTurn = { id: string; role: string; text: string; final: boolean };
const DEFAULT_STANDBY_MS = 180_000;
const DEFAULT_PIPELINE_VAD_STOP_SECONDS = 2.0;
const PIPELINE_CATCHUP_MARGIN_SECONDS = 0.2;
const captureMic = () => navigator.mediaDevices.getUserMedia({
  audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
});

/** Owns browser WebRTC media; the device socket carries control and peer admission. */
export function createRealtime(send: (message: Record<string, unknown>) => void) {
  const { stateCell, subscribe } = observable();
  const [state, setState] = stateCell<"stopped" | "connecting" | "listening" | "playback" | "mic-permission" | "standby" | "speaking" | "follow-up" | "processing">("stopped");
  const [receiveOnly, setReceiveOnly] = stateCell(false);
  const [captureReady, setCaptureReady] = stateCell(false);
  const [waking, setWaking] = stateCell(false);
  const [wakingMessage, setWakingMessage] = stateCell("");
  const [error, setError] = stateCell("");
  const [transcript, setTranscript] = stateCell("");
  const turns = ref<TranscriptTurn[]>([]);

  let pipeline = false;
  let pipelineStartupId: number | undefined;
  const peer = ref<RTCPeerConnection>();
  const mic = ref<MediaStream>();
  const preroll = ref<ReturnType<typeof createLivePreroll>>();
  let micTelemetry: MicTelemetry | undefined;
  let noiseFloorRms: number | undefined;
  const micListeners = new Set<(sample: MicTelemetry | undefined) => void>();
  const publishMic = (sample: MicTelemetry | undefined) => {
    micTelemetry = sample;
    if (sample) noiseFloorRms = sample.noiseFloorRms;
    micListeners.forEach(listener => listener(sample));
  };
  let stopMonitor: (() => void) | undefined;
  const ambientAllowed = () => state() === "stopped" || state() === "standby";
  const offeredPeer = ref<RTCPeerConnection>();
  const output = ref<HTMLAudioElement>();
  const diagnostics = ref<ReturnType<typeof observePlayback>>();

  // Permission, offer and playback completions must belong to the current peer attempt.
  const generation = ref(0);
  const timer = ref<ReturnType<typeof setTimeout>>();
  let standbyMs = DEFAULT_STANDBY_MS;
  let pipelineQuietSeconds = DEFAULT_PIPELINE_VAD_STOP_SECONDS + PIPELINE_CATCHUP_MARGIN_SECONDS;
  const standbyTimer = ref<ReturnType<typeof setTimeout>>();
  const readyTimer = ref<ReturnType<typeof setTimeout>>();
  const clearReadyTimer = () => {
    if (readyTimer.current !== undefined) {
      clearTimeout(readyTimer.current);
      readyTimer.current = undefined;
    }
  };
  const request = ref<AbortController>();
  const capturePending = ref(false);
  const wake = ref<Wake>();
  const playbackReady = ref(false);
  const negotiated = ref(false);
  const readyPeer = ref(false);
  const awaitingReply = ref(false);
  const outputSettings = ref({ value: 1, muted: false });
  const micMuted = ref(false);
  const armed = ref<{ resolve: () => void; reject: (e: Error) => void }>();
  const sendRef = ref(send); sendRef.current = send;

  const stop = () => {
    const wasActive = !!peer.current;
    generation.current++;
    if (wake.current && !wake.current.ready) {
      sendRef.current({ type: "realtime.followup.rejected", request_id: wake.current.id, reason: "cancelled" });
    }
    wake.current = undefined;
    playbackReady.current = negotiated.current = readyPeer.current = awaitingReply.current = false;
    armed.current?.reject(new Error("Realtime stopped")); armed.current = undefined;
    if (timer.current !== undefined) clearInterval(timer.current);
    clearReadyTimer();
    if (standbyTimer.current !== undefined) clearTimeout(standbyTimer.current);
    request.current?.abort();
    offeredPeer.current = undefined;
    pipelineStartupId = undefined;
    if (preroll.current) {
      preroll.current.dispose(); preroll.current = undefined;
      publishMic(undefined);
    }
    diagnostics.current?.stop(); diagnostics.current = undefined;
    peer.current?.close(); peer.current = undefined;
    mic.current?.getTracks().forEach(t => t.stop()); mic.current = undefined;
    if (output.current) { output.current.pause(); output.current.srcObject = null; }
    output.current = undefined;
    if (wasActive) sendRef.current({ type: "realtime.stop" });
    setWaking(false); setWakingMessage("");
    setCaptureReady(false); setReceiveOnly(false); setState("stopped");
  };
  const safeOfferPath = (url: string) => {
    try { return new URL(url, typeof location !== "undefined" ? location.origin : "http://localhost").pathname; }
    catch { return url; }
  };
  const fail = (message: string, reason: string) => {
    console.error(
      `[vauxr] Realtime WebRTC failed (reason=${reason} mode=${pipeline ? "pipeline" : "live"} state=${state()}): ${message}`,
    );
    if (wake.current && !wake.current.ready) {
      sendRef.current({ type: "realtime.followup.rejected", request_id: wake.current.id, reason });
      wake.current = undefined;
    }
    setError(message); stop();
  };

  const maybeReady = () => {
    const pending = wake.current;
    if (captureReady() && mic.current && negotiated.current && readyPeer.current &&
        peer.current?.connectionState === "connected" && state() === "connecting") {
      clearReadyTimer();
      // Pipeline's realtime.ready is Pipecat's input-ready signal, not
      // Live reply playback readiness. Both send their capture over RTP.
      setError("");
      preroll.current?.release();
      setError("");
      setWaking(false); setWakingMessage("");
      setState("listening");
    }
    // A negotiated offer alone does not prove a follow-up is ready to play.
    if (!pending || pending.ready || !negotiated.current || !playbackReady.current || !readyPeer.current) return;
    pending.ready = true;
    clearReadyTimer();
    setWaking(false); setWakingMessage("");
    if (!mic.current && state() === "connecting") setState("playback");
    sendRef.current({ type: "realtime.followup.ready", request_id: pending.id });
  };
  const startPeer = async (
    deviceId: string, token: string, cold?: Wake, captured?: MediaStream, offerUrl = "/device/webrtc/offer",
    mode: "live" | "pipeline" = "live",
  ) => {
    stopMonitor?.();
    stop();
    pipeline = mode === "pipeline";
    if (!captured) { turns.current = []; setTranscript(""); }
    if (captured) mic.current = captured;
    setError(""); setState("connecting");
    wake.current = cold;
    setReceiveOnly(!!cold);
    const attempt = generation.current;
    try {
      const startupId = cold || pipeline ? crypto.getRandomValues(new Uint32Array(1))[0] || 1 : undefined;
      if (pipeline) pipelineStartupId = startupId;
      const pc = new RTCPeerConnection(); peer.current = pc;
      const audio = new Audio(); audio.autoplay = true; output.current = audio;
      audio.volume = outputSettings.current.value;
      audio.muted = outputSettings.current.muted;
      const observation = observePlayback(pc, audio); diagnostics.current = observation;
      const controller = new AbortController(); request.current = controller;
      readyTimer.current = setTimeout(() => {
        fail("Realtime did not become ready. Check Vauxr's provider, audio playback and Agent connection.", "startup_failed");
      }, cold ? 14000 : 45000);
      // An unsolicited reply must not request permission or open the microphone.
      if (cold) {
        pc.addTransceiver("audio", { direction: "recvonly" });
      } else {
        const capture = createLivePreroll({
          noiseFloorRms,
          quietSeconds: pipeline ? pipelineQuietSeconds : undefined,
          onInput: () => {
            if (attempt !== generation.current || preroll.current !== capture) return;
            setCaptureReady(true);
            maybeReady();
          },
          onTelemetry: sample => {
            if (preroll.current === capture) publishMic(sample);
          },
        });
        preroll.current = capture;
        const permission = captured ? Promise.resolve(captured) : captureMic().then(stream => {
          if (attempt !== generation.current) {
            stream.getTracks().forEach(t => t.stop());
            return;
          }
          mic.current = stream;
          return stream;
        });
        const [stream] = await Promise.all([permission, capture.ready]);
        if (!stream || attempt !== generation.current) return;
        if (micMuted.current) {
          stream.getAudioTracks().forEach(track => { track.enabled = false; });
        }
        capture.attach(stream);
        const sender = capture.sender();
        if (micMuted.current) {
          sender.getAudioTracks().forEach(track => { track.enabled = false; });
          capture.pause();
        }
        pc.addTrack(sender.getAudioTracks()[0], sender);
      }
      pc.ontrack = event => {
        if (attempt !== generation.current) return;
        observation.track(event.track);
        audio.srcObject = new MediaStream([event.track]);
        observation.record("play.request");
        void audio.play().then(() => {
          if (attempt !== generation.current) return;
          observation.record("play.resolved");
          playbackReady.current = true;
          maybeReady();
        }).catch((err) => {
          if (attempt !== generation.current) return;
          observation.record("play.rejected");
          console.warn(
            `[vauxr] Realtime audio playback rejected: ${err instanceof Error ? err.message : String(err)}`,
          );
          fail("Audio playback was blocked. Start Realtime from the Talk panel to enable sound.", "media_resume_failed");
        });
      };
      pc.onconnectionstatechange = () => {
        if (attempt !== generation.current) return;
        if (pc.connectionState === "connected") maybeReady();
        if (["failed", "disconnected"].includes(pc.connectionState)) {
          console.warn(
            `[vauxr] Realtime WebRTC peer connection state=${pc.connectionState} iceState=${pc.iceConnectionState}`,
          );
          fail("Realtime connection lost. Backend actions may continue; check their status before retrying.", "peer_unavailable");
        }
      };
      const data = pc.createDataChannel("chat");
      data.onopen = () => {
        if (attempt !== generation.current) return;
        // Pipecat 1.9 rejects audio writes once the last ping is 3s old.
        // Ping on open, then leave scheduling headroom inside that deadline.
        const ping = () => {
          if (attempt === generation.current && data.readyState === "open") data.send("ping");
        };
        if (timer.current !== undefined) clearInterval(timer.current);
        ping();
        timer.current = setInterval(ping, 1000);
      };
      const wait = new Promise<void>((resolve, reject) => { armed.current = { resolve, reject }; });
      // The public SDK mode is Pipeline; existing servers still expect "standard".
      sendRef.current({ type: "realtime.start", mode: pipeline ? "standard" : "live",
        ...(startupId !== undefined ? { startup_id: startupId } : {}),
        ...(cold ? { followup_request_id: cold.id } : {}) });
      await wait;
      if (attempt !== generation.current) return;
      await pc.setLocalDescription(await pc.createOffer());
      if (attempt !== generation.current) return;
      if (pc.iceGatheringState !== "complete") await new Promise<void>((resolve, reject) => {
        const timeout = setTimeout(() => { cleanup(); reject(new Error("ICE gathering timed out")); }, 10000);
        const changed = () => { if (pc.iceGatheringState === "complete") { cleanup(); resolve(); } };
        const abort = () => { cleanup(); reject(new Error("Realtime stopped")); };
        function cleanup() { clearTimeout(timeout); pc.removeEventListener("icegatheringstatechange", changed); controller.signal.removeEventListener("abort", abort); }
        pc.addEventListener("icegatheringstatechange", changed); controller.signal.addEventListener("abort", abort);
      });
      // The offer is authenticated by the scoped device bearer, never the owner
      // browser session. Omitting cookies keeps the owner CSRF boundary intact.
      if (attempt !== generation.current) return;
      offeredPeer.current = pc;
      const response = await fetch(offerUrl, { method: "POST", signal: controller.signal,
        credentials: "omit", cache: "no-store", redirect: "error", referrerPolicy: "no-referrer",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          sdp: pc.localDescription?.sdp, type: "offer", device_id: deviceId,
          ...(startupId !== undefined ? { startup_id: startupId } : {}),
        }) });
      if (!response.ok) {
        console.error(
          `[vauxr] Realtime WebRTC offer rejected (status=${response.status} path=${safeOfferPath(offerUrl)} mode=${pipeline ? "pipeline" : "live"})`,
        );
        throw new Error(`Vauxr realtime offer failed (${response.status}). Check Realtime setup and the selected Agent.`);
      }
      const answer = await response.json();
      if (attempt !== generation.current) return;
      await pc.setRemoteDescription({ type: answer.type, sdp: answer.sdp });
      if (attempt !== generation.current) return;
      negotiated.current = true;
      maybeReady();
    } catch (e) {
      if (attempt !== generation.current) return;
      fail(e instanceof Error ? e.message : "Realtime failed", "startup_failed");
    }
  };

  const listenAfterReply = async (finished: Wake) => {
    const attempt = generation.current;
    let expired = false;
    const ownsCapture = () => !expired && attempt === generation.current && wake.current === finished;
    capturePending.current = true;
    setState("mic-permission");
    const timeout = setTimeout(() => {
      if (ownsCapture()) enterStandby();
      // Browsers may leave the permission promise unresolved; discard a late grant.
      expired = true;
    }, 15000);
    try {
      const stream = await captureMic();
      if (!ownsCapture() || !stream.getAudioTracks().some(track => track.readyState === "live")) {
        stream.getTracks().forEach(track => track.stop());
        if (ownsCapture()) enterStandby();
        return;
      }
      // A recvonly peer cannot send microphone RTP. The normal authenticated
      // Live start creates a sending peer; don't request the microphone twice.
      await startPeer(finished.deviceId, finished.token, undefined, stream, finished.offerUrl);
    } catch (err) {
      console.warn(
        `[vauxr] Follow-up microphone capture failed; entering standby: ${err instanceof Error ? err.message : String(err)}`,
      );
      if (ownsCapture()) enterStandby();
    } finally {
      clearTimeout(timeout);
      capturePending.current = false;
    }
  };

  // Standby with a sending peer can reuse its tracks; a receive-only peer cannot.
  const resume = () => {
    if (state() !== "standby" || !mic.current) return;
    stopMonitor?.();
    if (standbyTimer.current !== undefined) clearTimeout(standbyTimer.current);
    setError("");
    sendRef.current({ type: "realtime.resume" });
    const enableMic = !micMuted.current;
    mic.current.getAudioTracks().forEach(track => { track.enabled = enableMic; });
    if (enableMic) preroll.current?.resume(noiseFloorRms);
    setState("listening");
  };

  function enterStandby() {
    setState("standby");
    if (standbyTimer.current !== undefined) clearTimeout(standbyTimer.current);
    standbyTimer.current = setTimeout(stop, standbyMs);
  }

  function pauseCapture() {
    if (!mic.current) return;
    // Drop delayed samples, and silence/detach capture without replacing the warm sender.
    preroll.current?.pause();
    publishMic(undefined);
    mic.current.getAudioTracks().forEach(track => { track.enabled = false; });
    sendRef.current({ type: "realtime.pause" });
    enterStandby();
  }

  const control = (message: Control) => {
    if (message.type === "realtime.followup.cancel" && wake.current?.id === message.request_id && wake.current) {
      // Do not stop an unrelated or newer peer on a delayed cancel.
      wake.current = undefined; stop();
    }
    if ((message.type === "realtime.armed" &&
         (!pipeline || (pipelineStartupId !== undefined && message.startup_id === pipelineStartupId))) ||
        (message.type === "ready" && wake.current?.path === "cold" && !wake.current.ready)) {
      armed.current?.resolve(); armed.current = undefined;
    }
    // The server sends readiness only for its current session. Ignore untagged
    // readiness before this peer offers, but allow it to arrive before the SDP answer.
    if (message.type === "voice.status" && peer.current) {
      if (message.status === "waking" || (message.reason === "voice_engine_waking" && message.status !== "ready")) {
        setWaking(true);
        syncMicCapture();
        setWakingMessage(
          typeof message.message === "string" && message.message.trim()
            ? message.message.trim()
            : "Waking voice engine...",
        );
        setError("");
        clearReadyTimer();
        const retrySec =
          typeof message.retry_after === "number" && Number.isFinite(message.retry_after)
            ? Math.min(Math.max(message.retry_after, 1), 30)
            : 5;
        readyTimer.current = setTimeout(() => {
          readyTimer.current = undefined;
          if (waking() || state() === "connecting") {
            fail("Voice engine did not finish waking in time. Please try again.", "startup_failed");
          }
        }, Math.max(45000, (retrySec + 25) * 1000));
      } else if (message.status === "ready" || message.status === "idle") {
        const wasWaking = waking();
        clearReadyTimer();
        setWaking(false);
        setWakingMessage("");
        if (wasWaking) syncMicCapture();
      }
    }
    if (message.type === "realtime.ready" && peer.current && offeredPeer.current === peer.current) {
      const wasWaking = waking();
      readyPeer.current = true;
      setWaking(false);
      setWakingMessage("");
      maybeReady();
      if (wasWaking && state() !== "connecting") syncMicCapture();
    }
    const pending = wake.current;
    let noReply = false;
    if (peer.current && mic.current && (state() === "listening" || state() === "follow-up" || state() === "speaking" ||
        state() === "processing")) {
      if (pipeline && message.type === "speech.start") setState("listening");
      if (pipeline && message.type === "transcript") {
        awaitingReply.current = true;
        setState("processing");
      }
      if (message.type === "audio.start") {
        awaitingReply.current = false;
        setState("speaking");
      }
      if (message.type === "audio.end") {
        if (message.follow_up === true) setState("follow-up");
        else if (message.follow_up === false && !pending) {
          noReply = awaitingReply.current;
          pauseCapture();
        }
        awaitingReply.current = false;
      }
    }
    if (pending?.ready && pending.path === "warm" && mic.current && peer.current &&
        pending.id === message.request_id) {
      if (message.type === "audio.start" && state() === "standby") {
        if (standbyTimer.current !== undefined) clearTimeout(standbyTimer.current);
        setState("playback");
      }
      if (message.type === "audio.end") {
        if (state() === "playback") enterStandby();
        wake.current = undefined;
      }
    }
    if (pending?.ready && !pending.ended && peer.current && !mic.current &&
        pending.id === message.request_id) {
      if (message.type === "audio.start") {
        if (standbyTimer.current !== undefined) clearTimeout(standbyTimer.current);
        setState("playback");
      }
      if (message.type === "audio.end") {
        pending.ended = true;
        if (message.follow_up === true && !capturePending.current) {
          void listenAfterReply(pending);
        } else enterStandby();
      }
    }
    if (message.type === "realtime.transcript" && peer.current &&
        typeof message.text === "string" && typeof message.turn_id === "string" &&
        (message.role === "user" || message.role === "assistant")) {
      const existing = turns.current.find(turn => turn.id === message.turn_id);
      if (existing?.final) return;
      if (existing) {
        existing.text = message.text.slice(-6000);
        existing.final = message.final === true;
      } else {
        turns.current.push({ id: message.turn_id, role: message.role,
          text: message.text.slice(-6000), final: message.final === true });
      }
      // Retain the no-reply cue without letting a transcript change the Live media state.
      if (mic.current && message.role === "user" && message.final === true && (state() === "listening" || state() === "follow-up"))
        awaitingReply.current = true;
      // Bound retained display history as well as the rendered string.
      let length = 0;
      turns.current = turns.current.reverse().filter(turn => {
        const keep = length < 6000;
        length += turn.text.length + 8;
        return keep;
      }).reverse();
      setTranscript(turns.current.map(turn =>
        (turn.role === "user" ? " You: " : " Agent: ") + turn.text).join("").slice(-6000));
    }
    if (message.type === "error" && peer.current) {
      fail(message.message || "Realtime connection failed", "startup_failed");
    }
    return noReply ? "no-reply" : undefined;
  };

  const followup = (message: Control, deviceId: string, token: string, allowed: boolean, offerUrl?: string) => {
    const id = message.request_id;
    if (typeof id !== "string" || !/^[0-9a-f]{32}$/.test(id)) return;
    const reject = (reason: string) =>
      sendRef.current({ type: "realtime.followup.rejected", request_id: id, reason });
    if (message.expect_user !== false || (message.path !== "cold" && message.path !== "warm")) {
      reject("invalid_request"); return;
    }
    if (wake.current?.id === id) return;
    if (!allowed || !deviceId || !token) { reject("policy_disabled"); return; }
    if (message.path === "warm") {
      if (peer.current?.connectionState !== "connected" || !playbackReady.current ||
          !negotiated.current || !readyPeer.current) {
        reject("peer_unavailable"); return;
      }
      wake.current = { id, path: "warm", ready: false, deviceId, token, offerUrl };
      maybeReady();
    } else {
      if (peer.current) { reject("state_mismatch"); return; }
      void startPeer(deviceId, token, { id, path: "cold", ready: false, deviceId, token, offerUrl });
    }
  };
  const volume = (value: number, muted: boolean) => {
    outputSettings.current = { value, muted };
    if (output.current) { output.current.volume = value; output.current.muted = muted; }
  };
  const syncMicCapture = () => {
    const shouldEnable = !micMuted.current && !waking() && state() !== "standby";
    if (mic.current) {
      mic.current.getAudioTracks().forEach(track => { track.enabled = shouldEnable; });
    }
    if (preroll.current) {
      if (!shouldEnable) {
        preroll.current.pause();
        publishMic(undefined);
      } else {
        preroll.current.resume(noiseFloorRms);
      }
    }
  };
  const setMicMuted = (muted: boolean) => {
    micMuted.current = muted;
    syncMicCapture();
  };
  const clearError = () => { setError(""); };
  const clearTranscript = () => { turns.current = []; setTranscript(""); };
  return { get state() { return state(); }, get captureReady() { return captureReady(); }, get receiveOnly() { return receiveOnly(); },
    get waking() { return waking(); }, get wakingMessage() { return wakingMessage(); },
    get error() { return error(); }, get transcript() { return transcript(); }, get transcriptTurns() { return turns.current.slice(); }, subscribe, stop, clearError, clearTranscript, control, followup, volume, setMicMuted, resume,
    start(deviceId: string, token: string, mode: "live" | "pipeline" | "standard" = "live", offerUrl?: string) {
      return startPeer(deviceId, token, undefined, undefined, offerUrl, mode === "standard" ? "pipeline" : mode);
    },
    watchMic(listener: (sample: MicTelemetry | undefined) => void) {
      micListeners.add(listener);
      listener(micTelemetry);
      return () => { micListeners.delete(listener); };
    },
    // Local calibration only. The caller owns permission and the power/mute lifetime.
    async monitorMic(signal: AbortSignal) {
      if (signal.aborted || !ambientAllowed()) return;
      const permissionStatus = await navigator.permissions?.query({ name: "microphone" }).catch(() => undefined);
      if (permissionStatus?.state !== "granted" || signal.aborted || !ambientAllowed()) return;
      stopMonitor?.();
      let stream: MediaStream | undefined;
      let disposed = false;
      const capture = createLivePreroll({
        monitor: true, noiseFloorRms,
        onTelemetry: sample => {
          if (!signal.aborted && ambientAllowed()) publishMic(sample);
        },
      });
      const dispose = () => {
        if (disposed) return;
        disposed = true;
        if (stopMonitor === dispose) stopMonitor = undefined;
        signal.removeEventListener("abort", dispose);
        capture.dispose();
        stream?.getTracks().forEach(track => track.stop());
        if (ambientAllowed()) publishMic(undefined);
      };
      stopMonitor = dispose;
      signal.addEventListener("abort", dispose, { once: true });
      try {
        const permission = captureMic().then(granted => {
          if (disposed || signal.aborted || !ambientAllowed()) {
            granted.getTracks().forEach(track => track.stop());
            return;
          }
          stream = granted;
        });
        await Promise.all([permission, capture.ready]);
        if (signal.aborted || !stream || !ambientAllowed()) {
          dispose();
          return;
        }
        stream.getAudioTracks().forEach(track => track.addEventListener("ended", dispose, { once: true }));
        capture.attach(stream);
        capture.monitor();
      } catch {
        dispose(); // Calibration is optional; do not interrupt the session.
      }
    },
    setStandbyDuration(value: unknown) {
      standbyMs = typeof value === "number" && Number.isInteger(value) && value > 0 && value <= 2_147_483_647
        ? value : DEFAULT_STANDBY_MS;
    },
    setVadStopSeconds(value: unknown) {
      const stopSecs = typeof value === "number" && Number.isFinite(value) && value > 0 && value <= 10
        ? value : DEFAULT_PIPELINE_VAD_STOP_SECONDS;
      pipelineQuietSeconds = stopSecs + PIPELINE_CATCHUP_MARGIN_SECONDS;
    },
  };
}
