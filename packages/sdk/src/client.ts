import {
  createSocket,
  type ChatReply,
  type ClientActionDefinition,
  type SendTextOptions,
  type SocketOptions,
} from "./createSocket.js";
import { createRealtime, type Control } from "./createRealtime.js";
import { createWebAudioAdapter } from "./createWebAudioAdapter.js";
import type { AudioAdapter, WakeWordAdapter } from "./adapters.js";

export enum VauxrState {
  DISCONNECTED = "disconnected",
  CONNECTING = "connecting",
  IDLE = "idle",
  LISTENING = "listening",
  PROCESSING = "processing",
  SPEAKING = "speaking",
  FOLLOW_UP = "follow_up",
  STANDBY = "standby",
  ANNOUNCING = "announcing",
  WAKING = "waking",
  ERROR = "error",
}

export type VauxrMode = "pipeline" | "live";

export type DeviceGesture = "double_press" | "triple_press" | "long_press";

export interface VauxrClientOptions {
  reconnect?: boolean | { initialDelayMs?: number; maxDelayMs?: number };
  audio?: AudioAdapter;
  wakeWord?: WakeWordAdapter;
  offerUrl?: string;
  onState?: (state: VauxrState) => void;
  onTranscript?: (text: string) => void;
  onControl?: (message: Control) => void;
  onError?: (error: Error) => void;
  /** Invoked when the server closes the device WebSocket with terminal close code 4003 (authorization revoked). */
  onRevoked?: (event: { code: number; reason: string }) => void;
  /** Client-declared actions advertised on /device WS hello and handled on client.action.request. */
  clientActions?: ClientActionDefinition[];
  /** Host-owned turn scheduling (e.g. local VAD and policy). */
  transportEvents?: Partial<SocketOptions>;
}

/** Owns device authentication and turn policy; transport and media lifetimes stay in their adapters. */
export class VauxrClient {
  readonly socket: ReturnType<typeof createSocket>;
  readonly realtime: ReturnType<typeof createRealtime>;
  readonly audio: AudioAdapter;
  private authenticated = false;
  private identity?: { id: string; token: string };
  private wake?: AbortController;
  private wakeRequest?: { onWake: () => void; onError?: (error: Error) => void };
  private resumeWake?: { onWake: () => void; onError?: (error: Error) => void };

  // Fence late permission grants separately from the server-ready and reply gates.
  private captureAttempt = 0;
  private awaitingPipelineReady = false;
  private acceptingPipelinePcm = false;
  private awaitingReply = false;
  private acceptingReply = false;
  private playbackTimer?: ReturnType<typeof setTimeout>;

  private offerUrl = "/device/webrtc/offer";
  private micMuted = false;
  private currentMode: VauxrMode = "pipeline";
  private volume = 85;
  private outputMuted = false;
  private pipelineState?: VauxrState;
  private lastState = VauxrState.DISCONNECTED;
  private lastLiveTranscript = "";
  private lastSocketError = "";
  private lastRealtimeError = "";

