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

export interface SendTextOptions {
  requestId?: string;
  signal?: AbortSignal;
}

export interface ChatReply {
  requestId: string;
  text: string;
}

export interface ClientActionDeclaration {
  name: string;
  description: string;
  params_schema: Record<string, unknown>;
}

export interface ClientActionResultPayload {
  status: "ok" | "failed";
  data?: Record<string, unknown>;
  detail?: string;
}

export type ClientActionHandler = (
  params: Record<string, unknown>,
) => ClientActionResultPayload | Promise<ClientActionResultPayload>;

export interface ClientActionDefinition extends ClientActionDeclaration {
  handler: ClientActionHandler;
}

function randomRequestId(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export interface SocketOptions {
  reconnect?: boolean | { initialDelayMs?: number; maxDelayMs?: number };
  clientActions?: ClientActionDefinition[];
  onTransportLost?: () => void;
  onRevoked?: (event: { code: number; reason: string }) => void;
  onControl?: (message: Control) => void;
  onPushAudio?: (pcm: ArrayBuffer, sampleRate: number) => void;
  onReady: () => void;
  onTranscript: (text: string) => void;
  onAudioStart: (sampleRate: number) => void;
  onAudioFrame: (pcm: ArrayBuffer) => void;
  onAudioEnd: (followUp: boolean) => void;
  onError: (code: string, message: string) => void;
}

function sanitizeLogText(value: unknown, maxLen = 80): string {
  if (typeof value !== "string") return "";
  return value.replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim().slice(0, maxLen);
}

function safeWsPath(url: string): string {
  try {
    const parsed = new URL(url);
    return `${parsed.protocol}//${parsed.host}${parsed.pathname}`;
  } catch {
    return "invalid-url";
  }
}

export function formatServerMessageLog(msg: Record<string, unknown>): string {
  const type = typeof msg.type === "string"
    ? msg.type.replace(/[^a-zA-Z0-9._-]/g, "").slice(0, 40)
    : "unknown";
  if (type === "human.identified") {
    const human = msg.human;
    if (human && typeof human === "object") {
      const record = human as Record<string, unknown>;
      const name = sanitizeLogText(record.name, 80);
      if (name) {
        const details: string[] = [name];
        if (typeof record.confidence === "number" && Number.isFinite(record.confidence)) {
          details.push(`${Math.round(record.confidence * 100)}%`);
        }
        if (record.sticky === true) details.push("sticky");
        return `Server message: human.identified (${details.join(", ")})`;
      }
    }
    return "Server message: human.identified (unknown)";
  }
  if (type === "voice.status") {
    const status = sanitizeLogText(msg.status, 32);
    const detail = sanitizeLogText(msg.message, 80);
    const summary = [status, detail].filter(Boolean).join(": ");
    return summary ? `Server message: voice.status (${summary})` : "Server message: voice.status";
  }
  if (type === "error") {
    const code = sanitizeLogText(msg.code, 48);
    const detail = sanitizeLogText(msg.message, 120);
    const summary = [code, detail].filter(Boolean).join(": ");
    return summary ? `Server message: error (${summary})` : "Server message: error";
  }
  if (type === "audio.start" && typeof msg.sample_rate === "number" && Number.isFinite(msg.sample_rate)) {
    return `Server message: audio.start (${msg.sample_rate}Hz)`;
  }
  if (type === "audio.end" && typeof msg.follow_up === "boolean") {
    return `Server message: audio.end (follow_up=${msg.follow_up})`;
  }
  if (type === "device.control") {
    const command = sanitizeLogText(msg.command, 40);
    const params = msg.params && typeof msg.params === "object" ? (msg.params as Record<string, unknown>) : undefined;
    const volume = typeof params?.volume === "number" && Number.isFinite(params.volume) ? params.volume : undefined;
    if (command) {
      return volume !== undefined
        ? `Server message: device.control (${command} volume=${volume})`
        : `Server message: device.control (${command})`;
    }
  }
  if (type === "realtime.followup") {
    const path = sanitizeLogText(msg.path, 24);
    if (path) return `Server message: realtime.followup (path=${path})`;
  }
  if (type === "chat.reply") {
    return "Server message: chat.reply";
  }
  if (type === "client.action.request") {
    const actionName = sanitizeLogText(msg.name, 64);
    return actionName
      ? `Server message: client.action.request (${actionName})`
      : "Server message: client.action.request";
  }
  return `Server message: ${type}`;
}

/** Authenticated device framing and control dispatch; callers decide when media belongs to a turn. */
export function createSocket(opts: SocketOptions) {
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
  const pendingText = new Map<
    string,
    { resolve: (reply: ChatReply) => void; reject: (err: Error) => void; cleanup: () => void }
  >();
  const rejectPendingText = (reason: string) => {
    for (const [, entry] of pendingText) {
      entry.cleanup();
      entry.reject(new Error(reason));
    }
    pendingText.clear();
  };
  const connect = (url: string, deviceId: string, token: string) => {
      if (wsRef.current) return;
      if (retry !== undefined) {
        clearTimeout(retry);
        retry = undefined;
      }
      attempts = 0;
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
        try { ws = new WebSocket(url); } catch (err) {
          const detail = sanitizeLogText(err instanceof Error ? err.message : String(err), 120);
          addLog("sys", detail ? `WebSocket open failed: ${detail}` : "WebSocket open failed");
          console.error(`[vauxr] Failed to open device WebSocket (url=${safeWsPath(url)}): ${detail || "invalid URL"}`);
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
          const declaredActions = opts.clientActions?.map(
            ({ name, description, params_schema }) => ({ name, description, params_schema }),
          );
          ws.send(
            JSON.stringify({
              type: "hello",
              device_id: deviceId,
              token,
              caps: ["ws", "webrtc", "realtime.followup"],
              ...(declaredActions && declaredActions.length > 0 ? { actions: declaredActions } : {}),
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
            addLog("rx", formatServerMessageLog(msg && typeof msg === "object" ? msg : {}));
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
                // Pipeline enters processing when capture ends, not when transcript text arrives.
                opts.onTranscript(msg.text);
                break;
              case "audio.start":
                if (typeof msg.sample_rate === "number" && Number.isFinite(msg.sample_rate) && msg.sample_rate > 0) {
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
              case "chat.reply": {
                if (typeof msg.request_id === "string" && typeof msg.text === "string") {
                  const pending = pendingText.get(msg.request_id);
                  if (pending) {
                    pendingText.delete(msg.request_id);
                    pending.cleanup();
                    pending.resolve({ requestId: msg.request_id, text: msg.text });
                  }
                }
                break;
              }
              case "client.action.request": {
                const requestId = typeof msg.request_id === "string" ? msg.request_id : "";
                const actionName = typeof msg.name === "string" ? msg.name : "";
                const params = msg.params && typeof msg.params === "object" && !Array.isArray(msg.params)
                  ? (msg.params as Record<string, unknown>)
                  : {};
                if (!requestId || !actionName) break;
                const action = opts.clientActions?.find((item) => item.name === actionName);
                const sendResult = (result: ClientActionResultPayload) => {
                  if (wsRef.current !== ws || ws.readyState !== WebSocket.OPEN) return;
                  ws.send(
                    JSON.stringify({
                      type: "client.action.result",
                      request_id: requestId,
                      status: result.status === "ok" ? "ok" : "failed",
                      ...(result.data !== undefined ? { data: result.data } : {}),
                      ...(result.detail ? { detail: result.detail } : {}),
                    }),
                  );
                };
                if (!action) {
                  sendResult({ status: "failed", detail: `Action '${actionName}' is not registered` });
                  break;
                }
                void Promise.resolve()
                  .then(() => action.handler(params))
                  .then(
                    (res) => sendResult(res && typeof res === "object" ? res : { status: "ok" }),
                    (err) =>
                      sendResult({
                        status: "failed",
                        detail: sanitizeLogText(err instanceof Error ? err.message : String(err), 160) || "Action failed",
                      }),
                  );
                break;
              }
              case "error": {
                const errCode = sanitizeLogText(msg.code, 48) || "UNKNOWN";
                const errMsg = sanitizeLogText(msg.message, 160) || "Unknown server error";
                const reqId = typeof msg.request_id === "string" ? msg.request_id : undefined;
                const pending = reqId ? pendingText.get(reqId) : undefined;
                if (pending) {
                  pendingText.delete(reqId!);
                  pending.cleanup();
                  const error = new Error(errMsg) as Error & { code?: string };
                  error.code = errCode;
                  pending.reject(error);
                  if (msg.code !== "UNAUTHORIZED" && msg.code !== "FORBIDDEN") break;
                }
                console.error(`[vauxr] Device WebSocket server error (code=${errCode} url=${safeWsPath(url)}): ${errMsg}`);
                if (msg.code === "UNAUTHORIZED" || msg.code === "FORBIDDEN") {
                  terminal = true;
                  setConnectionError("Device authorization failed.");
                  ws.close();
                }
                opts.onError(msg.code, msg.message);
                break;
              }
            }
          } catch {
            addLog("rx", "Unparseable server message");
          }
        };

        ws.onclose = (event) => {
          if (wsRef.current !== ws) return;
          wsRef.current = null;
          authenticated = false;
          rejectPendingText("Device WebSocket disconnected before reply arrived");
          const code = typeof event?.code === "number" ? event.code : undefined;
          const reason = sanitizeLogText(event?.reason, 120);
          const closeDetail = [
            code !== undefined ? `code=${code}` : "",
            reason ? `reason=${reason}` : "",
          ].filter(Boolean).join(" ");
          if (code === 4003) {
            terminal = true;
            setConnectionError("Device authorization revoked.");
            opts.onRevoked?.({ code: 4003, reason });
          }
          if (!terminal && opts.reconnect) setState("connecting");
          addLog("sys", closeDetail ? `WebSocket closed (${closeDetail})` : "WebSocket closed");
          if (!stopped) {
            console.warn(
              `[vauxr] Device WebSocket closed (${closeDetail || "no close code"} url=${safeWsPath(url)}${terminal ? " terminal=true" : opts.reconnect ? " reconnecting=true" : ""})`,
            );
          }
          opts.onTransportLost?.();
          schedule();
        };

        ws.onerror = () => {
          if (wsRef.current !== ws) return;
          if (!opts.reconnect) setConnectionError("Browser voice connection failed. Disconnect before retrying.");
          addLog("sys", `WebSocket error (url=${safeWsPath(url)})`);
          console.error(`[vauxr] Device WebSocket error (url=${safeWsPath(url)} readyState=${ws.readyState})`);
        };
      };
      open();
    };

  const disconnect = () => {
    const hadSocket = wsRef.current !== null || retry !== undefined;
    stopped = true;
    generation++;
    if (retry !== undefined) clearTimeout(retry);
    retry = undefined;
    attempts = 0;
    const ws = wsRef.current;
    wsRef.current = null;
    authenticated = false;
    rejectPendingText("Device WebSocket disconnected");
    ws?.close();
    tokenRef.current = "";
    if (hadSocket) addLog("sys", "WebSocket disconnected");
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

  const sendText = (text: string, options?: SendTextOptions): Promise<ChatReply> => {
    const trimmed = text.trim();
    if (!trimmed || trimmed.length > 2000) {
      return Promise.reject(new Error("Text must be 1 to 2000 characters"));
    }
    const ws = wsRef.current;
    if (!ws || !authenticated || ws.readyState !== WebSocket.OPEN) {
      return Promise.reject(new Error("Device WebSocket is not connected"));
    }
    const requestId = options?.requestId ?? randomRequestId();
    if (!/^[a-f0-9]{32}$/.test(requestId)) {
      return Promise.reject(new Error("Invalid requestId"));
    }
    if (pendingText.has(requestId)) {
      return Promise.reject(new Error("Duplicate text request ID"));
    }
    const signal = options?.signal;
    if (signal?.aborted) {
      return Promise.reject(new Error("Text request aborted"));
    }
    return new Promise<ChatReply>((resolve, reject) => {
      const onAbort = () => {
        if (pendingText.delete(requestId)) {
          reject(new Error("Text request aborted"));
        }
      };
      const cleanup = () => {
        signal?.removeEventListener("abort", onAbort);
      };
      if (signal) signal.addEventListener("abort", onAbort, { once: true });
      pendingText.set(requestId, { resolve, reject, cleanup });
      ws.send(JSON.stringify({ type: "text.input", request_id: requestId, text: trimmed }));
      addLog("tx", "text.input");
    });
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
    sendText,
    chat: sendText,
  };
}
