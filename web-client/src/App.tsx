import type { ApiAgent } from "./hooks/useAgents";
import {
  ABORT_MESSAGE,
  SpeechSegmenter,
  VauxrClient,
  VauxrState,
  createFollowUpWindow,
  loadWakePhrase,
  createLocalWakeWord,
} from "@vauxr/sdk";
import { useBrowserWake } from "./hooks/useBrowserWake";
import "./hooks/realtimeDiagnostics";
import { jsonResponse, ownerFetch } from "./auth/api";
import { readIdentity } from "./auth/browser";
import { useMicHistory } from "./hooks/micHistory";
import { useMicCalibration } from "./hooks/useMicCalibration";
import { useRealtime } from "./hooks/useRealtime";
import OwnerGate from "./auth/OwnerGate";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import Layout from "./components/Layout";
import Sidebar from "./components/Sidebar";
import TalkPanel from "./components/TalkPanel";
import {
  DEFAULT_VOICE, changeBrowserVoice, fromSpeechMode, readBrowserVoice, toSpeechMode,
  type BrowserVoice, type BrowserVoiceChange,
} from "./browserVoice";
import { AppearanceProvider } from "./components/Appearance";
import AssistantControls, { type ChatLine } from "./components/AssistantControls";
import Assistant from "./components/Assistant";
import { assistantStatus } from "./hooks/assistantStatus";
import { useActiveRoute } from "./hooks/useActiveRoute";
import LogPane from "./components/LogPane";
import ConfigPanel from "./components/ConfigPanel";
import AgentsPanel from "./components/AgentsPanel";
import AddAgent from "./components/AddAgent";
import HumansPanel from "./components/HumansPanel";
import AddHuman from "./components/AddHuman";
import { useIdentifiedHuman } from "./hooks/useIdentifiedHuman";
import DevicesPanel from "./components/DevicesPanel";
import SettingsPanel from "./components/SettingsPanel";
import {
  buildNavUrl,
  formatNavHash,
  parseNavHash,
  type NavRoute,
  type SettingsScreenId,
} from "./navigation";
import { useWebSocket } from "./hooks/useWebSocket";
import { browserAudio, useAudio } from "./hooks/useAudio";
import { loadSoundEffects, loadStartupChime, saveSoundEffects, withSoundEffects } from "./hooks/soundEffects";

// Only an omitted advertisement enables the legacy route. Offers carry the device bearer.
function resolveOfferUrl(value: unknown, serverOrigin: string): string | undefined | null {
  if (value === undefined) return undefined;
  if (typeof value !== "string" || !value.trim()) return null;
  try {
    const url = new URL(value, serverOrigin);
    if ((url.protocol === "http:" || url.protocol === "https:") &&
        url.origin === serverOrigin && !url.username && !url.password) return url.href;
  } catch {
    // A malformed advertisement is not a request for the legacy route.
  }
  return null;
}

const CONNECTED_STATES = [
  "connected",
  "listening",
  "processing",
  "speaking",
] as const;

export default function App() {
  return (
    <AppearanceProvider>
      <OwnerGate>
        <OwnerApp />
      </OwnerGate>
    </AppearanceProvider>
  );
}

const mobileWorkspace = "(max-width: 760px)";
const isMobileWorkspace = () => window.matchMedia?.(mobileWorkspace).matches ?? false;
function subscribeMobileWorkspace(notify: () => void) {
  const media = window.matchMedia?.(mobileWorkspace);
  media?.addEventListener("change", notify);
  return () => media?.removeEventListener("change", notify);
}