  constructor(private readonly options: VauxrClientOptions = {}) {
    if (typeof options.reconnect === "object") {
      const { initialDelayMs = 1000, maxDelayMs = 15000 } = options.reconnect;
      if (!Number.isFinite(initialDelayMs) || !Number.isFinite(maxDelayMs) ||
          initialDelayMs <= 0 || maxDelayMs < initialDelayMs) {
        throw new RangeError("Reconnect delays must be positive and maxDelayMs must not be below initialDelayMs.");
      }
    }
    this.audio = options.audio ?? createWebAudioAdapter();
    this.audio.setOutputVolume(this.volume / 100);
    const events = options.transportEvents;
    this.socket = createSocket({
      reconnect: options.reconnect ?? true,
      clientActions: options.clientActions ?? events?.clientActions,
      onRevoked: event => {
        options.onRevoked?.(event);
        events?.onRevoked?.(event);
      },
      onTransportLost: () => {
        this.authenticated = false;
        const wake = this.wakeRequest ?? this.resumeWake;
        this.clearMedia();
        this.resumeWake = wake;
      },
      onReady: () => {
        if (this.awaitingPipelineReady) {
          this.awaitingPipelineReady = false;
          this.acceptingPipelinePcm = true;
          this.socket.setState("listening");
        }
        const wake = this.resumeWake;
        if (this.authenticated && wake) {
          this.resumeWake = undefined;
          void this.armWake(wake.onWake, wake.onError).catch(error => wake.onError?.(error));
        }
        events?.onReady?.();
      },
      onControl: message => {
        if (message.type === "hello" && !this.authenticated) {
          this.realtime.setStandbyDuration(message.realtime?.taper?.disconnect_timeout_ms);
          this.realtime.setVadStopSeconds(message.realtime?.vad?.stop_secs);
          this.authenticated = true;
          this.reportVolume();
        }
        options.onControl?.(message);
        if (events?.onControl) { events.onControl(message); return; }
        if (message.type === "device.control") this.applyControl(message);
        if (message.type === "realtime.followup" && this.identity) {
          this.realtime.followup(message, this.identity.id, this.identity.token,
            this.mode === "live" && !this.micMuted, this.offerUrl);
        } else this.realtime.control(message);
      },
      onTranscript: text => {
        options.onTranscript?.(text);
        events?.onTranscript?.(text);
      },
      onAudioStart: rate => {
        if (events?.onAudioStart) { events.onAudioStart(rate); return; }
        if (!this.awaitingReply) return;
        this.acceptingReply = true;
        this.audio.setPlaybackRate(rate);
      },
      onAudioFrame: pcm => {
        if (events?.onAudioFrame) { events.onAudioFrame(pcm); return; }
        if (!this.acceptingReply) return;
        this.pipelineState = VauxrState.SPEAKING;
        this.notifyState();
        this.audio.queuePlayback(pcm);
      },
      onPushAudio: (pcm, rate) => {
        if (events?.onPushAudio) { events.onPushAudio(pcm, rate); return; }
        if (this.state !== VauxrState.IDLE && this.state !== VauxrState.STANDBY && this.state !== VauxrState.ANNOUNCING) return;
        if (this.playbackTimer !== undefined) { clearTimeout(this.playbackTimer); this.playbackTimer = undefined; }
        this.pipelineState = VauxrState.ANNOUNCING;
        this.notifyState();
        this.audio.setPlaybackRate(rate);
        this.audio.queuePlayback(pcm);
      },
      onAudioEnd: followUp => {
        if (events?.onAudioEnd) { events.onAudioEnd(followUp); return; }
        const announced = this.pipelineState === VauxrState.ANNOUNCING;
        if (!this.acceptingReply && !announced) return;
        this.acceptingReply = this.awaitingReply = false;
        const finish = () => {
          this.audio.resetPlayback();
          // Standalone Pipeline capture has ended; only an open mic is FOLLOW_UP.
          this.pipelineState = undefined;
          this.notifyState();
        };
        const wait = this.audio.playbackRemainingMs?.() ?? 0;
        if (this.playbackTimer !== undefined) clearTimeout(this.playbackTimer);
        if (wait > 0) this.playbackTimer = setTimeout(finish, wait);
        else finish();
      },
      onError: (code, message) => {
        options.onError?.(new Error(message));
        if (events?.onError) events.onError(code, message);
        else if (this.mode === "pipeline") this.cancel();
      },
    });
    this.realtime = createRealtime(this.socket.sendJson);
    let previousSocketState = this.socket.state;
    this.socket.subscribe(() => {
      const disconnected = this.socket.state === "disconnected" && previousSocketState !== "disconnected";
      previousSocketState = this.socket.state;
      if (disconnected && this.identity) {
        this.authenticated = false;
        this.identity = undefined;
        this.clearMedia();
      }
      this.notifyState();
      const error = this.socket.connectionError;
      if (error !== this.lastSocketError) {
        this.lastSocketError = error;
        if (error) options.onError?.(new Error(error));
      }
    });
    this.realtime.subscribe(() => {
      this.notifyState();
      const error = this.realtime.error;
      if (error !== this.lastRealtimeError) {
        this.lastRealtimeError = error;
        if (error) options.onError?.(new Error(error));
      }
      if (this.realtime.transcript !== this.lastLiveTranscript) {
        this.lastLiveTranscript = this.realtime.transcript;
        options.onTranscript?.(this.lastLiveTranscript);
      }
    });
  }

