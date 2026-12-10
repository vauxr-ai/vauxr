import type { Control } from "./createRealtime.js";
import { ref, observable } from "./observable.js";

export type ConnectionState =
  | "connecting"
  | "disconnected"
  | "connected"
  | "listening"
  | "processing"
  | "speaking";

export interface LogEntry {
  ts: number;
  dir: "tx" | "rx" | "sys";
  text: string;
  deviceId?: string;
}

export interface UseWebSocketOpts {
  reconnect?: boolean | { initialDelayMs?: number; maxDelayMs?: number };
  onTransportLost?: () => void;
  onControl?: (message: Control) => void;
  onPushAudio?: (pcm: ArrayBuffer, sampleRate: number) => void;
  onReady: () => void;
  onTranscript: (text: string) => void;
  onAudioStart: (sampleRate: number) => void;
  onAudioFrame: (pcm: ArrayBuffer) => void;
  onAudioEnd: (followUp: boolean) => void;
  onError: (code: string, message: string) => void;
}

/** Authenticated device framing and control dispatch; callers decide when media belongs to a turn. */
export function createSocket(opts: UseWebSocketOpts) {
  const { stateCell, subscribe } = observable();
  const wsRef = ref<WebSocket | null>(null);
  const seqRef = ref(0);
  const rxAudioFrames = ref(0);
  const deviceIdRef = ref("");
  const tokenRef = ref("");
  const [state, setState] = stateCell<ConnectionState>("disconnected");
  const [connectionError, setConnectionError] = stateCell("");
  const [log, setLog] = stateCell<LogEntry[]>([]);

  const addLog = (dir: LogEntry["dir"], text: string, deviceId?: string) => {
      setLog((prev) => [
        ...prev.slice(-299),
        { ts: Date.now(), dir, text, ...(deviceId ? { deviceId } : {}) },
      ]);
    };

  const clearLog = () => {
    setLog([]);
  };

  let retry: ReturnType<typeof setTimeout> | undefined;
  let attempts = 0;
  let stopped = true;
  let terminal = false;
  let generation = 0;
  let authenticated = false;
  const connect = (url: string, deviceId: string, token: string) => {
      if (wsRef.current || retry) return;
      stopped = false;
      terminal = false;
      const currentGeneration = ++generation;
      const schedule = () => {
        if (stopped || terminal || !opts.reconnect) {
          tokenRef.current = "";
          setState("disconnected");
          return;
        }
        setConnectionError("");
        setState("connecting");
        const config = typeof opts.reconnect === "object" ? opts.reconnect : {};
        const initial = config.initialDelayMs ?? 1000;
        const maximum = config.maxDelayMs ?? 15000;
        const cap = Math.min(maximum, initial * 2 ** Math.min(attempts++, 30));
        // Fence callbacks even if a cancelled timer was already queued.
        retry = setTimeout(() => {
          if (stopped || generation !== currentGeneration) return;
          retry = undefined;
          open();
        }, Math.random() * cap);
      };
      const open = () => {
        if (wsRef.current) return;
        seqRef.current = rxAudioFrames.current = 0;
        setConnectionError("");
        addLog("sys", `Connecting to ${url}`);
        let ws: WebSocket;
        try { ws = new WebSocket(url); } catch {
          setConnectionError("Invalid or unavailable device WebSocket.");
          stopped = true;
          setState("disconnected");
          return;
        }
        ws.binaryType = "arraybuffer";
        wsRef.current = ws;
        setState("connecting");
        if (wsRef.current !== ws) return;

        deviceIdRef.current = deviceId;
        tokenRef.current = token;

        ws.onopen = () => {
          if (wsRef.current !== ws) {
            ws.close();
            return;
          }
          ws.send(
            JSON.stringify({
              type: "hello",
              device_id: deviceId,
              token,
              caps: ["ws", "webrtc", "realtime.followup"],
            }),
          );
          addLog("sys", "WebSocket open; authenticating scoped browser device");
        };

        let audioRate = 22050;
        authenticated = false;
        ws.onmessage = (ev) => {
          if (wsRef.current !== ws) return;
          if (ev.data instanceof ArrayBuffer) {
            if (!authenticated) return;
            // Three header bytes must be followed by at least one whole 16-bit PCM sample.
            if (ev.data.byteLength < 5 || ev.data.byteLength % 2 === 0) return;
            const view = new DataView(ev.data);
            const frameType = view.getUint8(0);
            if (frameType === 0x02 || frameType === 0x03) {
              const payload = ev.data.slice(3);
              rxAudioFrames.current++;
              const label = frameType === 0x03 ? "push" : "tts";
              if (rxAudioFrames.current === 1) {
                addLog(
                  "rx",
                  `First ${label} audio frame, ${payload.byteLength} bytes`,
                );
              }
              // Addressed audio is not a response to the current microphone turn.
              if (frameType === 0x03) opts.onPushAudio?.(payload, audioRate);
              else opts.onAudioFrame(payload);
            }
            return;
          }
          try {
            const msg = JSON.parse(ev.data as string);
            addLog(
              "rx",
              `Server message: ${typeof msg.type === "string" ? msg.type.replace(/[^a-zA-Z._-]/g, "").slice(0, 40) : "unknown"}`,
            );
            // A WebSocket open is not proof of device authentication.
            if (!authenticated && msg.type !== "hello" && msg.type !== "error") return;
            if (msg.type === "hello") authenticated = true;
            opts.onControl?.(msg);
            if (wsRef.current !== ws) return;
            switch (msg.type) {
              case "hello":
                attempts = 0;
                setConnectionError("");
                setState("connected");
                opts.onReady();
                break;
              case "ready":
                if (state() === "connecting") break;
                setState("connected");
                opts.onReady();
                break;
              case "transcript":
                // Standard enters processing when capture ends, not when transcript text arrives.
                opts.onTranscript(msg.text);
                break;
              case "audio.start":
                if (typeof msg.sample_rate === "number") {
                  audioRate = msg.sample_rate;
                  opts.onAudioStart(msg.sample_rate);
                }
                break;
              case "audio.end": {
                const followUp = msg.follow_up === true;
                addLog(
                  "sys",
                  `Playback done, ${rxAudioFrames.current} audio frames received${followUp ? " (follow-up)" : ""}`,
                );
                rxAudioFrames.current = 0;
                setState("connected");
                opts.onAudioEnd(followUp);
                break;
              }
              case "error":
                if (msg.code === "UNAUTHORIZED" || msg.code === "FORBIDDEN") {
                  terminal = true;
                  setConnectionError("Device authorization failed.");
                  ws.close();
                }
                opts.onError(msg.code, msg.message);
                break;
            }
          } catch {
            addLog("rx", "Unparseable server message");
          }
        };

        ws.onclose = (event) => {
          if (wsRef.current !== ws) return;
          wsRef.current = null;
          authenticated = false;
          if (event?.code === 4003) {
            terminal = true;
            setConnectionError("Device authorization revoked.");
          }
          if (!terminal && opts.reconnect) setState("connecting");
          addLog("sys", "WebSocket closed");
          opts.onTransportLost?.();
          schedule();
        };

        ws.onerror = () => {
          if (wsRef.current !== ws) return;
          if (!opts.reconnect) setConnectionError("Browser voice connection failed. Disconnect before retrying.");
          addLog("sys", "WebSocket error");
        };
      };
      open();
    };

  const disconnect = () => {
    stopped = true;
    generation++;
    if (retry !== undefined) clearTimeout(retry);
    retry = undefined;
    attempts = 0;
    const ws = wsRef.current;
    wsRef.current = null;
    authenticated = false;
    ws?.close();
    tokenRef.current = "";
    setState("disconnected");
    setConnectionError("");
  };

  const sendVoiceStart = () => {
    const ws = wsRef.current;
    if (!ws || !authenticated || ws.readyState !== WebSocket.OPEN) return;
    seqRef.current = 0;
    const msg = {
      type: "voice.start",
      device_id: deviceIdRef.current,
      token: tokenRef.current,
    };
    ws.send(JSON.stringify(msg));
    addLog("tx", `voice.start device_id=${deviceIdRef.current}`);
  };

  const sendAudioFrame = (pcm: Int16Array) => {
    const ws = wsRef.current;
    if (!ws || !authenticated || ws.readyState !== WebSocket.OPEN) return;
    const seq = seqRef.current++;
    if (seq === 0) addLog("tx", `First audio frame, ${pcm.length} samples`);
    const buf = new ArrayBuffer(3 + pcm.byteLength);
    const view = new DataView(buf);
    view.setUint8(0, 0x01);
    view.setUint16(1, seq & 0xffff, false); // big-endian
    new Uint8Array(buf, 3).set(
      new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength),
    );
    ws.send(buf);
  };

  const sendJson = (msg: Record<string, unknown>) => {
      const ws = wsRef.current;
      if (!ws || !authenticated || ws.readyState !== WebSocket.OPEN) return;
      ws.send(JSON.stringify(msg));
      addLog("tx", typeof msg.type === "string" ? msg.type : "Control message");
    };

  return {
    get state() { return state(); },
    get connectionError() { return connectionError(); },
    subscribe,
    setState,
    get log() { return log(); },
    addLog,
    clearLog,
    connect,
    disconnect,
    sendVoiceStart,
    sendAudioFrame,
    sendJson,
  };
}
