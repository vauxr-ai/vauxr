import { useCallback, useEffect, useRef, useState } from "react";

import { observePlayback } from "./realtimeDiagnostics";

type Control = { type: string; code?: string; message?: string; role?: string; text?: string; turn_id?: string; final?: boolean;
  request_id?: unknown; path?: unknown; expect_user?: unknown; follow_up?: unknown; command?: string; params?: { volume?: number } };
type Wake = { id: string; path: "cold" | "warm"; ready: boolean; ended?: boolean; deviceId: string; token: string };
type TranscriptTurn = { id: string; role: string; text: string; final: boolean };
const captureMic = () => navigator.mediaDevices.getUserMedia({
  audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
});

export function useRealtime(send: (message: Record<string, unknown>) => void) {
  const [state, setState] = useState<"stopped" | "connecting" | "listening" | "playback" | "mic-permission" | "standby">("stopped");
  const [receiveOnly, setReceiveOnly] = useState(false);
  const [error, setError] = useState("");
  const [transcript, setTranscript] = useState("");
  const turns = useRef<TranscriptTurn[]>([]);
  const peer = useRef<RTCPeerConnection>();
  const mic = useRef<MediaStream>();
  const output = useRef<HTMLAudioElement>();
  const diagnostics = useRef<ReturnType<typeof observePlayback>>();
  const generation = useRef(0);
  const timer = useRef<number>();
  const readyTimer = useRef<number>();
  const request = useRef<AbortController>();
  const capturePending = useRef(false);
  const wake = useRef<Wake>();
  const playbackReady = useRef(false);
  const negotiated = useRef(false);
  const readyPeer = useRef(false);
  const outputSettings = useRef({ value: 1, muted: false });
  const armed = useRef<{ resolve: () => void; reject: (e: Error) => void }>();
  const sendRef = useRef(send); sendRef.current = send;
  const stop = useCallback(() => {
    const wasActive = !!peer.current;
    generation.current++;
    if (wake.current && !wake.current.ready) {
      sendRef.current({ type: "realtime.followup.rejected", request_id: wake.current.id, reason: "cancelled" });
    }
    wake.current = undefined;
    playbackReady.current = negotiated.current = readyPeer.current = false;
    armed.current?.reject(new Error("Realtime stopped")); armed.current = undefined;
    window.clearInterval(timer.current); window.clearTimeout(readyTimer.current);
    request.current?.abort();
    diagnostics.current?.stop(); diagnostics.current = undefined;
    peer.current?.close(); peer.current = undefined;
    mic.current?.getTracks().forEach(t => t.stop()); mic.current = undefined;
    if (output.current) { output.current.pause(); output.current.srcObject = null; }
    output.current = undefined;
    if (wasActive) sendRef.current({ type: "realtime.stop" });
    setReceiveOnly(false); setState("stopped");
  }, []);
  useEffect(() => stop, [stop]);
  const fail = useCallback((message: string, reason: string) => {
    if (wake.current && !wake.current.ready) {
      sendRef.current({ type: "realtime.followup.rejected", request_id: wake.current.id, reason });
      wake.current = undefined;
    }
    setError(message); stop();
  }, [stop]);
  const maybeReady = useCallback(() => {
    if (mic.current && negotiated.current && readyPeer.current) {
      window.clearTimeout(readyTimer.current);
      setState("listening");
    }
    const pending = wake.current;
    if (!pending || pending.ready || !negotiated.current || !playbackReady.current || !readyPeer.current) return;
    pending.ready = true;
    window.clearTimeout(readyTimer.current);
    if (!mic.current) setState("standby");
    sendRef.current({ type: "realtime.followup.ready", request_id: pending.id });
  }, []);
  const start = useCallback(async (deviceId: string, token: string, cold?: Wake, captured?: MediaStream) => {
    stop();
    if (!captured) { turns.current = []; setTranscript(""); }
    if (captured) mic.current = captured;
    setError(""); setState("connecting");
    wake.current = cold;
    setReceiveOnly(!!cold);
    const attempt = generation.current;
    const startupId = cold ? crypto.getRandomValues(new Uint32Array(1))[0] || 1 : undefined;
    try {
      const pc = new RTCPeerConnection(); peer.current = pc;
      const audio = new Audio(); audio.autoplay = true; output.current = audio;
      audio.volume = outputSettings.current.value;
      audio.muted = outputSettings.current.muted;
      const observation = observePlayback(pc, audio); diagnostics.current = observation;
      const controller = new AbortController(); request.current = controller;
      readyTimer.current = window.setTimeout(() => {
        fail("Realtime did not become ready. Check Vauxr's provider, audio playback and Agent connection.", "startup_failed");
      }, cold ? 14000 : 45000);
      // An unsolicited reply must not request permission or open the microphone.
      if (cold) {
        pc.addTransceiver("audio", { direction: "recvonly" });
      } else {
        const stream = captured ?? await captureMic();
        if (attempt !== generation.current) { stream.getTracks().forEach(t => t.stop()); return; }
        mic.current = stream;
        stream.getTracks().forEach(t => pc.addTrack(t, stream));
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
        }).catch(() => {
          if (attempt !== generation.current) return;
          observation.record("play.rejected");
          fail("Audio playback was blocked. Start Realtime from the Talk panel to enable sound.", "media_resume_failed");
        });
      };
      pc.onconnectionstatechange = () => {
        if (["failed", "disconnected"].includes(pc.connectionState) && attempt === generation.current) {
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
        window.clearInterval(timer.current);
        ping();
        timer.current = window.setInterval(ping, 1000);
      };
      const wait = new Promise<void>((resolve, reject) => { armed.current = { resolve, reject }; });
      sendRef.current({ type: "realtime.start", mode: "live",
        ...(cold ? { startup_id: startupId, followup_request_id: cold.id } : {}) });
      await wait;
      if (attempt !== generation.current) return;
      await pc.setLocalDescription(await pc.createOffer());
      if (attempt !== generation.current) return;
      if (pc.iceGatheringState !== "complete") await new Promise<void>((resolve, reject) => {
        const timeout = window.setTimeout(() => { cleanup(); reject(new Error("ICE gathering timed out")); }, 10000);
        const changed = () => { if (pc.iceGatheringState === "complete") { cleanup(); resolve(); } };
        const abort = () => { cleanup(); reject(new Error("Realtime stopped")); };
        function cleanup() { window.clearTimeout(timeout); pc.removeEventListener("icegatheringstatechange", changed); controller.signal.removeEventListener("abort", abort); }
        pc.addEventListener("icegatheringstatechange", changed); controller.signal.addEventListener("abort", abort);
      });
      // The offer is authenticated by the scoped device bearer, never the owner
      // browser session. Omitting cookies keeps the owner CSRF boundary intact.
      const response = await fetch("/api/offer", { method: "POST", signal: controller.signal,
        credentials: "omit", cache: "no-store", redirect: "error", referrerPolicy: "no-referrer",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ sdp: pc.localDescription?.sdp, type: "offer", device_id: deviceId, ...(cold ? { startup_id: startupId } : {}) }) });
      if (!response.ok) throw new Error(`Vauxr realtime offer failed (${response.status}). Check Realtime setup and the selected Agent.`);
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
  }, [fail, maybeReady, stop]);
  const listenAfterReply = useCallback(async (finished: Wake) => {
    const attempt = generation.current;
    let expired = false;
    const ownsCapture = () => !expired && attempt === generation.current && wake.current === finished;
    capturePending.current = true;
    setState("mic-permission");
    const timeout = window.setTimeout(() => {
      if (ownsCapture()) setState("standby");
      // Browsers may leave the permission promise unresolved; discard a late grant.
      expired = true;
    }, 15000);
    try {
      const stream = await captureMic();
      if (!ownsCapture() || !stream.getAudioTracks().some(track => track.readyState === "live")) {
        stream.getTracks().forEach(track => track.stop());
        if (ownsCapture()) setState("standby");
        return;
      }
      // A recvonly peer cannot send microphone RTP. The normal authenticated
      // Live start creates a sending peer; don't request the microphone twice.
      await start(finished.deviceId, finished.token, undefined, stream);
    } catch {
      if (ownsCapture()) setState("standby");
    } finally {
      window.clearTimeout(timeout);
      capturePending.current = false;
    }
  }, [start]);
  const control = useCallback((message: Control) => {
    if (message.type === "realtime.followup.cancel" && wake.current?.id === message.request_id && wake.current) {
      // Do not stop an unrelated or newer peer on a delayed cancel.
      wake.current = undefined; stop();
    }
    if (message.type === "realtime.armed" || (message.type === "ready" && wake.current?.path === "cold" && !wake.current.ready)) { armed.current?.resolve(); armed.current = undefined; }
    if (message.type === "realtime.ready" && peer.current) {
      readyPeer.current = true;
      maybeReady();
    }
    const pending = wake.current;
    if (pending?.ready && pending.path === "warm" && mic.current && peer.current &&
        message.type === "audio.end" && pending.id === message.request_id) {
      // Retire only this wake; the live microphone remains active.
      wake.current = undefined;
    }
    if (pending?.ready && !pending.ended && peer.current && !mic.current &&
        pending.id === message.request_id) {
      if (message.type === "audio.start") setState("playback");
      if (message.type === "audio.end") {
        pending.ended = true;
        if (message.follow_up === true && !capturePending.current) {
          void listenAfterReply(pending);
        } else setState("standby");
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
  }, [fail, listenAfterReply, maybeReady, stop]);
  const followup = useCallback((message: Control, deviceId: string, token: string, allowed: boolean) => {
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
      wake.current = { id, path: "warm", ready: false, deviceId, token };
      maybeReady();
    } else {
      if (peer.current) { reject("state_mismatch"); return; }
      void start(deviceId, token, { id, path: "cold", ready: false, deviceId, token });
    }
  }, [maybeReady, start]);
  const volume = useCallback((value: number, muted: boolean) => {
    outputSettings.current = { value, muted };
    if (output.current) { output.current.volume = value; output.current.muted = muted; }
  }, []);
  return { state, receiveOnly, error, transcript, start, stop, control, followup, volume };
}