  get mode(): VauxrMode { return this.currentMode; }

  get state(): VauxrState {
    const socket = this.socket.state;
    if (socket === "disconnected") return this.socket.connectionError ? VauxrState.ERROR : VauxrState.DISCONNECTED;
    if (this.socket.connectionError || this.realtime.error) return VauxrState.ERROR;
    if (this.realtime.waking) return VauxrState.WAKING;
    if (socket === "connecting") return VauxrState.CONNECTING;
    // Device WebSocket controls still arrive during Live; peer state wins while media is active.
    switch (this.realtime.state) {
      case "connecting": return this.realtime.captureReady ? VauxrState.LISTENING : VauxrState.CONNECTING;
      case "listening": return VauxrState.LISTENING;
      case "follow-up": return VauxrState.FOLLOW_UP;
      case "playback": return VauxrState.ANNOUNCING;
      case "speaking": return VauxrState.SPEAKING;
      case "processing": return VauxrState.PROCESSING;
      case "standby": return this.pipelineState === VauxrState.ANNOUNCING ? VauxrState.ANNOUNCING : VauxrState.STANDBY;
      case "mic-permission": return VauxrState.CONNECTING;
    }
    if (this.mode === "live") return this.pipelineState ?? VauxrState.IDLE;
    return this.pipelineState ?? ({
      connected: VauxrState.IDLE, listening: VauxrState.LISTENING,
      processing: VauxrState.PROCESSING, speaking: VauxrState.SPEAKING,
    }[socket]);
  }

  private notifyState() {
    const state = this.state;
    if (state === this.lastState) return;
    this.lastState = state;
    this.options.onState?.(state);
  }

  connect(url: string, deviceId: string, token: string) {
    const endpoint = new URL(url);
    if (!["ws:", "wss:"].includes(endpoint.protocol) || endpoint.pathname !== "/device" ||
        endpoint.username || endpoint.password || endpoint.search || endpoint.hash) {
      throw new TypeError("Use a WS/WSS /device URL without credentials, query or fragment.");
    }
    if (this.socket.state !== "disconnected") return;
    this.offerUrl = this.options.offerUrl ??
      `${endpoint.protocol === "wss:" ? "https:" : "http:"}//${endpoint.host}/device/webrtc/offer`;
    this.authenticated = false;
    this.identity = { id: deviceId, token };
    this.realtime.clearError();
    this.realtime.clearTranscript();
    this.socket.connect(endpoint.href, deviceId, token);
  }

  disconnect() {
    this.authenticated = false;
    this.identity = undefined;
    this.resumeWake = undefined;
    this.clearMedia();
    this.realtime.clearError();
    this.realtime.clearTranscript();
    this.socket.disconnect();
  }

  private clearMedia() {
    this.captureAttempt++;
    this.awaitingPipelineReady = this.acceptingPipelinePcm = this.awaitingReply = this.acceptingReply = false;
    if (this.playbackTimer !== undefined) clearTimeout(this.playbackTimer);
    this.disarmWake();
    this.pipelineState = undefined;
    this.audio.stopCapture();
    this.audio.stopPlayback();
    this.realtime.stop();
  }

  /** The legacy "standard" input still selects Pipeline. */
  setMode(selection: VauxrMode | "standard") {
    const mode = selection === "standard" ? "pipeline" : selection;
    if (mode === this.mode) return;
    this.currentMode = mode;
    this.cancel();
  }