function OwnerApp() {
  const [agentsRefreshVersion, setAgentsRefreshVersion] = useState(0);
  const [pendingAgentSettingsId, setPendingAgentSettingsId] = useState("");
  const [humansRefreshVersion, setHumansRefreshVersion] = useState(0);
  const humanControlRef = useRef<(message: { type: string; human?: unknown }) => boolean>(() => false);
  const [settingsDirty, setSettingsDirty] = useState(false);
  const settingsDirtyRef = useRef(settingsDirty);
  settingsDirtyRef.current = settingsDirty;
  const [navRoute, setNavRoute] = useState<NavRoute>(() =>
    parseNavHash(window.location.hash),
  );
  const navRouteRef = useRef(navRoute);
  navRouteRef.current = navRoute;
  const activeSection = navRoute.section;
  const activeSettingsScreen = navRoute.settingsScreen;

  const commitNavRoute = useCallback(
    (next: NavRoute, historyMode: "push" | "replace" = "push") => {
      const current = navRouteRef.current;
      const sameRoute =
        current.section === next.section &&
        (next.section !== "settings" ||
          current.settingsScreen === next.settingsScreen);
      navRouteRef.current = next;
      setNavRoute(next);
      const targetHash = formatNavHash(next);
      if (window.location.hash !== targetHash) {
        const url = buildNavUrl(next, window.location);
        if (historyMode === "replace" || sameRoute) {
          window.history.replaceState(null, "", url);
        } else {
          window.history.pushState(null, "", url);
        }
      }
    },
    [],
  );

  // Sync browser Back/Forward and manual hash edits back into React state.
  useEffect(() => {
    const syncFromHash = () => {
      const parsed = parseNavHash(window.location.hash);
      const current = navRouteRef.current;
      const changed =
        parsed.section !== current.section ||
        (parsed.section === "settings" &&
          parsed.settingsScreen !== current.settingsScreen);
      if (!changed) return;
      if (
        settingsDirtyRef.current &&
        !window.confirm("Discard unsaved Settings edits?")
      ) {
        // Restore the previous hash so URL and UI stay consistent when the user cancels.
        window.history.replaceState(null, "", buildNavUrl(current, window.location));
        return;
      }
      navRouteRef.current = parsed;
      setNavRoute(parsed);
    };
    window.addEventListener("hashchange", syncFromHash);
    window.addEventListener("popstate", syncFromHash);
    return () => {
      window.removeEventListener("hashchange", syncFromHash);
      window.removeEventListener("popstate", syncFromHash);
    };
  }, []);

  const navigateActionRef = useRef<(view: string) => boolean>(() => false);
  navigateActionRef.current = (view: string) => {
    if (view === "home" || view === "agents") {
      commitNavRoute({ section: "agents", settingsScreen: navRouteRef.current.settingsScreen });
      return true;
    }
    if (view === "humans") {
      commitNavRoute({ section: "humans", settingsScreen: navRouteRef.current.settingsScreen });
      return true;
    }
    if (view === "devices") {
      commitNavRoute({ section: "devices", settingsScreen: navRouteRef.current.settingsScreen });
      return true;
    }
    if (view === "settings") {
      commitNavRoute({ section: "settings", settingsScreen: navRouteRef.current.settingsScreen });
      return true;
    }
    if (view === "plugins" || view === "webhooks") {
      commitNavRoute({ section: "settings", settingsScreen: view });
      return true;
    }
    return false;
  };
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [connectionModalOpen, setConnectionModalOpen] = useState(false);
  const [browserConnectionError, setBrowserConnectionError] = useState("");
  const connectionButtonRef = useRef<HTMLButtonElement>(null);
  const [logOpen, setLogOpen] = useState(false);
  const logToggleLabel = logOpen ? "Hide log" : "Show log";
  const logToggle = useRef<HTMLButtonElement>(null);
  const mobile = useSyncExternalStore(subscribeMobileWorkspace, isMobileWorkspace, () => false);
  const changeAssistantOpen = useCallback((open: boolean) => {
    if (!open) setLogOpen(false);
    setAssistantOpen(open);
  }, []);
  const closeLog = () => {
    setLogOpen(false);
    logToggle.current?.focus();
  };
  const activeRoute = useActiveRoute();
  const browserCredential = useCallback(() => credential.current, []);
  const [powerRequested, setPowerRequested] = useState(false);
  const bootHello = useRef(false);
  const [enrollingBrowser, setEnrollingBrowser] = useState(false);
  const [connectionEpoch, setConnectionEpoch] = useState(0);
  const [modeLoaded, setModeLoaded] = useState(false);
  const [modeBusy, setModeBusy] = useState(false);
  const [modeError, setModeError] = useState("");
  const [voiceWaking, setVoiceWaking] = useState(false);
  const [voiceConflict, setVoiceConflict] = useState("");
  const [chatOnly, setChatOnly] = useState(false);
  const [availableVoiceModes, setAvailableVoiceModes] = useState<BrowserVoice["mode"][]>(["pipeline", "live"]);
  const [deviceRoute, setDeviceRoute] = useState<Pick<ApiAgent, "id" | "name" | "avatar_url" | "avatar_revision">>();
  const route = deviceRoute ?? activeRoute;
  const [talkTarget, setTalkTarget] = useState<ApiAgent>();
  const [talkBusy, setTalkBusy] = useState(false);
  const [talkError, setTalkError] = useState("");
  const assistantClose = useRef<HTMLButtonElement>(null);
  const switching = useRef(false);
  const modeRequest = useRef(0);
  const segmenter = useRef(new SpeechSegmenter());
  const acceptPlayback = useRef(false);
  const acceptPush = useRef(false);
  const awaitingReady = useRef(false);
  const responseExpected = useRef(false);
  const credential = useRef("");
  const [transcript, setTranscript] = useState("");
  const [pipelineChat, setPipelineChat] = useState<ChatLine[]>([]);
  const nextChatId = useRef(0);
  const appendPipelineChat = useCallback((role: "user" | "assistant", text: string, typed = false) => {
    const content = text.trim();
    if (!content) return;
    const prefix = role === "user" ? "You: " : "Agent: ";
    // Match Live's display budget; trim the oldest conversation first.
    const limit = 6000;
    const line = {
      id: String(++nextChatId.current),
      text: prefix + content.slice(-(limit - prefix.length)),
      label: typed && role === "assistant" ? "Agent text response" : undefined,
    };
    setPipelineChat(previous => {
      let remaining = limit - line.text.length;
      let first = previous.length;
      while (first > 0 && previous[first - 1].text.length <= remaining) {
        remaining -= previous[--first].text.length;
      }
      return [...previous.slice(first), line];
    });
  }, []);
  const [talking, setTalking] = useState(false);
  const [followUpListening, setFollowUpListening] = useState(false);
  const talkingRef = useRef(false);
  const captureReadyRef = useRef(false);
  const captureGeneration = useRef(0);
  const replyTimer = useRef<ReturnType<typeof setTimeout>>();
  const followUpWindow = useRef(createFollowUpWindow());
  const clearVoiceTimers = () => {
    if (replyTimer.current !== undefined) { clearTimeout(replyTimer.current); replyTimer.current = undefined; }
    followUpWindow.current.cancel();
  };
  const stopCapture = () => {
    captureGeneration.current++;
    captureReadyRef.current = false;
    talkingRef.current = false;
    segmenter.current.reset();
    setTalking(false);
    setFollowUpListening(false);
    audio.stopCapture();
  };
  const [wsUrl, setWsUrl] = useState("");
  const offerUrl = useRef<string | undefined | null>(undefined);

  const [deviceId, setDeviceId] = useState("");
  const deviceIdRef = useRef("");
  deviceIdRef.current = deviceId;
  useEffect(() => { setPipelineChat([]); }, [deviceId]);
  useEffect(() => {
    if (typeof indexedDB === "undefined") return;
    let alive = true;
    void Promise.resolve()
      .then(() => readIdentity())
      .then((saved) => {
        if (alive && saved?.deviceId) {
          setDeviceId((current) => current || saved.deviceId);
        }
      })
      .catch(() => {});
    return () => { alive = false; };
  }, []);

  const [voice, setVoice] = useState(DEFAULT_VOICE);
  const voiceRef = useRef(voice);
  voiceRef.current = voice;
  const isLive = voice.mode === "live";
  const usesRtc = voice.transport === "webrtc";
  const pushToTalk = !usesRtc && voice.interaction === "hold";
  const socketHandsFree = !usesRtc && !pushToTalk;
  const modeRequestPending = useRef(false);
  const [micMuted, setMicMuted] = useState(false);
  const micMutedRef = useRef(false);
  const [soundEffects, setSoundEffects] = useState(loadSoundEffects);
  const soundEffectsRef = useRef(soundEffects);
  const toggleSoundEffects = () => {
    const enabled = !soundEffectsRef.current;
    soundEffectsRef.current = enabled;
    setSoundEffects(enabled);
    saveSoundEffects(enabled);
  };
  const [, bumpWakePhrase] = useState(0);
  const wakePhrase = loadWakePhrase(route.id);
  const wakePhraseRef = useRef(wakePhrase);
  wakePhraseRef.current = wakePhrase;
  const [inputLevel, setInputLevel] = useState(0);
  const [outputVolume, setOutputVolumeState] = useState(0.85);
  const [outputMuted, setOutputMutedState] = useState(false);
  const mutedRef = useRef(false);
  const [latencyMs, setLatencyMs] = useState<number | null>(null);

  // Round-trip latency: voice.end → first audio frame back from server.
  const pendingLatencyStart = useRef<number | null>(null);

  const wsOpts = useMemo(
    () => ({
      onReady: () => {},
      onPushAudio: (_pcm: ArrayBuffer, _rate: number) => {},
      onControl: (_message: Parameters<ReturnType<typeof useRealtime>["control"]>[0]) => {},
      onTranscript: (text: string) => {
        setVoiceWaking(false);
        setModeError("");
        setTranscript(text);
        if (voiceRef.current.mode === "pipeline") appendPipelineChat("user", text);
      },
      onAudioStart: (sampleRate: number) => {
        setModeError("");
        audio.setPlaybackRate(sampleRate);
      },
      onAudioFrame: (pcm: ArrayBuffer) => {
        if (pendingLatencyStart.current != null) {
          setLatencyMs(
            Math.round(performance.now() - pendingLatencyStart.current),
          );
          pendingLatencyStart.current = null;
        }
        ws.setState("speaking");
        audio.queuePlayback(pcm);
      },
      onAudioEnd: (followUp: boolean) => {
        audio.resetPlayback();
        setFollowUpListening(followUp);
      },
      onError: (_code: string, _message: string) => {},
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const [client] = useState(() => new VauxrClient({
    audio: withSoundEffects(browserAudio(), () => soundEffectsRef.current),
    wakeWord: createLocalWakeWord(() => wakePhraseRef.current),
    clientActions: [
      {
        name: "ui.navigate",
        description: "Open a view in the Vauxr web portal.",
        params_schema: {
          type: "object",
          properties: {
            view: {
              type: "string",
              enum: ["home", "devices", "agents", "plugins", "webhooks", "settings"],
            },
          },
          required: ["view"],
          additionalProperties: false,
        },
        handler: (params) => {
          const view = typeof params.view === "string" ? params.view : "";
          if (!navigateActionRef.current(view)) {
            return { status: "failed", detail: `Unsupported view: ${view}` };
          }
          return { status: "ok", data: { view } };
        },
      },
    ],
    transportEvents: wsOpts,
  }));
  const ws = useWebSocket(wsOpts, client.socket);
  const realtime = useRealtime(ws.sendJson, client.realtime);
  const micHistory = useMicHistory(realtime.watchMic);
  const stopCalibration = useMicCalibration(powerRequested && modeLoaded && !micMuted && !chatOnly && !voiceConflict &&
    !talking && !followUpListening && (realtime.state === "stopped" || realtime.state === "standby"),
    realtime.monitorMic);
  const audio = useAudio({
    onPcmChunk: useCallback(
      (pcm: Int16Array) => {
        if (micMutedRef.current || !talkingRef.current || !captureReadyRef.current) return;
        if (socketHandsFree) {
          if (responseExpected.current && !acceptPlayback.current) return;
          segmenter.current.push(
            pcm,
            () => {
              clearVoiceTimers();
              setFollowUpListening(false);
              acceptPlayback.current = false;
              audio.stopPlayback();
              ws.sendJson(ABORT_MESSAGE);
              awaitingReady.current = true;
              responseExpected.current = false;
              ws.sendVoiceStart();
              ws.setState("listening");
            },
            ws.sendAudioFrame,
            () => {
              responseExpected.current = true;
              ws.sendJson({ type: "voice.end" });
              ws.setState("processing");
              pendingLatencyStart.current = performance.now();
            },
          );
        } else ws.sendAudioFrame(pcm);
      },
      [ws, socketHandsFree],
    ),
    onInputLevel: useCallback((level: number) => {
      setInputLevel(level);
    }, []),
  }, client.audio);

  useEffect(() => {
    const stop = () => {
      clearVoiceTimers();
      responseExpected.current = false;
      segmenter.current.reset();
      acceptPlayback.current = false;
      acceptPush.current = false;
      captureGeneration.current++;
      captureReadyRef.current = false;
      talkingRef.current = false;
      setTalking(false);
      audio.stopCapture();
      audio.stopPlayback();
      realtime.stop();
      client.disconnect();
    };
    window.addEventListener("voice-stop", stop);
    return () => {
      window.removeEventListener("voice-stop", stop);
      stop();
    };
  }, []);
  useEffect(() => {
    if (realtime.state === "listening" || realtime.state === "follow-up" || realtime.state === "speaking") {
      setModeError("");
    }
  }, [realtime.state]);

  useEffect(() => {
    if (ws.state === "disconnected") {
      setVoiceWaking(false);
      clearVoiceTimers();
      realtime.stop();
      responseExpected.current = false;
      segmenter.current.reset();
      acceptPlayback.current = false;
      acceptPush.current = false;
      captureGeneration.current++;
      captureReadyRef.current = false;
      talkingRef.current = false;
      setTalking(false);
      audio.stopCapture();
      audio.stopPlayback();
    }
  }, [ws.state]);

  // The SDK holds one handler object across renders; refresh its delegates with the current UI policy.
  wsOpts.onControl = (message) => {
    if (message.type === "hello") {
      offerUrl.current = resolveOfferUrl(message.realtime?.offer_url, window.location.origin);
      bootHello.current = true;
    } else if (humanControlRef.current(message)) {
      // Handled by useIdentifiedHuman
    } else if (message.type === "voice.status") {
      if (message.status === "waking" || (message.reason === "voice_engine_waking" && message.status !== "ready")) {
        setModeError("");
        setVoiceWaking(true);
      } else if (message.status === "ready" || message.status === "idle") {
        setVoiceWaking(false);
      }
      realtime.control(message);
    } else if (message.type === "audio.start" || message.type === "speech.start") {
      setModeError("");
      realtime.control(message);
    } else if (message.type === "error" && (message as { fatal?: boolean }).fatal === true) {
      setVoiceWaking(false);
      realtime.stop();
      setModeError(typeof message.message === "string" && message.message ? message.message : "Voice error");
      realtime.control(message);
    } else if (message.type === "realtime.ready") {
      setVoiceWaking(false);
      realtime.control(message);
    } else if (message.type === "transcript.reply") {
      if (!isLive && typeof message.text === "string") appendPipelineChat("assistant", message.text);
    } else if (message.type === "realtime.followup") {
      realtime.followup(message, deviceId, credential.current, isLive && !micMutedRef.current &&
        modeLoaded && !modeBusy && !chatOnly && !voiceConflict && availableVoiceModes.includes("live") &&
        offerUrl.current !== null, offerUrl.current ?? undefined);
    } else if (message.type === "device.control") {
      const volume = message.params?.volume;
      if (message.command === "mute") setMuted(true);
      else if (message.command === "unmute") setMuted(false);
      else if (message.command === "set_volume" && typeof volume === "number" &&
          Number.isInteger(volume) && volume >= 0 && volume <= 100) {
        setVolume(volume / 100);
      }
    } else if (realtime.control(message) === "no-reply" && playbackEnabled.current) {
      audio.cue("goodbye");
    }
  };
  wsOpts.onReady = () => {
    awaitingReady.current = false;
    if (captureReadyRef.current && talkingRef.current) ws.setState("listening");
  };
  wsOpts.onError = (code: string, message: string) => {
    // Failed Pipeline turns cannot retain capture or accept a late response.
    // Realtime owns its own error teardown through onControl.
    setVoiceWaking(false);
    if (!usesRtc) stopVoice();
    // When WebRTC is active, realtime.control() already captures and surfaces
    // the error (unless it is a history error arriving after peer teardown).
    if (!usesRtc || code === "REALTIME_HISTORY_FAILED" || realtime.state === "stopped") {
      setModeError(message);
    }
  };
  wsOpts.onAudioStart = (rate: number) => {
    setVoiceWaking(false);
    if (!responseExpected.current || awaitingReady.current) return;
    // A response can only begin after our utterance has ended. Ignore late
    // response frames while recording the replacement utterance.
    if (
      captureReadyRef.current &&
      (pushToTalk || segmenter.current.active)
    )
      return;
    acceptPlayback.current = true;
    audio.setPlaybackRate(rate);
  };
  wsOpts.onAudioFrame = (pcm: ArrayBuffer) => {
    if (!acceptPlayback.current) return;
    if (pendingLatencyStart.current != null) {
      setLatencyMs(Math.round(performance.now() - pendingLatencyStart.current));
      pendingLatencyStart.current = null;
    }
    ws.setState("speaking");
    audio.queuePlayback(pcm);
  };
  wsOpts.onPushAudio = (pcm, rate) => {
    // Push audio is a separate wire frame; it must not open the turn-response gate.
    // Allow push/announcement audio during passive follow-up when the user is not
    // actively speaking, cleanly stopping passive capture first.
    if (
      chatOnly ||
      (talkingRef.current && (pushToTalk || segmenter.current.active)) ||
      responseExpected.current ||
      (realtime.state !== "stopped" && realtime.state !== "standby")
    )
      return;
    clearVoiceTimers();
    if (talkingRef.current) stopCapture();
    client.disarmWake();
    acceptPush.current = true;
    audio.setPlaybackRate(rate);
    audio.queuePlayback(pcm);
    ws.setState("speaking");
  };
  wsOpts.onAudioEnd = (followUp: boolean) => {
    const pushed = acceptPush.current;
    if (!pushed && !acceptPlayback.current) {
      if (responseExpected.current && !awaitingReady.current && !followUp) {
        responseExpected.current = false;
        pendingLatencyStart.current = null;
        if (playbackEnabled.current) audio.cue("goodbye");
        stopCapture();
      }
      return;
    }
    responseExpected.current = false;
    acceptPlayback.current = false;
    const emptyReply = !pushed && pendingLatencyStart.current !== null;
    const finish = () => {
      acceptPush.current = false;
      audio.resetPlayback();
      ws.setState("connected");
      if (pushed) return;
      if (emptyReply && !followUp) {
        pendingLatencyStart.current = null;
        if (playbackEnabled.current) audio.cue("goodbye");
      }
      if (socketHandsFree && !followUp) {
        stopCapture();
        return;
      }
      setFollowUpListening(followUp && socketHandsFree && talkingRef.current);
      if (followUp && socketHandsFree && talkingRef.current) {
        // Follow-up is an opportunity, not permission to retain the mic forever.
        followUpWindow.current.arm(() => {
          stopCapture();
          if (playbackEnabled.current) audio.cue("goodbye");
        });
      }
    };
    const queued = audio.playbackRemainingMs?.() ?? 0;
    if (queued > 0) {
      // audio.end is a wire boundary; Action remains Stop reply until the
      // browser audio queue has drained (or the user barges in).
      clearVoiceTimers();
      ws.setState("speaking");
      replyTimer.current = setTimeout(finish, queued);
    } else finish();
  };

  const handleConnect = useCallback(
    (url: string, dev: string, token: string) => {
      credential.current = token;
      offerUrl.current = undefined;
      setVoiceWaking(false);
      setModeError("");
      setTalkError("");
      setTranscript("");
      setPipelineChat([]);
      client.realtime.clearError?.();
      client.realtime.clearTranscript?.();
      setModeLoaded(false);
      if (dev !== deviceIdRef.current) setDeviceRoute(undefined);
      setConnectionEpoch((epoch) => epoch + 1);
      setWsUrl(url);

      setDeviceId(dev);
      client.connect(url, dev, token);
    },
    [client],
  );

  const stopVoice = useCallback(() => {
    setVoiceWaking(false);
    clearVoiceTimers();
    client.disarmWake();
    captureGeneration.current++;
    captureReadyRef.current = false;
    talkingRef.current = false;
    segmenter.current.reset();
    acceptPlayback.current = false;
    acceptPush.current = false;
    responseExpected.current = false;
    setTalking(false);
    setInputLevel(0);
    pendingLatencyStart.current = null;
    setFollowUpListening(false);
    audio.stopCapture();
    audio.stopPlayback();
    realtime.stop();
    ws.sendJson(ABORT_MESSAGE);
    if (ws.state !== "disconnected" && ws.state !== "connecting") ws.setState("connected");
  }, [audio, client, realtime, ws]);

  const stopVoiceRef = useRef(stopVoice);
  stopVoiceRef.current = stopVoice;

  useEffect(() => {
    if (!deviceId) return;
    const controller = new AbortController();
    const refresh = async (event?: Event) => {
      const detail = (event as CustomEvent | undefined)?.detail;
      if (
        event &&
        event.type !== "agent-route-changed" &&
        (detail?.source === "talk" ||
          (detail?.scope !== "global" && detail?.deviceId !== deviceId))
      )
        return;
      const attempt = ++modeRequest.current;
      if (!event) setModeBusy(true);
      try {
        const response = await ownerFetch(
          `/api/devices/${encodeURIComponent(deviceId)}/speech`,
          { signal: controller.signal },
        );
        if (!response.ok) throw new Error("Unable to load device voice mode");
        const data = await response.json();
        if (attempt !== modeRequest.current || controller.signal.aborted)
          return;
        const policy = data.policy;
        setChatOnly(policy?.chat_only === true);
        if (policy?.chat_only) stopVoiceRef.current();
        setAvailableVoiceModes(
          policy?.assigned || policy?.configured
            ? (policy.available_modes as unknown[]).flatMap(value => {
                const mode = fromSpeechMode(value);
                return mode ? [mode] : [];
              })
            : ["pipeline", "live"],
        );
        setVoiceConflict(policy?.conflict || "");
        setDeviceRoute(
          policy?.agents?.find((agent: ApiAgent) => agent.id === policy.agent_id)
          ?? (policy?.assigned ? {id: "", name: "Assigned agent unavailable"} : undefined),
        );
        if (policy?.conflict) stopVoiceRef.current();
        const current = voiceRef.current;
        if (!policy?.chat_only) {
          const saved = event ? current : readBrowserVoice(deviceId);
          const next = changeBrowserVoice(saved, {
            mode: fromSpeechMode(data.voice?.mode) ?? "pipeline",
          });
          if (next.mode !== current.mode || next.transport !== current.transport ||
              next.interaction !== current.interaction) {
            stopVoiceRef.current();
            setVoice(next);
          }
        }
        setModeLoaded(true);
        setModeError("");
        if (event) realtime.clearError();
      } catch (error) {
        if (!controller.signal.aborted) {
          console.warn(
            `[vauxr] Failed to load device voice mode (path=/api/devices/${encodeURIComponent(deviceId)}/speech): ${error instanceof Error ? error.message : String(error)}`,
          );
          setModeError(String(error));
        }
      } finally {
        if (attempt === modeRequest.current && !controller.signal.aborted)
          setModeBusy(false);
      }
    };
    void refresh();
    window.addEventListener("speech-settings-changed", refresh);
    window.addEventListener("agent-route-changed", refresh);
    return () => {
      controller.abort();
      modeRequest.current++;
      window.removeEventListener("speech-settings-changed", refresh);
      window.removeEventListener("agent-route-changed", refresh);
    };
  }, [deviceId, connectionEpoch]);

  const changeMode = async (change: BrowserVoiceChange) => {
    if (chatOnly || modeBusy || modeRequestPending.current) return;
    const next = changeBrowserVoice(voice, change);
    if (next === voice || !availableVoiceModes.includes(next.mode)) return;
    stopVoice();
    setModeError("");
    const save = () => {
      setVoice(next);
      if (next.mode === "pipeline")
        localStorage.setItem(`vauxr-transport-${deviceId}`, next.transport);
      localStorage.setItem(`vauxr-talk-${deviceId}`, next.interaction);
    };
    if (voice.mode === next.mode) {
      save();
      return;
    }
    modeRequestPending.current = true;
    setModeBusy(true);
    setModeError("");
    const attempt = ++modeRequest.current;
    try {
      const response = await ownerFetch(
        `/api/devices/${encodeURIComponent(deviceId)}/speech`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            mode: toSpeechMode(next.mode),
          }),
        },
      );
      if (!response.ok) {
        const failure = await response.json();
        throw new Error(failure.error || "Unable to save voice mode");
      }
      if (attempt !== modeRequest.current) return;
      setVoiceConflict("");
      save();
      setModeLoaded(true);
      window.dispatchEvent(
        new CustomEvent("speech-settings-changed", {
          detail: { source: "talk", deviceId },
        }),
      );
    } catch (error) {
      console.warn(
        `[vauxr] Failed to save device voice mode (path=/api/devices/${encodeURIComponent(deviceId)}/speech): ${error instanceof Error ? error.message : String(error)}`,
      );
      if (attempt === modeRequest.current) setModeError(String(error));
    } finally {
      modeRequestPending.current = false;
      if (attempt === modeRequest.current) setModeBusy(false);
    }
  };


  const startActualTalking = useCallback(async () => {
    if (talkingRef.current) return;
    clearVoiceTimers();
    const attempt = ++captureGeneration.current;
    talkingRef.current = true;
    captureReadyRef.current = false;
    setTalking(true);
    setFollowUpListening(false);
    setModeError("");
    try {
      if (!navigator.mediaDevices?.getUserMedia) {
        throw new Error(
          "mic unavailable: page must be served over HTTPS or localhost (insecure context)",
        );
      }
      await audio.startCapture();
      if (attempt !== captureGeneration.current) return;
      captureReadyRef.current = true;
      if (pushToTalk) {
        acceptPlayback.current = false;
        audio.stopPlayback();
        awaitingReady.current = true;
        responseExpected.current = false;
        ws.sendVoiceStart();
      }
      ws.setState("listening");
    } catch (err) {
      if (attempt !== captureGeneration.current) return;
      const msg = err instanceof Error ? err.message : String(err);
      console.warn(`[vauxr] Microphone capture failed: ${msg}`);
      setModeError(`Microphone capture failed: ${msg}`);
      ws.addLog("sys", `Microphone capture failed: ${msg}`);
      audio.stopCapture();
      responseExpected.current = false;
      segmenter.current.reset();
      acceptPlayback.current = false;
      acceptPush.current = false;
      captureGeneration.current++;
      captureReadyRef.current = false;
      talkingRef.current = false;
      setTalking(false);
      ws.setState("connected");
    }
  }, [ws, audio, pushToTalk]);

  const stopActualTalking = useCallback(() => {
    if (!talkingRef.current) return;
    captureGeneration.current++;
    talkingRef.current = false;
    setTalking(false);
    audio.stopCapture();
    if (!captureReadyRef.current) return;
    captureReadyRef.current = false;
    responseExpected.current = true;
    ws.sendJson({ type: "voice.end" });
    ws.setState("processing");
    pendingLatencyStart.current = performance.now();
  }, [ws, audio]);

  const handleTalkStart = useCallback(async () => {
    if (micMutedRef.current || chatOnly || !availableVoiceModes.includes(voice.mode)
      || voiceConflict || modeBusy || (deviceId && !modeLoaded)) return;
    stopCalibration();
    client.disarmWake();
    setModeError("");
    if (usesRtc) {
      realtime.clearError();
      if (realtime.state === "standby" && !realtime.receiveOnly) realtime.resume();
      else if (realtime.state === "stopped" || realtime.state === "standby") {
        if (offerUrl.current === null) {
          setModeError("The server advertised an invalid or cross-origin WebRTC offer URL.");
          return;
        }
        await realtime.start(deviceId, credential.current, voice.mode, offerUrl.current);
      } else stopVoice();
      return;
    }
    if (socketHandsFree) {
      if (talkingRef.current) stopVoice();
      else await startActualTalking();
      return;
    }
    await startActualTalking();
  }, [
    usesRtc,
    socketHandsFree,
    voice.mode,
    isLive,
    client,
    startActualTalking,
    stopCalibration,
    stopVoice,
    realtime,
    deviceId,
    voiceConflict,
    modeBusy,
    modeLoaded,
    chatOnly,
    availableVoiceModes,
  ]);

  const handleTalkEnd = useCallback(() => {
    if (!pushToTalk) return;
    stopActualTalking();
  }, [pushToTalk, stopActualTalking]);

  const handleInterrupt = useCallback(() => {
    clearVoiceTimers();
    responseExpected.current = false;
    acceptPlayback.current = false;
    acceptPush.current = false;
    audio.stopPlayback();
    ws.sendJson(ABORT_MESSAGE);
    ws.setState("connected");
    ws.addLog("sys", "Playback interrupted");
  }, [audio, ws]);

  const setMuted = useCallback((muted: boolean) => {
    mutedRef.current = muted;
    setOutputMutedState(muted);
    client.setVolume(outputVolume * 100, muted);
  }, [client, outputVolume]);
  const setVolume = useCallback((value: number) => {
    setOutputVolumeState(value);
    client.setVolume(value * 100, mutedRef.current);
  }, [client]);

  const handleSetVolume = useCallback(
    (value: number) => {
      if (mutedRef.current && value > 0) setMuted(false);
      setVolume(value);
    },
    [setMuted, setVolume],
  );

  const handleToggleMute = useCallback(() => setMuted(!mutedRef.current), [setMuted]);

  const isConnected = (CONNECTED_STATES as readonly string[]).includes(
    ws.state,
  );
  useEffect(() => {
    if (!talkTarget || !isConnected || !deviceId || switching.current) return;
    switching.current = true;
    setTalkBusy(true);
    stopVoiceRef.current();
    void ownerFetch(`/api/devices/${encodeURIComponent(deviceId)}/speech`, {
      method: "PATCH",
      body: JSON.stringify({ agent_id: talkTarget.id, inherit_if_incompatible: true }),
    }).then(response => {
      if (response.status === 409) {
        setTalkError("Unable to switch. Stop any active conversation and confirm this browser supports the selected agent’s voice mode.");
        return false;
      }
      return jsonResponse(response).then(() => true);
    }).then(selected => {
      if (!selected) return;
      setModeBusy(true);
      setDeviceRoute(talkTarget);
      setPipelineChat([]);
      setTranscript("");
      window.dispatchEvent(new Event("agent-route-changed"));
      window.dispatchEvent(new CustomEvent("speech-settings-changed", {detail: {source: "talk", deviceId}}));
    }).catch(() => {
      setTalkError("Unable to switch agents. Refresh the browser and try again.");
    }).finally(() => {
      switching.current = false;
      setTalkBusy(false);
      setTalkTarget(undefined);
    });
  }, [deviceId, isConnected, talkTarget]);

  const [bootAt, setBootAt] = useState<number | null>(null);
  const playbackEnabled = useRef(false);
  const bootPending = useRef(false);
  const bootAttempt = useRef<AbortController | null>(null);
  useEffect(() => {
    if (!isConnected) { setBootAt(null); return; }
    // Consume the power-on cue once; retry and credential refresh also send hello.
    if (!bootPending.current || !bootHello.current) return;
    bootPending.current = false;
    const attempt = new AbortController();
    bootAttempt.current = attempt;
    const canPlay = () => !attempt.signal.aborted;
    const startRipple = (scheduled: number | null) => {
      if (canPlay()) setBootAt(scheduled ?? performance.now());
    };
    // The visual ripple still plays when either sound preference mutes the chime.
    const scheduled = playbackEnabled.current && loadStartupChime()
      ? audio.scheduleStartupChime?.(() => canPlay() && loadStartupChime())
      : undefined;
    if (scheduled) void scheduled.then(startRipple, () => startRipple(null));
    else startRipple(null);
    return () => attempt.abort();
  }, [isConnected, audio]);
  const handleMicMute = () => {
    const muted = !micMutedRef.current;
    micMutedRef.current = muted; // Block callbacks before React commits the new UI.
    setMicMuted(muted);
    if (muted) {
      stopCalibration();
      client.disarmWake();
      setInputLevel(0);
    }
    realtime.setMicMuted?.(muted);
  };
  const handleAction = () => {
    if (voiceWaking || realtime.waking ||
        (!usesRtc && (ws.state === "processing" || ws.state === "speaking")) ||
        (realtime.state !== "stopped" && realtime.state !== "standby") ||
        talkingRef.current || followUpListening || acceptPush.current) {
      stopVoice();
      if (typeof AudioContext === "function") { audio.preparePlayback(); audio.cue("stop"); }
      return;
    }
    if (typeof AudioContext === "function") { audio.preparePlayback(); audio.cue("wake"); }
    void handleTalkStart();
  };
  const canArmWake = isConnected && !talkTarget && modeLoaded && !modeBusy && !chatOnly && !voiceConflict &&
    !micMuted && !voiceWaking && !realtime.waking && ws.state === "connected" && !talking && !followUpListening && !acceptPush.current &&
    !pushToTalk &&
    (realtime.state === "stopped" || realtime.state === "standby");
  const wake = useBrowserWake(client, canArmWake, wakePhrase, () => {
    if (!micMutedRef.current && !acceptPush.current) handleAction();
  }, message => ws.addLog("sys", message));

  const micUnavailable =
    typeof window !== "undefined" &&
    (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia);

  // These are observed browser states, not capability claims for physical devices.
  const liveState = realtime.state;
  const {
    human: identifiedHuman,
    handleControl: handleHumanControl,
    clear: clearIdentifiedHuman,
  } = useIdentifiedHuman({ isConnected, realtimeState: liveState, deviceId });
  humanControlRef.current = handleHumanControl;
  const rtcStarting = usesRtc && (liveState === "connecting" || liveState === "mic-permission");
  const capturing =
    talking ||
    followUpListening ||
    (usesRtc && realtime.captureReady && !["stopped", "standby"].includes(liveState) && !realtime.receiveOnly);
  // The WebSocket turn state is only relevant when there is no WebRTC peer.
  const pipelineTurn = !usesRtc && liveState === "stopped";
  const powered = powerRequested || isConnected;
  const deviceError = powered ? (voiceConflict || modeError || realtime.error || ws.connectionError) : "";
  const deviceConnecting = enrollingBrowser || ws.state === "connecting" ||
    (powerRequested && ws.state === "disconnected");
  const waking = isConnected && !deviceError && (realtime.waking || voiceWaking);
  const deviceState = !powered ? VauxrState.DISCONNECTED
    : deviceError ? VauxrState.ERROR
    : waking ? VauxrState.WAKING
    : deviceConnecting ? VauxrState.CONNECTING
      // Reserve the red scan for connecting the device socket, not a media peer.
      : rtcStarting ? (capturing ? VauxrState.LISTENING : VauxrState.IDLE)
      : (liveState === "stopped" || liveState === "standby") && acceptPush.current ? VauxrState.ANNOUNCING
      : liveState === "standby" ? VauxrState.STANDBY
      : liveState !== "stopped" ? client.state
          : pipelineTurn && followUpListening && ws.state === "connected" ? VauxrState.FOLLOW_UP
            : pipelineTurn && ws.state === "speaking" ? VauxrState.SPEAKING
              : pipelineTurn && ws.state === "processing" ? VauxrState.PROCESSING
                : pipelineTurn && talking ? VauxrState.LISTENING
                  : isConnected ? VauxrState.IDLE : client.state;
  const voiceStatus = assistantStatus({
    connected: isConnected,
    capturing,
    enrolling: enrollingBrowser,
    waking,
    state: !pipelineTurn && isConnected ? "connected" : ws.state,
    realtime: liveState,
    error: ws.connectionError,
    outputMuted,
    receiveOnly: realtime.receiveOnly,
  });
  const pageTitle =
    activeSection === "humans"
      ? "Humans"
      : activeSection === "devices"
        ? "Devices"
        : activeSection === "settings"
          ? "Settings"
          : "Agents";
  const pageDescription =
    activeSection === "humans"
      ? "Manage people and voiceprints recognized across your voice devices."
      : activeSection === "devices"
        ? "Manage connected devices and their voice configuration."
        : activeSection === "settings"
          ? "Voice defaults, actions and owner access."
          : "Manage the routes that connect your devices to an agent.";

  const transcriptLines = isLive
    ? realtime.transcriptTurns.map(turn => ({ id: turn.id, text: `${turn.role === "user" ? "You" : "Agent"}: ${turn.text}` }))
    : pipelineChat;
  const displayConnectionState = deviceConnecting && ws.state === "disconnected" ? "connecting" : ws.state;
  const logPane = logOpen && assistantOpen ? <LogPane entries={ws.log} state={displayConnectionState}
    transcript={isLive ? realtime.transcript : transcript} micHistory={micHistory} onClear={ws.clearLog} onClose={closeLog} /> : null;

  return (
    <Layout
      log={!mobile ? logPane : undefined}
      sidebar={
        <Sidebar
          active={activeSection}
          onSelect={(section) => {
            if (section !== activeSection && settingsDirty && !window.confirm("Discard unsaved Settings edits?")) return;
            commitNavRoute({ section, settingsScreen: activeSettingsScreen });
          }}
          connectionState={ws.state}
          deviceId={deviceId}
          connectionError={browserConnectionError}
          onOpenConnection={() => setConnectionModalOpen(true)}
          connectionButtonRef={connectionButtonRef}
        />
      }
      expanded={assistantOpen}
      main={
        <div className="resource-page">
          <header className="page-heading">
            <div className="page-title-row">
              <h1>{pageTitle}</h1>
              {activeSection === "agents" && <div className="agents-toolbar"><AddAgent onCreated={async (created) => {
                if (created.has_instance_settings) setPendingAgentSettingsId(created.id);
                setAgentsRefreshVersion(value => value + 1);
              }} /></div>}
              {activeSection === "humans" && <div className="agents-toolbar"><AddHuman onCreated={() => { setHumansRefreshVersion(value => value + 1); }} /></div>}
            </div>
            <p>{pageDescription}</p>
          </header>
          {activeSection === "humans" ? (
            <HumansPanel refreshVersion={humansRefreshVersion} />
          ) : activeSection === "devices" ? (
            <DevicesPanel browserDeviceId={deviceId} browserConnected={isConnected} browserCredential={browserCredential}
              wsUrl={wsUrl}
              token=""
              wsState="connected"
              addLog={ws.addLog}
              logs={ws.log}
            />
          ) : activeSection === "settings" ? (
            <>
              <SettingsPanel
                activeScreen={activeSettingsScreen}
                onSelectScreen={(screen: SettingsScreenId) =>
                  commitNavRoute({ section: "settings", settingsScreen: screen })
                }
                onDirtyChange={setSettingsDirty}
                wsUrl={wsUrl}
                token=""
                wsState="connected"
                addLog={ws.addLog}
              />
            </>
          ) : (
            <AgentsPanel refreshVersion={agentsRefreshVersion} openSettingsForAgentId={pendingAgentSettingsId} onOpenedSettings={() => setPendingAgentSettingsId("")} browserDeviceId={deviceId} browserConnected={isConnected} browserCredential={browserCredential}
              talkBusy={talkBusy} onTalk={agent => {
                setTalkError("");
                setTalkTarget(agent);
                setAssistantOpen(true);
                if (assistantOpen) assistantClose.current?.focus();
              }} onWakePhraseChange={agentId => {
                if (agentId === route.id) {
                  client.disarmWake();
                  bumpWakePhrase(version => version + 1);
                }
              }} />
          )}

        </div>
      }
      talk={
        <Assistant
          open={assistantOpen}
          onOpen={changeAssistantOpen}
          log={mobile ? logPane : undefined}
          closeRef={assistantClose}
          route={route.name}
          avatar={route.id ? {url: route.avatar_url, revision: route.avatar_revision} : undefined}
          human={identifiedHuman}
          connection={powerSlot => (
            <ConfigPanel
              powerSlot={powerSlot}
              modalOpen={connectionModalOpen}
              onCloseModal={() => setConnectionModalOpen(false)}
              returnFocus={connectionButtonRef}
              chatOnly={chatOnly}
              connected={isConnected}
              connecting={enrollingBrowser || ws.state === "connecting"}
              onEnrollmentChange={setEnrollingBrowser}
              onErrorChange={setBrowserConnectionError}
              onPowerChange={(on) => {
                if (!on) {
                  setVoiceWaking(false);
                  setModeError("");
                  setVoiceConflict("");
                  setTalkError("");
                  setTranscript("");
                  setPipelineChat([]);
                  realtime.clearError?.();
                  realtime.clearTranscript?.();
                  stopCalibration();
                  bootPending.current = false;
                  bootAttempt.current?.abort();
                  setBootAt(null);
                  clearIdentifiedHuman();
                }
                setPowerRequested(on);
              }}
              onConnect={(url, id, token) => {
                handleConnect(url, id, token);
                setAssistantOpen(true);
              }}
              onPowerOn={() => {
                setVoiceWaking(false);
                setModeError("");
                setTalkError("");
                realtime.clearError?.();
                bootHello.current = false;
                bootPending.current = true;
                playbackEnabled.current = typeof AudioContext === "function";
                if (playbackEnabled.current) {
                  try { audio.preparePlayback(loadStartupChime() ? "boot" : undefined); }
                  catch { playbackEnabled.current = false; } // Audio failure must not block power-on.
                }
              }}
              onDisconnect={() => {
                setVoiceWaking(false);
                setModeError("");
                setVoiceConflict("");
                setTalkError("");
                setTranscript("");
                setPipelineChat([]);
                realtime.clearError?.();
                realtime.clearTranscript?.();
                clearIdentifiedHuman();
                client.disconnect();
              }}
            />
          )}
        >
          {talkError && <p role="alert">{talkError}</p>}
          <AssistantControls key={`${connectionEpoch}:${route.id}:${talkTarget?.id ?? ""}`}
            browserId={deviceId} sendText={ws.sendText}
            connected={isConnected && !talkTarget} transcript={transcriptLines}
            onTextTurn={isLive ? undefined : appendPipelineChat} />
          {micUnavailable && !chatOnly && <MicWarning />}
          {(deviceError ||
            (!connectionModalOpen && browserConnectionError)) && (
            <p className="voice-error" role="alert">
              {deviceError || browserConnectionError}
            </p>
          )}
          <TalkPanel
            emulator
            deviceState={deviceState}
            bootAt={bootAt}
            coldStart={bootPending.current && !isConnected}
            micMuted={micMuted}
            soundEffects={soundEffects}
            onSoundEffects={toggleSoundEffects}
            wakePack={wake.pack}
            onMicMute={handleMicMute}
            onAction={() => { if (!talkTarget) handleAction(); }}
            onActionPress={() => { if (typeof AudioContext === "function") audio.preparePlayback(); }}
            onGesture={gesture => {
              client.button(gesture);
              if (playbackEnabled.current) audio.cue(gesture);
            }}
            noVoice={chatOnly}
            compact={!assistantOpen}
            availableModes={availableVoiceModes}
            voiceConflict={!!voiceConflict}
            modeBusy={modeBusy || (!!deviceId && !modeLoaded)}
            status={
              usesRtc && !(realtime.state === "standby" && acceptPush.current)
                ? (realtime.state === "listening" || realtime.state === "follow-up")
                  ? (isLive ? "Listening — speak naturally to interrupt." : "Listening")
                  : realtime.state === "playback" ? "Live reply · mic off"
                    : rtcStarting ? voiceStatus
                      : realtime.state === "standby" ? "Standby · Voice input paused"
                        : realtime.state === "processing" ? "Thinking…" : realtime.state
                : undefined
            }
            connectionState={ws.state}
            isConnected={isConnected}
            micUnavailable={micUnavailable}
            talking={
              usesRtc ? realtime.state !== "stopped" && realtime.state !== "standby" : talking
            }
            playbackOnly={usesRtc && realtime.state === "playback"}
            receiveOnly={usesRtc && realtime.receiveOnly}
            rtcStarting={rtcStarting}
            waking={waking}
            microphonePending={rtcStarting && liveState === "mic-permission"}
            followUpListening={followUpListening}
            inputLevel={inputLevel}
            outputVolume={outputVolume}
            outputMuted={outputMuted}
            voice={voice}
            latencyMs={latencyMs}
            onTalkStart={handleTalkStart}
            onTalkEnd={handleTalkEnd}
            onSetVolume={handleSetVolume}
            onToggleMute={handleToggleMute}
            onVoiceChange={changeMode}
            onInterrupt={handleInterrupt}
          />
          {assistantOpen && <button type="button" className="assistant-log-toggle focus-ring" ref={logToggle}
            aria-label={logToggleLabel} title={logToggleLabel}
            aria-expanded={logOpen} aria-controls={logOpen ? "browser-session-log" : undefined}
            onClick={() => setLogOpen(value => !value)}>
            <svg viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor"
              strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
              <rect x="1.5" y="2.5" width="13" height="11" rx="2" />
              <path d="m4.5 5.5 2 2-2 2m4 0h3" />
            </svg>
          </button>}
        </Assistant>
      }
    />
  );
}

function MicWarning() {
  return (
    <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-200">
      <p>
        <strong className="font-semibold">Microphone unavailable.</strong> Voice
        input requires a secure context. Load this page over HTTPS or via{" "}
        <code className="font-mono text-amber-100">http://localhost</code> —
        browsers block{" "}
        <code className="font-mono text-amber-100">getUserMedia</code> on plain
        HTTP origins like{" "}
        <code className="font-mono text-amber-100">{window.location.host}</code>
        . HTTP administration remains available.
      </p>
    </div>
  );
}