  async action() {
    const state = this.state;
    if (!this.authenticated || !this.identity || state === VauxrState.ERROR) return;
    if (![VauxrState.IDLE, VauxrState.STANDBY].includes(state)) {
      this.cancel();
      return;
    }
    if (this.micMuted) return;
    this.disarmWake();
    if (state === VauxrState.STANDBY && !this.realtime.receiveOnly) { this.realtime.resume(); return; }
    this.audio.preparePlayback();
    this.audio.cue("wake");
    if (this.mode === "live") {
      await this.realtime.start(this.identity.id, this.identity.token, "live", this.offerUrl);
      return;
    }
    const attempt = ++this.captureAttempt;
    this.socket.setState("listening");
    this.audio.configure({ onPcmChunk: pcm => {
      if (this.acceptingPipelinePcm && attempt === this.captureAttempt && !this.micMuted) this.socket.sendAudioFrame(pcm);
    } });
    try {
      await this.audio.startCapture();
      if (attempt !== this.captureAttempt) return;
      this.pipelineState = undefined;
      this.awaitingPipelineReady = true;
      this.socket.sendVoiceStart();
    } catch (error) {
      if (attempt !== this.captureAttempt) return;
      this.cancel();
      this.options.onError?.(error instanceof Error ? error : new Error(String(error)));
    }
  }

  /** Finish a Pipeline utterance. Live uses server VAD, so it never sends voice.end here. */
  endUtterance() {
    // Live negotiation projects LISTENING but is not a Pipeline capture.
    if (this.mode !== "pipeline" || this.realtime.state === "connecting" || this.state !== VauxrState.LISTENING) return;
    if (!this.awaitingPipelineReady && !this.acceptingPipelinePcm) { this.cancel(); return; }
    this.captureAttempt++;
    this.awaitingPipelineReady = this.acceptingPipelinePcm = false;
    this.awaitingReply = true;
    this.audio.stopCapture();
    this.socket.sendJson({ type: "voice.end" });
    this.socket.setState("processing");
  }

  cancel() {
    this.clearMedia();
    if (this.socket.state !== "disconnected" && this.socket.state !== "connecting") {
      this.socket.sendJson({ type: "abort" });
      this.socket.setState("connected");
    }
  }

  setMicrophoneMuted(muted: boolean) {
    if (muted === this.micMuted) return;
    this.micMuted = muted;
    if (muted) this.disarmWake();
    this.realtime.setMicMuted(muted);
  }

  async armWake(onWake: () => void = () => { void this.action(); }, onError = this.options.onError) {
    this.disarmWake();
    if (this.micMuted || !this.options.wakeWord) return;
    this.wakeRequest = { onWake, onError };
    const wake = new AbortController();
    this.wake = wake;
    try { await this.options.wakeWord.start({
      signal: wake.signal,
      onWake: () => {
        if (wake.signal.aborted) return;
        this.disarmWake();
        onWake();
      },
      onError: error => { if (!wake.signal.aborted) onError?.(error); },
    }); } catch (error) {
      if (this.wake === wake) this.disarmWake();
      throw error;
    }
  }

  disarmWake() {
    this.wakeRequest = undefined;
    this.resumeWake = undefined;
    this.wake?.abort();
    this.wake = undefined;
  }

  button(gesture: DeviceGesture) {
    if (this.authenticated)
      this.socket.sendJson({ type: "device.button", button: "action", gesture });
  }

  sendText(text: string, options?: SendTextOptions): Promise<ChatReply> {
    return this.socket.sendText(text, options);
  }

  chat(text: string, options?: SendTextOptions): Promise<ChatReply> {
    return this.socket.sendText(text, options);
  }

  setVolume(volume: number, muted = this.outputMuted) {
    if (!Number.isFinite(volume)) return;
    this.volume = Math.round(Math.max(0, Math.min(100, volume)));
    this.outputMuted = muted;
    this.audio.setOutputVolume(this.volume / 100);
    this.audio.setMuted(muted);
    this.realtime.volume(this.volume / 100, muted);
    this.reportVolume();
  }

  private reportVolume() {
    if (this.authenticated) this.socket.sendJson({ type: "device.status", volume: this.outputMuted ? 0 : this.volume });
  }

  private applyControl(message: Control) {
    if (message.command === "set_volume" && typeof message.params?.volume === "number")
      this.setVolume(message.params.volume);
    if (message.command === "mute" || message.command === "unmute")
      this.setVolume(this.volume, message.command === "mute");
  }
}
